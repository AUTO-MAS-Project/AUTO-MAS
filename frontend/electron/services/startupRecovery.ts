import { lstat, readFile } from 'node:fs/promises'
import {
  linkSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { createHash, randomUUID } from 'node:crypto'
import { dirname, join, relative } from 'node:path'
import {
  activeManifest,
  isSkippedHotUpdate,
  OperationFailure,
  OperationHandoff,
  recordSkippedCommit,
} from './operationHandoffService'
import {
  createCommandId,
  type RuntimeClient,
  type RuntimeRunResult,
  type RuntimeSolverInput,
} from './runtime/client'
import {
  resolveRuntimeLaunchConfig,
  resolveRuntimeLaunchMode,
  type RuntimeLaunchConfig,
} from './runtime/launchConfig'
import { createRuntimeClient } from './runtime/runtimeClientFactory'
import type { BackendService } from './backendService'
import { readStartupInstalledPreset, type StartupInstalledPreset } from './startupInstalledPreset'
import {
  readReleaseMetadata,
  readHotUpdateBaseline,
  readSolverInputPreview,
  resolveSolverPython,
  type ReleaseMetadata,
} from './runtime/solverInputPreview'
import { compareVersions } from './updateVersion'
import { isPreviousHandoffOwnerAlive } from './updateStaging'
import type { RuntimeRemediation } from './runtime/protocol'
import {
  canonicalPackage,
  candidateConflictReport,
  uninstallConflictReport,
  type PluginConflictReport,
  type PluginConflictRow,
  type ConflictPlugin,
} from './runtime/pluginConflictReport'

const OPERATION_ID = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/

async function readStartupManifest(appRoot: string) {
  const file = activeManifest(appRoot)
  const stats = await lstat(file).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') throw error
  })
  if (!stats) return
  if (!stats.isFile() || stats.size > 4 * 1024 * 1024) throw new Error('启动交接记录文件无效')
  const revision = await readFile(file, 'utf8')
  const manifest: unknown = JSON.parse(revision)
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest))
    throw new Error('启动交接记录格式无效')
  return { manifest: manifest as Record<string, unknown>, revision }
}

/** 有发行身份的已有安装只有通过基线和撤包检查才允许复用。 */
export async function checkInstalledEnvironment(
  runtime: StartupHandoffRuntime & Pick<RuntimeClient, 'run' | 'baselineDigest'>,
  config: RuntimeLaunchConfig,
  version: string,
  sdkVersion: string,
  signal: AbortSignal,
  start: () => Promise<import('./initializationService').InitializationResult>,
  checkpoint?: StartupCheckpoint
) {
  const { appRoot } = config
  return runtime.withOperationLease(async assertHeld => {
    await ensureInstallerIdle(appRoot)
    const pending = await readStartupManifest(appRoot)
    if (checkpoint ? pending?.revision !== checkpoint.revision : pending)
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '另一次启动交接已经开始。')
    const previous = pending?.manifest.failureEvidence as
      | { excludedVersions?: Record<string, string[]> }
      | undefined
    const metadata: ReleaseMetadata = {
      excludedVersions: Object.assign(Object.create(null), previous?.excludedVersions),
    }
    let baseline: RuntimeSolverInput['baseline'] = { appVersion: version, sdkVersion }
    let failure: { code: string; retryable?: boolean; queryIncomplete?: boolean } | undefined
    let targetCommit: string | undefined
    try {
      const checked = await runtime.run(['workspace', 'check'])
      const environment = await runtime.baselineDigest()
      const source = resolveSolverPython(config)
      const { healthy, version: sourceVersion, commit } = checked.result.details
      if (
        !checked.success ||
        checked.protocolErrors.length ||
        healthy !== true ||
        typeof commit !== 'string' ||
        !/^[0-9a-f]{40}$/.test(commit) ||
        typeof sourceVersion !== 'string' ||
        compareVersions(sourceVersion, version) !== 0 ||
        !environment.success ||
        environment.protocolErrors.length ||
        typeof environment.result.details.environmentDigest !== 'string'
      )
        throw startupHandoffFailure(
          'STARTUP_INSTALLED_BASELINE_UNCONFIRMED',
          '无法确认现役源码与环境基线。'
        )
      targetCommit = commit
      const installed = await readHotUpdateBaseline(source, signal)
      if (installed.sdkVersion !== sdkVersion)
        throw startupHandoffFailure(
          'STARTUP_INSTALLED_SDK_MISMATCH',
          '现役 SDK 与已安装发行版本不一致。'
        )
      baseline = {
        ...baseline,
        sourceCommit: commit,
        installedPluginsDigest: installed.installedPluginsDigest,
        environmentDigest: environment.result.details.environmentDigest,
      }
      failure = await readReleaseMetadata(source, metadata, { checkYanks: true }, signal)
      if (!failure && metadata.yanksStatus !== 'ok') failure = { code: 'STARTUP_INSTALLED_YANKED' }
    } catch (error) {
      signal.throwIfAborted()
      failure = {
        code:
          error instanceof OperationFailure ? error.code : 'STARTUP_INSTALLED_BASELINE_UNCONFIRMED',
      }
    }
    signal.throwIfAborted()
    await ensureInstallerIdle(appRoot)
    assertHeld()
    if (!failure) {
      if (checkpoint && pending) {
        const settled = { ...pending.manifest, stage: 'completed', status: 'cancelled' }
        const revision = replaceCheckpoint(
          activeManifest(appRoot),
          checkpoint.revision,
          settled,
          assertHeld
        )
        await archiveCompletedHandoff(
          appRoot,
          { operationId: checkpoint.operationId, revision },
          new OperationHandoff(runtime, appRoot, config.dataRoot, checkpoint.operationId),
          assertHeld
        )
      }
      return start()
    }
    const operationId = checkpoint?.operationId ?? createCommandId()
    ownedOperationDirectory(appRoot, operationId)
    const manifest = {
      schemaVersion: 1,
      handoffProtocol: 1,
      writer: 'electron',
      operationId,
      kind: 'existing_install_repair',
      stage: 'preparing',
      status: 'needs_repair',
      target: { appVersion: version, sdkVersion, targetSourceCommit: targetCommit },
      baseline,
      processHandoff: {
        owner: {
          pid: process.pid,
          startedAt: new Date(Date.now() - process.uptime() * 1000).toISOString(),
        },
        oldBackend: null,
      },
      failureEvidence: {
        failedStage: 'candidate.input',
        code: failure.code,
        retryable: failure.retryable === true,
        outcome: failure.queryIncomplete
          ? 'query_incomplete'
          : metadata.yanksStatus === 'yanked'
            ? 'unsolvable'
            : 'prepare_failed',
        recoveryResult: 'repair_required',
        excludedVersions: metadata.excludedVersions,
        t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
        revokedPackages: Object.entries(metadata.excludedVersions).flatMap(
          ([packageName, versions]) => versions.map(version => ({ packageName, version }))
        ),
      },
    }
    const revision = replaceCheckpoint(
      activeManifest(appRoot),
      checkpoint?.revision,
      manifest,
      assertHeld
    )
    return describeStartupRepair(manifest, revision)!.report
  })
}

/** 修复记录的原文也用于检查预检期间记录是否被其他进程替换。 */
export async function readStartupRepair(appRoot: string) {
  try {
    const record = await readStartupManifest(appRoot)
    if (record) return describeStartupRepair(record.manifest, record.revision)
  } catch {
    // 旧版或首次启动可以没有操作记录，继续显示启动流程原有的失败原因。
  }
}

function describeStartupRepair(manifest: Record<string, unknown>, revision: string) {
  if (
    manifest?.schemaVersion !== 1 ||
    manifest.handoffProtocol !== 1 ||
    manifest.status !== 'needs_repair' ||
    typeof manifest.operationId !== 'string' ||
    !OPERATION_ID.test(manifest.operationId)
  )
    return

  const evidence = manifest.failureEvidence as Record<string, unknown> | null
  if (!evidence || typeof evidence.failedStage !== 'string' || typeof evidence.code !== 'string')
    return
  const { outcome } = evidence
  if (
    outcome !== 'unsolvable' &&
    outcome !== 'query_incomplete' &&
    outcome !== 'prepare_failed' &&
    outcome !== 'swap_failed' &&
    outcome !== 'startup_failed'
  )
    return

  const rows = new Map<string, PluginConflictRow>()
  if (outcome === 'unsolvable' || outcome === 'startup_failed') {
    if (Array.isArray(evidence.missingPackages)) {
      for (const item of evidence.missingPackages) {
        if (typeof item?.packageName !== 'string') continue
        rows.set(canonicalPackage(item.packageName), {
          packageName: item.packageName,
          pluginName: typeof item.pluginId === 'string' ? item.pluginId : undefined,
          installedVersion:
            typeof item.installedVersion === 'string' ? item.installedVersion : undefined,
          requirements: typeof item.requiredSdk === 'string' ? [item.requiredSdk] : [],
          dependents: [],
          reason: 'missing_version',
        })
      }
    }
    if (Array.isArray(evidence.conflicts)) {
      for (const item of evidence.conflicts) {
        if (typeof item?.packageName !== 'string') continue
        const row: PluginConflictRow = rows.get(canonicalPackage(item.packageName)) ?? {
          packageName: item.packageName,
          requirements: [],
          dependents: [],
        }
        // 老记录只有包名和原因，新记录还保留该轮求解时的依赖与数据用量。
        if (typeof item.pluginName === 'string') row.pluginName = item.pluginName
        if (typeof item.displayName === 'string') row.displayName = item.displayName
        if (typeof item.installedVersion === 'string') row.installedVersion = item.installedVersion
        if (typeof item.proposedVersion === 'string') row.proposedVersion = item.proposedVersion
        if (
          Array.isArray(item.requirements) &&
          item.requirements.every((v: unknown) => typeof v === 'string')
        ) {
          row.requirements = [...new Set<string>([...row.requirements, ...item.requirements])]
        }
        if (
          Array.isArray(item.dependents) &&
          item.dependents.every((v: unknown) => typeof v === 'string')
        ) {
          row.dependents = item.dependents
        }
        if (
          Array.isArray(item.dependencyPaths) &&
          item.dependencyPaths.every(
            (parts: unknown) =>
              Array.isArray(parts) && parts.every(part => typeof part === 'string')
          )
        ) {
          row.dependencyPaths = item.dependencyPaths
        }
        const data = item.affectedData
        if (
          data &&
          [data.scripts, data.plans, data.games].every(n => Number.isSafeInteger(n) && n >= 0)
        ) {
          row.affectedData = { scripts: data.scripts, plans: data.plans, games: data.games }
        }
        if (item.reason === 'missing_version') row.reason = 'missing_version'
        else if (typeof item.reason === 'string') row.message = item.reason
        if (typeof item.message === 'string') row.message = item.message
        rows.set(canonicalPackage(item.packageName), row)
      }
    }
  }

  if (Array.isArray(evidence.revokedPackages)) {
    for (const item of evidence.revokedPackages) {
      if (typeof item?.packageName !== 'string' || typeof item.version !== 'string') continue
      const name = canonicalPackage(item.packageName)
      const row = rows.get(name) ?? { packageName: name, requirements: [], dependents: [] }
      row.revokedVersions = [...new Set([...(row.revokedVersions ?? []), item.version])]
      rows.set(name, row)
    }
  }
  const recovery = evidence.recoveryResult
  const report: PluginConflictReport = {
    operationId: manifest.operationId,
    stage: evidence.failedStage,
    code: evidence.code,
    startupOutcome: outcome,
    recovery:
      recovery === 'not_needed' ||
      recovery === 'restored_previous' ||
      recovery === 'retained_new_sdk_restored_data' ||
      recovery === 'repair_required'
        ? recovery
        : undefined,
    outcome: outcome === 'unsolvable' || outcome === 'query_incomplete' ? outcome : 'failed',
    retryable: evidence.retryable === true,
    message: '',
    conflicts: [...rows.values()],
  }
  return { operationId: manifest.operationId, report, manifest, revision }
}

/** 证据路径和原始日志留在主进程。 */
export async function readStartupConflictReport(appRoot: string) {
  return (await readStartupRepair(appRoot))?.report
}

function startupHandoffFailure(code: string, message: string) {
  return new OperationFailure(code, 'startup.handoff', false, message)
}

export async function ensureInstallerIdle(appRoot: string) {
  const marker = await lstat(join(appRoot, '.auto-mas-installing')).catch(error => {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
    throw startupHandoffFailure('STARTUP_INSTALLATION_UNCONFIRMED', '无法确认覆盖安装是否已完成。')
  })
  if (marker)
    throw startupHandoffFailure(
      'STARTUP_INSTALLATION_UNFINISHED',
      '覆盖安装尚未完成，请先完成安装。'
    )
}

const HANDOFF_KINDS = [
  'first_run',
  'existing_install_repair',
  'full_upgrade',
  'same_sdk_hot_update',
  'online_plugin_batch',
]
const HANDOFF_STAGES = [
  'preparing',
  'draining_and_preparing',
  'backing_up',
  'handoff_pending',
  'swapping',
  'verifying_boot',
  'rolling_back',
  'completed',
]
const HANDOFF_STATUSES = [
  'in_progress',
  'waiting_handoff',
  'ready',
  'needs_repair',
  'rolled_back',
  'cancelled',
]
const RELEASE_VERSION = /^v?\d+\.\d+\.\d+(?:-beta\.\d+)?$/
type StartupCheckpoint = { operationId: string; revision: string }
type StartupHandoffRuntime = Pick<RuntimeClient, 'withOperationLease' | 'operation'>
type HandoffBackend = Pick<
  BackendService,
  'startForHandoff' | 'activateAfterHandoff' | 'stopBackend'
>

export async function checkStartupHandoff(
  appRoot: string,
  version: string,
  initializedVersion?: string,
  resumePreflight = false
) {
  if (initializedVersion && compareVersions(version, initializedVersion) < 0)
    throw startupHandoffFailure(
      'STARTUP_DOWNGRADE_BLOCKED',
      `当前版本 ${version} 低于上次成功启动的版本 ${initializedVersion}。请安装该版本或更高版本后重试。`
    )

  await ensureInstallerIdle(appRoot)
  const record = await readStartupManifest(appRoot).catch(() => {
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_RECORD_INVALID',
      '无法读取启动交接记录，请检查安装。'
    )
  })
  if (!record) return
  const { manifest, revision } = record
  if (manifest.schemaVersion !== 1 || manifest.handoffProtocol !== 1)
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_PROTOCOL_UNSUPPORTED',
      '当前程序无法识别启动交接记录的版本，请使用支持该记录的版本。'
    )
  const target = manifest.target as Record<string, unknown> | null | undefined
  if (
    manifest.writer !== 'electron' ||
    typeof manifest.operationId !== 'string' ||
    !OPERATION_ID.test(manifest.operationId) ||
    !HANDOFF_KINDS.includes(manifest.kind as string) ||
    !HANDOFF_STAGES.includes(manifest.stage as string) ||
    !HANDOFF_STATUSES.includes(manifest.status as string) ||
    typeof target?.appVersion !== 'string' ||
    !RELEASE_VERSION.test(target.appVersion) ||
    (manifest.kind === 'same_sdk_hot_update' &&
      (typeof target.targetSourceCommit !== 'string' ||
        !/^[a-f0-9]{40}$/i.test(target.targetSourceCommit))) ||
    (manifest.kind === 'full_upgrade' &&
      (typeof target.originAppVersion !== 'string' ||
        !RELEASE_VERSION.test(target.originAppVersion) ||
        compareVersions(target.originAppVersion, target.appVersion) >= 0))
  )
    throw startupHandoffFailure('STARTUP_HANDOFF_RECORD_INVALID', '启动交接记录或目标版本无效。')
  if (compareVersions(target.appVersion, version) !== 0)
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_TARGET_MISMATCH',
      `启动交接的目标版本为 ${target.appVersion}，当前安装版本为 ${version}。`
    )

  const checkpoint = { operationId: manifest.operationId, revision }
  const comesFromInstalledVersion =
    initializedVersion &&
    typeof target.originAppVersion === 'string' &&
    compareVersions(initializedVersion, target.originAppVersion) === 0
  const sameInitializedVersion =
    initializedVersion && compareVersions(version, initializedVersion) === 0
  if (
    manifest.kind === 'first_run' &&
    !initializedVersion &&
    (manifest.stage === 'preparing' || manifest.stage === 'backing_up') &&
    (manifest.status === 'in_progress' ||
      (resumePreflight &&
        manifest.status === 'needs_repair' &&
        (manifest.failureEvidence as { retryable?: boolean } | undefined)?.retryable === true))
  )
    return { firstRun: checkpoint } as const
  if (
    manifest.kind === 'full_upgrade' &&
    comesFromInstalledVersion &&
    ((manifest.stage === 'handoff_pending' && manifest.status === 'waiting_handoff') ||
      ((manifest.stage === 'preparing' || manifest.stage === 'backing_up') &&
        (manifest.status === 'in_progress' ||
          (resumePreflight &&
            manifest.status === 'needs_repair' &&
            (manifest.failureEvidence as { retryable?: boolean } | undefined)?.retryable ===
              true))))
  )
    return { preparedFullUpgrade: checkpoint } as const
  if (
    resumePreflight &&
    sameInitializedVersion &&
    manifest.kind === 'existing_install_repair' &&
    manifest.stage === 'preparing' &&
    manifest.status === 'needs_repair' &&
    (manifest.failureEvidence as { retryable?: boolean } | undefined)?.retryable === true
  )
    return { installedRepair: checkpoint } as const
  const repair = describeStartupRepair(manifest, revision)
  if (
    repair &&
    !(
      resumePreflight &&
      manifest.stage === 'swapping' &&
      repair.report.outcome === 'query_incomplete' &&
      repair.report.retryable
    )
  )
    return { report: repair.report } as const
  if (
    manifest.kind === 'same_sdk_hot_update' &&
    sameInitializedVersion &&
    ((manifest.stage === 'handoff_pending' && manifest.status === 'waiting_handoff') ||
      (manifest.stage === 'backing_up' && manifest.status === 'in_progress'))
  )
    return { preparedHotUpdate: checkpoint } as const
  if (
    manifest.stage === 'swapping' &&
    (manifest.status === 'in_progress' || repair) &&
    ((manifest.kind === 'first_run' && !initializedVersion) ||
      (manifest.kind === 'full_upgrade' && comesFromInstalledVersion) ||
      (manifest.kind === 'same_sdk_hot_update' && sameInitializedVersion))
  )
    return { pendingSwap: checkpoint, hotSwap: manifest.kind === 'same_sdk_hot_update' } as const
  if (
    manifest.kind === 'first_run' &&
    manifest.stage === 'verifying_boot' &&
    manifest.status === 'in_progress' &&
    !initializedVersion
  )
    return { interruptedFirstRun: checkpoint } as const
  if (
    manifest.kind === 'full_upgrade' &&
    manifest.status === 'in_progress' &&
    (manifest.stage === 'verifying_boot' || manifest.stage === 'rolling_back') &&
    comesFromInstalledVersion
  )
    return { interruptedUpgrade: checkpoint } as const
  if (
    manifest.kind === 'same_sdk_hot_update' &&
    manifest.status === 'in_progress' &&
    (manifest.stage === 'verifying_boot' || manifest.stage === 'rolling_back') &&
    sameInitializedVersion
  )
    return { interruptedHotUpdate: checkpoint } as const
  if (
    manifest.stage === 'completed' &&
    (manifest.status === 'ready' ||
      manifest.status === 'rolled_back' ||
      manifest.status === 'cancelled') &&
    sameInitializedVersion
  )
    return { completed: checkpoint } as const
  if (
    manifest.stage === 'completed' &&
    manifest.status === 'ready' &&
    typeof manifest.installationReceiptSha256 === 'string' &&
    ((manifest.kind === 'first_run' && !initializedVersion) ||
      (manifest.kind === 'full_upgrade' && comesFromInstalledVersion))
  )
    return {
      completed: checkpoint,
      completedReceiptSha256: manifest.installationReceiptSha256,
    } as const

  throw startupHandoffFailure(
    'STARTUP_HANDOFF_UNSETTLED',
    '检测到尚未完成的更新交接，请保留操作记录与候选环境。'
  )
}

async function withStartupCheckpoint<T>(
  runtime: StartupHandoffRuntime,
  appRoot: string,
  dataRoot: string,
  checkpoint: StartupCheckpoint,
  action: (
    manifest: Record<string, unknown>,
    handoff: OperationHandoff,
    assertHeld: () => void
  ) => Promise<T>
) {
  return runtime.withOperationLease(async assertHeld => {
    await ensureInstallerIdle(appRoot)
    const current = await readStartupManifest(appRoot)
    if (
      !current ||
      current.revision !== checkpoint.revision ||
      current.manifest.operationId !== checkpoint.operationId ||
      !OPERATION_ID.test(checkpoint.operationId)
    )
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '启动交接记录已变化，请重试。')
    const processHandoff = current.manifest.processHandoff as { owner?: unknown } | undefined
    const owner = processHandoff?.owner as { pid?: number; startedAt?: string } | undefined
    if (
      typeof owner?.pid !== 'number' ||
      !Number.isSafeInteger(owner.pid) ||
      owner.pid <= 0 ||
      typeof owner.startedAt !== 'string' ||
      !Number.isFinite(Date.parse(owner.startedAt))
    )
      throw startupHandoffFailure(
        'STARTUP_HANDOFF_OWNER_INVALID',
        '无法识别上一轮更新交接的主进程。'
      )
    if (await isPreviousHandoffOwnerAlive(owner.pid, owner.startedAt))
      throw new OperationFailure(
        'STARTUP_HANDOFF_OWNER_RUNNING',
        'startup.handoff',
        true,
        '上一轮更新交接的主进程仍在运行，请先关闭该进程。'
      )
    await ensureInstallerIdle(appRoot)
    assertHeld()
    assertCheckpoint(activeManifest(appRoot), checkpoint.revision)
    return action(
      current.manifest,
      new OperationHandoff(runtime, appRoot, dataRoot, checkpoint.operationId),
      assertHeld
    )
  })
}

function assertCheckpoint(file: string, revision: string) {
  if (!lstatSync(file).isFile() || readFileSync(file, 'utf8') !== revision)
    throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '启动交接记录已变化，请重试。')
}

export async function discardStartupRepairCandidate(
  appRoot: string,
  version: string,
  operationId: string
) {
  if (resolveRuntimeLaunchMode() !== 'managed' || !OPERATION_ID.test(operationId)) return
  await ensureInstallerIdle(appRoot)
  const record = await readStartupRepair(appRoot)
  if (!record || record.operationId !== operationId) return
  const { manifest } = record
  if (
    manifest.kind === 'online_plugin_batch' ||
    (manifest.stage !== 'preparing' && manifest.stage !== 'backing_up')
  )
    return
  const handoff = await checkStartupHandoff(appRoot, version)
  if (handoff?.report?.operationId !== operationId) return
  const config = resolveRuntimeLaunchConfig(appRoot)
  if (!config.runtimePath) return
  const runtime = createRuntimeClient({
    runtimePath: config.runtimePath,
    appRoot: config.appRoot,
    dataRoot: config.dataRoot,
  })
  await withStartupCheckpoint(
    runtime,
    config.appRoot,
    config.dataRoot,
    record,
    (_manifest, operation) => operation.discardCandidate()
  )
}

function replaceCheckpoint(
  file: string,
  previous: string | undefined,
  manifest: Record<string, unknown>,
  assertHeld: () => void
) {
  const next = JSON.stringify({ ...manifest, updatedAt: new Date().toISOString() }, null, 2)
  const temporary = file + '.' + randomUUID() + '.tmp'
  assertHeld()
  try {
    writeFileSync(temporary, next, { encoding: 'utf8', flag: 'wx', flush: true })
    assertHeld()
    if (previous === undefined) linkSync(temporary, file)
    else {
      assertCheckpoint(file, previous)
      renameSync(temporary, file)
    }
  } finally {
    rmSync(temporary, { force: true })
  }
  return next
}

function ownedOperationDirectory(appRoot: string, operationId: string) {
  let path = realpathSync(appRoot)
  for (const part of ['runtime-state', 'operations', operationId]) {
    path = join(path, part)
    mkdirSync(path, { recursive: true })
    if (!lstatSync(path).isDirectory() || relative(path, realpathSync(path)))
      throw startupHandoffFailure('STARTUP_HANDOFF_RECORD_INVALID', '操作目录指向其他位置。')
  }
  return path
}

function writeInstalledPreset(
  directory: string,
  preset: StartupInstalledPreset,
  names: Iterable<string> = preset.files.keys()
) {
  for (const name of names) {
    const bytes = preset.files.get(name)!
    const dest = join(directory, name)
    const temporary = dest + '.' + randomUUID() + '.tmp'
    try {
      writeFileSync(temporary, bytes, { flag: 'wx', flush: true })
      linkSync(temporary, dest)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
      const info = lstatSync(dest)
      if (!info.isFile() || info.size !== bytes.length || !readFileSync(dest).equals(bytes))
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '预置文件与之前保存的证据不一致。')
    } finally {
      rmSync(temporary, { force: true })
    }
  }
}

async function pathExists(path: string) {
  try {
    await lstat(path)
    return true
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false
    throw error
  }
}

type InstalledStartupRuntime = StartupHandoffRuntime &
  Pick<RuntimeClient, 'run' | 'prepareCandidate' | 'verifyCandidate'>

function runtimeStartupFailure(result: RuntimeRunResult) {
  return new OperationFailure(
    result.code,
    result.result.stage,
    result.result.retryable,
    result.result.message
  )
}

async function stageInstalledSource(
  runtime: Pick<RuntimeClient, 'run'>,
  preset: StartupInstalledPreset,
  operationId: string
) {
  const stagedSourceDir = `runtime/candidates/${operationId}/repo`
  const staged = await runtime.run([
    'workspace',
    'stage',
    '--version',
    preset.appVersion,
    '--release-commit',
    preset.sourceCommit,
    '--operation-id',
    operationId,
  ])
  if (!staged.success || staged.protocolErrors.length) throw runtimeStartupFailure(staged)
  if (
    staged.hello.operationId !== operationId ||
    staged.result.operationId !== operationId ||
    staged.result.details.stagedSourceDir !== stagedSourceDir ||
    staged.result.details.commit !== preset.sourceCommit ||
    staged.result.details.version !== preset.appVersion
  )
    throw startupHandoffFailure('STARTUP_PRESET_SOURCE_MISMATCH', '暂存源码与安装收据不一致。')
  return stagedSourceDir
}

async function prepareInstalledCandidate(
  runtime: InstalledStartupRuntime,
  config: RuntimeLaunchConfig,
  preset: StartupInstalledPreset,
  directory: string,
  handoff: OperationHandoff,
  signal: AbortSignal,
  assertHeld: () => void
) {
  const { operationId } = preset
  const source = resolveSolverPython(config)
  if (!(await pathExists(source.repoRoot))) {
    await stageInstalledSource(runtime, preset, operationId)
    signal.throwIfAborted()
    await ensureInstallerIdle(config.appRoot)
    assertHeld()
    await handoff.seedFirstRunSource(preset.sourceCommit)
  }
  const workspace = await runtime.run(['workspace', 'check'])
  if (
    !workspace.success ||
    workspace.protocolErrors.length ||
    workspace.result.details.healthy !== true ||
    workspace.result.details.version !== preset.appVersion ||
    workspace.result.details.commit !== preset.sourceCommit
  )
    throw startupHandoffFailure(
      'STARTUP_PRESET_SOURCE_MISMATCH',
      '实际源码与预置发行清单指定的版本或提交不一致。'
    )
  signal.throwIfAborted()
  const environment = await runtime.run(['environment', 'ensure'])
  if (!environment.success || environment.protocolErrors.length)
    throw runtimeStartupFailure(environment)
  signal.throwIfAborted()
  assertHeld()
  writeInstalledPreset(directory, preset)
  return verifyStartupCandidate(runtime, preset, operationId, preset.lockSha256, signal)
}

async function verifyStartupCandidate(
  runtime: InstalledStartupRuntime,
  preset: StartupInstalledPreset,
  operationId: string,
  lockSha256: string,
  signal: AbortSignal,
  stagedSourceDir = ''
) {
  const prepared = await runtime.prepareCandidate({ operationId })
  if (!prepared.success || prepared.protocolErrors.length) throw runtimeStartupFailure(prepared)
  const { candidateDigest, venvDir } = prepared.result.details
  if (
    prepared.result.operationId !== operationId ||
    prepared.hello.operationId !== operationId ||
    prepared.result.details.operationId !== operationId ||
    venvDir !== `runtime/candidates/${operationId}/venv` ||
    typeof candidateDigest !== 'string' ||
    !/^sha256:[a-f0-9]{64}$/.test(candidateDigest)
  )
    throw startupHandoffFailure(
      'STARTUP_PRESET_CANDIDATE_INVALID',
      'Runtime 返回的候选环境身份不匹配。'
    )
  signal.throwIfAborted()
  const verified = await runtime.verifyCandidate({ operationId, expectedDigest: candidateDigest })
  if (!verified.success || verified.protocolErrors.length) throw runtimeStartupFailure(verified)
  const receipt = verified.result.details
  if (
    verified.hello.operationId !== operationId ||
    verified.result.operationId !== operationId ||
    receipt.operationId !== operationId ||
    receipt.verified !== true ||
    receipt.candidateDigest !== candidateDigest ||
    receipt.lockSha256 !== lockSha256 ||
    receipt.targetSourceCommit !== preset.sourceCommit ||
    receipt.stagedSourceDir !== stagedSourceDir ||
    receipt.platform !== preset.platform ||
    receipt.pythonVersion !== preset.pythonVersion ||
    receipt.sdkVersion !== preset.sdkVersion ||
    !Array.isArray(receipt.wheels)
  )
    throw startupHandoffFailure(
      'STARTUP_PRESET_CANDIDATE_INVALID',
      '候选环境与安装包的锁或目标版本不一致。'
    )
  return { venvDir, candidateDigest, wheels: receipt.wheels as unknown[] }
}

function selectedPluginWheels(
  wheels: readonly unknown[],
  plugins: readonly ConflictPlugin[],
  preset: StartupInstalledPreset
) {
  const names = new Map(preset.requestedInstalls.map(item => [item.packageName, item.pluginName]))
  for (const plugin of plugins) names.set(canonicalPackage(plugin.packageName), plugin.pluginName)
  return wheels.flatMap(wheel => {
    const row = wheel as { package?: string; version?: string } | null
    if (typeof row?.package !== 'string' || typeof row.version !== 'string')
      throw startupHandoffFailure(
        'STARTUP_PRESET_CANDIDATE_INVALID',
        '候选环境的包版本信息不完整。'
      )
    const packageName = canonicalPackage(row.package)
    const pluginName = names.get(packageName)
    return pluginName ? [{ packageName, pluginName, version: row.version }] : []
  })
}

/** 全新安装只使用收据绑定的候选。失败时保留阶段与证据，避免回落到旧的引导流程。 */
export async function applyInstalledFirstRun(
  runtime: InstalledStartupRuntime,
  config: RuntimeLaunchConfig,
  preset: StartupInstalledPreset,
  checkpoint: StartupCheckpoint | undefined,
  signal: AbortSignal,
  backend: HandoffBackend,
  saveVersion: () => void
) {
  const { appRoot, dataRoot } = config
  const { operationId } = preset
  const file = activeManifest(appRoot)
  const apply = async (
    assertHeld: () => void,
    handoff: OperationHandoff,
    previous?: Record<string, unknown>
  ) => {
    signal.throwIfAborted()
    const installed = await readStartupInstalledPreset(appRoot, preset.appVersion)
    if (
      installed?.receiptSha256 !== preset.receiptSha256 ||
      (checkpoint &&
        (checkpoint.operationId !== operationId ||
          previous?.installationReceiptSha256 !== preset.receiptSha256))
    )
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '首装交接与当前安装收据不一致。')
    const directory = ownedOperationDirectory(appRoot, operationId)
    const priorEvidence = previous?.failureEvidence as
      | { excludedVersions?: Record<string, string[]> }
      | undefined
    const metadata: ReleaseMetadata = {
      excludedVersions: Object.assign(Object.create(null), priorEvidence?.excludedVersions),
    }
    const evidence = () => ({
      excludedVersions: metadata.excludedVersions,
      t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
    })
    let manifest: Record<string, unknown> = {
      ...previous,
      schemaVersion: 1,
      handoffProtocol: 1,
      writer: 'electron',
      operationId,
      kind: 'first_run',
      stage: 'preparing',
      status: 'in_progress',
      processHandoff: {
        owner: {
          pid: process.pid,
          startedAt: new Date(Date.now() - process.uptime() * 1000).toISOString(),
        },
        oldBackend: null,
      },
      installationReceiptSha256: preset.receiptSha256,
      target: {
        appVersion: preset.appVersion,
        targetSourceCommit: preset.sourceCommit,
        sdkVersion: preset.sdkVersion,
        pythonVersion: preset.pythonVersion,
        platform: preset.platform,
      },
      failureEvidence: evidence(),
    }
    let revision = replaceCheckpoint(file, checkpoint?.revision, manifest, assertHeld)
    const update = (patch: Record<string, unknown>) => {
      const next = { ...manifest, ...patch }
      revision = replaceCheckpoint(file, revision, next, assertHeld)
      manifest = next
    }
    let started = false
    let failurePhase = 'prepare_failed'
    try {
      await handoff.verifyTakeover()
      if (
        (await pathExists(join(appRoot, 'runtime', 'environment', 'venv'))) ||
        (await pathExists(join(dataRoot, 'config', 'plugin_registry.yaml')))
      )
        throw startupHandoffFailure(
          'STARTUP_FIRST_RUN_BASELINE_PRESENT',
          '检测到已有环境或插件注册表，请先预检已有安装。'
        )
      const { venvDir, candidateDigest } = await prepareInstalledCandidate(
        runtime,
        config,
        preset,
        directory,
        handoff,
        signal,
        assertHeld
      )
      const candidate = { venvDir, candidateDigest }
      const failure = await readReleaseMetadata(
        {
          ...resolveSolverPython(config),
          python: join(
            appRoot,
            candidate.venvDir,
            process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'
          ),
        },
        metadata,
        {
          checkYanks: true,
          requestedInstalls: preset.requestedInstalls,
          catalogTarget: {
            appVersion: preset.appVersion,
            manifest: join(directory, 'version-plugins.json'),
          },
        },
        signal
      )
      signal.throwIfAborted()
      if (failure || metadata.yanksStatus !== 'ok') {
        failurePhase = failure?.queryIncomplete ? 'query_incomplete' : 'unsolvable'
        throw new OperationFailure(
          failure?.code ?? 'STARTUP_PRESET_YANKED',
          'startup.handoff',
          failure?.retryable ?? false,
          failure?.message ?? '安装包锁定的预置插件已撤包。'
        )
      }
      await ensureInstallerIdle(appRoot)
      update({
        stage: 'backing_up',
        failureEvidence: evidence(),
        lock: {
          path: `runtime-state/operations/${operationId}/native.uv.lock`,
          sha256: preset.lockSha256,
          preservedVerbatim: true,
        },
        candidate,
      })
      const backup = await handoff.quiescentBackup('first_run')
      await ensureInstallerIdle(appRoot)
      signal.throwIfAborted()
      failurePhase = 'swap_failed'
      update({ stage: 'swapping', backup })
      await handoff.swap()
      failurePhase = 'startup_failed'
      update({ stage: 'verifying_boot' })
      signal.throwIfAborted()
      started = true
      const result = await backend.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, true, {
        requireBusinessReady: true,
      })
      signal.throwIfAborted()
      if (!result.success)
        throw startupHandoffFailure(
          result.code ?? 'STARTUP_PRESET_BACKEND_FAILED',
          result.error ?? '首次启动的后端未就绪。'
        )
      update({ stage: 'completed', status: 'ready' })
      saveVersion()
      await archiveCompletedHandoff(appRoot, { operationId, revision }, handoff, assertHeld)
      signal.throwIfAborted()
      await backend.activateAfterHandoff()
    } catch (error) {
      if (started) {
        const stopped = await backend.stopBackend()
        if (!stopped.success)
          throw startupHandoffFailure(
            'STARTUP_PRESET_BACKEND_UNSETTLED',
            stopped.error ?? '无法确认首装后端已退出。'
          )
      }
      if (manifest.stage === 'completed' || signal.aborted) throw error
      const failure =
        error instanceof OperationFailure
          ? error
          : startupHandoffFailure('STARTUP_PRESET_FAILED', '首次启动预检或接管未完成。')
      update({
        status: 'needs_repair',
        failureEvidence: {
          ...evidence(),
          code: failure.code,
          outcome: failurePhase,
          failedStage: failure.failedStage,
          retryable: failure.retryable,
          recoveryResult: 'repair_required',
          revokedPackages: Object.entries(metadata.excludedVersions).flatMap(
            ([packageName, versions]) => versions.map(version => ({ packageName, version }))
          ),
        },
      })
      const repair = describeStartupRepair(manifest, revision)
      if (!repair) throw failure
      return repair.report
    }
  }
  if (checkpoint)
    return withStartupCheckpoint(
      runtime,
      appRoot,
      dataRoot,
      checkpoint,
      (previous, handoff, assertHeld) => apply(assertHeld, handoff, previous)
    )
  return runtime.withOperationLease(async assertHeld => {
    await ensureInstallerIdle(appRoot)
    if (await readStartupManifest(appRoot))
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '另一次启动交接已经开始。')
    return apply(assertHeld, new OperationHandoff(runtime, appRoot, dataRoot, operationId))
  })
}

/** 覆盖安装持同一操作锁准备新源码和环境，完成停稳备份后一次换入。 */
export async function applyInstalledFullUpgrade(
  runtime: InstalledStartupRuntime & Pick<RuntimeClient, 'baselineDigest' | 'solveCandidate'>,
  config: RuntimeLaunchConfig,
  preset: StartupInstalledPreset,
  checkpoint: StartupCheckpoint | undefined,
  signal: AbortSignal,
  backend: HandoffBackend,
  saveVersion: () => void
) {
  const { appRoot, dataRoot } = config
  const { originAppVersion } = preset
  const operationId = checkpoint?.operationId ?? preset.operationId
  if (!originAppVersion || compareVersions(originAppVersion, preset.appVersion) >= 0)
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_TARGET_MISMATCH',
      '无法确认覆盖安装的原版本与目标版本。'
    )
  const file = activeManifest(appRoot)
  const apply = async (
    assertHeld: () => void,
    handoff: OperationHandoff,
    previous?: Record<string, unknown>
  ) => {
    signal.throwIfAborted()
    const installed = await readStartupInstalledPreset(appRoot, preset.appVersion, originAppVersion)
    if (installed?.receiptSha256 !== preset.receiptSha256)
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '覆盖安装收据已变化。')
    const oldTarget = previous?.target as
      | { targetSourceCommit?: string; sdkVersion?: string; originAppVersion?: string }
      | undefined
    if (
      oldTarget &&
      (oldTarget.targetSourceCommit !== preset.sourceCommit ||
        oldTarget.sdkVersion !== preset.sdkVersion ||
        oldTarget.originAppVersion !== originAppVersion ||
        (previous?.installationReceiptSha256 &&
          previous.installationReceiptSha256 !== preset.receiptSha256))
    )
      throw startupHandoffFailure(
        'STARTUP_HANDOFF_TARGET_MISMATCH',
        '原升级记录与安装收据指定的版本、提交或 SDK 不一致。'
      )
    const directory = ownedOperationDirectory(appRoot, operationId)
    writeInstalledPreset(directory, preset, ['version-plugins.json'])
    const previousEvidence = previous?.failureEvidence as
      | { excludedVersions?: Record<string, string[]> }
      | undefined
    const metadata: ReleaseMetadata = {
      excludedVersions: Object.assign(Object.create(null), previousEvidence?.excludedVersions),
    }
    const evidence = () => ({
      excludedVersions: metadata.excludedVersions,
      t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
    })
    const processHandoff = previous?.processHandoff as { oldBackend?: unknown } | undefined
    let manifest: Record<string, unknown> = {
      ...previous,
      schemaVersion: 1,
      handoffProtocol: 1,
      writer: 'electron',
      operationId,
      kind: 'full_upgrade',
      stage: 'preparing',
      status: 'in_progress',
      installationReceiptSha256: preset.receiptSha256,
      processHandoff: {
        ...processHandoff,
        owner: {
          pid: process.pid,
          startedAt: new Date(Date.now() - process.uptime() * 1000).toISOString(),
        },
        oldBackend: processHandoff?.oldBackend ?? null,
      },
      target: {
        appVersion: preset.appVersion,
        originAppVersion,
        targetSourceCommit: preset.sourceCommit,
        sdkVersion: preset.sdkVersion,
        pythonVersion: preset.pythonVersion,
        platform: preset.platform,
      },
      baseline: previous?.baseline ?? { appVersion: originAppVersion },
      failureEvidence: evidence(),
    }
    let revision = replaceCheckpoint(file, checkpoint?.revision, manifest, assertHeld)
    const update = (patch: Record<string, unknown>) => {
      const next = { ...manifest, ...patch }
      revision = replaceCheckpoint(file, revision, next, assertHeld)
      manifest = next
    }
    const repair = (
      error: OperationFailure,
      outcome: NonNullable<PluginConflictReport['startupOutcome']>,
      conflicts: PluginConflictRow[] = [],
      recoveryResult: PluginConflictReport['recovery'] = 'repair_required'
    ) => {
      update({
        status: 'needs_repair',
        failureEvidence: {
          ...evidence(),
          code: error.code,
          outcome,
          failedStage: error.failedStage,
          retryable: error.retryable,
          recoveryResult,
          conflicts,
          revokedPackages: Object.entries(metadata.excludedVersions).flatMap(
            ([packageName, versions]) => versions.map(version => ({ packageName, version }))
          ),
        },
      })
      return describeStartupRepair(manifest, revision)!.report
    }
    let attemptedStart = false
    let phase: NonNullable<PluginConflictReport['startupOutcome']> = 'prepare_failed'
    try {
      await handoff.verifyTakeover()
      const workspace = await runtime.run(['workspace', 'check'])
      const environment = await runtime.baselineDigest()
      const source = resolveSolverPython(config)
      const { commit, version, healthy } = workspace.result.details
      const { environmentDigest } = environment.result.details
      if (
        !workspace.success ||
        workspace.protocolErrors.length ||
        healthy !== true ||
        typeof commit !== 'string' ||
        !/^[0-9a-f]{40}$/.test(commit) ||
        typeof version !== 'string' ||
        compareVersions(version, originAppVersion) !== 0 ||
        !environment.success ||
        environment.protocolErrors.length ||
        typeof environmentDigest !== 'string' ||
        !/^sha256:[0-9a-f]{64}$/.test(environmentDigest)
      )
        throw startupHandoffFailure(
          'STARTUP_DIRECT_INSTALL_BASELINE_UNCONFIRMED',
          '无法确认升级前的现役源码和环境。'
        )
      const stagedSourceDir = await stageInstalledSource(runtime, preset, operationId)
      signal.throwIfAborted()
      const stagedSourceRoot = join(appRoot, stagedSourceDir)
      // 覆盖安装可能来自没有 T02/T06 命令的旧版，使用已核验的新版只读代码读取旧基线。
      const queries = { ...source, repoRoot: stagedSourceRoot }
      const current = await readHotUpdateBaseline(source, signal, stagedSourceRoot)
      const baseline = {
        appVersion: originAppVersion,
        sourceCommit: commit,
        sdkVersion: current.sdkVersion,
        environmentDigest,
        installedPluginsDigest: current.installedPluginsDigest,
      }
      const confirmed = previous?.baseline as Partial<RuntimeSolverInput['baseline']> | undefined
      if (
        (confirmed?.sourceCommit && confirmed.sourceCommit !== baseline.sourceCommit) ||
        (confirmed?.sdkVersion && confirmed.sdkVersion !== baseline.sdkVersion) ||
        (confirmed?.environmentDigest &&
          confirmed.environmentDigest !== baseline.environmentDigest) ||
        (confirmed?.installedPluginsDigest &&
          confirmed.installedPluginsDigest !== baseline.installedPluginsDigest)
      )
        throw startupHandoffFailure(
          'STARTUP_UPGRADE_BASELINE_CHANGED',
          '现役源码、环境或插件基线已发生变化。'
        )
      update({ baseline, candidate: { stagedSourceDir } })
      const catalogTarget = {
        appVersion: preset.appVersion,
        originAppVersion,
        manifest: join(directory, 'version-plugins.json'),
      }
      const metadataError = await readReleaseMetadata(
        queries,
        metadata,
        {
          catalogTarget,
          checkYanks: true,
          requestedInstalls: preset.requestedInstalls,
        },
        signal
      )
      signal.throwIfAborted()
      if (metadataError)
        return repair(
          new OperationFailure(
            metadataError.code,
            'candidate.input',
            Boolean(metadataError.retryable),
            metadataError.message
          ),
          'query_incomplete'
        )
      const { hostDependencies, hostConstraints, sources } = JSON.parse(
        preset.files.get('solver-input.json')!.toString('utf8')
      )
      const preview = await readSolverInputPreview(
        { ...queries, repoRoot: source.repoRoot, stagedSourceRoot },
        {
          operationKind: 'full_upgrade',
          operationId,
          target: {
            appVersion: preset.appVersion,
            originAppVersion,
            targetSourceCommit: preset.sourceCommit,
            sdkVersion: preset.sdkVersion,
            pythonVersion: preset.pythonVersion,
            platform: preset.platform,
          },
          catalog: metadata.catalog,
          hostDependencies,
          hostConstraints,
          sources,
          excludedVersions: metadata.excludedVersions,
        },
        signal,
        stagedSourceRoot
      )
      signal.throwIfAborted()
      if (preview.status === 'error')
        return repair(
          new OperationFailure(
            preview.code,
            'candidate.input',
            Boolean(preview.retryable),
            preview.message
          ),
          preview.queryIncomplete ? 'query_incomplete' : 'prepare_failed'
        )
      if (!preview.readyToSolve || preview.uninstallConflicts.length) {
        const report = uninstallConflictReport(
          operationId,
          preview.uninstallConflicts,
          preview.plugins
        )
        return repair(
          new OperationFailure(
            report.code ?? 'UNINSTALL_CONFLICT',
            report.stage,
            false,
            report.message
          ),
          'unsolvable',
          report.conflicts
        )
      }
      const ensured = await runtime.run(['environment', 'ensure'])
      if (!ensured.success || ensured.protocolErrors.length) throw runtimeStartupFailure(ensured)
      const solved = await runtime.solveCandidate({
        operationId,
        solverInput: { ...preview.solverInput, baseline, stagedSourceDir },
        plugins: preview.plugins,
      })
      signal.throwIfAborted()
      if (!solved.success || solved.protocolErrors.length) {
        const report = solved.conflictReport
        if (report)
          return repair(
            new OperationFailure(
              report.code ?? solved.code,
              report.stage,
              report.retryable,
              report.message
            ),
            report.outcome === 'unsolvable'
              ? 'unsolvable'
              : report.outcome === 'query_incomplete'
                ? 'query_incomplete'
                : 'prepare_failed',
            report.conflicts
          )
        throw runtimeStartupFailure(solved)
      }
      const lockSha256 = solved.result.details.lockSha256
      if (
        solved.hello.operationId !== operationId ||
        solved.result.operationId !== operationId ||
        typeof lockSha256 !== 'string' ||
        !/^[0-9a-f]{64}$/.test(lockSha256)
      )
        throw startupHandoffFailure(
          'STARTUP_PRESET_CANDIDATE_INVALID',
          '求解结果缺少对应操作的原生锁。'
        )
      const candidate = await verifyStartupCandidate(
        runtime,
        preset,
        operationId,
        lockSha256,
        signal,
        stagedSourceDir
      )
      const requestedInstalls = selectedPluginWheels(candidate.wheels, preview.plugins, preset)
      metadata.yanksChecked = false
      const fresh = await readReleaseMetadata(
        queries,
        metadata,
        {
          checkYanks: true,
          requestedInstalls,
        },
        signal
      )
      // 两次查询共享排除集。允许替换已撤回的旧版本，但新锁不能选中任何排除版本。
      signal.throwIfAborted()
      if (fresh)
        return repair(
          new OperationFailure(
            fresh.code,
            'candidate.verify',
            Boolean(fresh.retryable),
            fresh.message
          ),
          'query_incomplete'
        )
      if (
        requestedInstalls.some(({ packageName, version }) =>
          metadata.excludedVersions[packageName]?.includes(version)
        )
      )
        return repair(
          new OperationFailure(
            'STARTUP_UPGRADE_YANKED',
            'candidate.verify',
            false,
            '候选版本已撤包。'
          ),
          'unsolvable'
        )
      await ensureInstallerIdle(appRoot)
      const rechecked = await readHotUpdateBaseline(source, signal, stagedSourceRoot)
      if (
        rechecked.sdkVersion !== baseline.sdkVersion ||
        rechecked.installedPluginsDigest !== baseline.installedPluginsDigest
      )
        throw startupHandoffFailure(
          'STARTUP_UPGRADE_BASELINE_CHANGED',
          '候选准备期间插件基线已变化。'
        )
      update({
        stage: 'backing_up',
        failureEvidence: evidence(),
        lock: {
          path: `runtime-state/operations/${operationId}/native.uv.lock`,
          sha256: lockSha256,
          preservedVerbatim: true,
        },
        candidate: {
          venvDir: candidate.venvDir,
          candidateDigest: candidate.candidateDigest,
          stagedSourceDir,
        },
      })
      const backup = await handoff.quiescentBackup('full_upgrade')
      if (backup.restoreRequiredBeforeConfigLoad !== true)
        throw startupHandoffFailure(
          'STARTUP_UPGRADE_BACKUP_INVALID',
          '整包升级需要可恢复的同批数据备份。'
        )
      await ensureInstallerIdle(appRoot)
      signal.throwIfAborted()
      phase = 'swap_failed'
      update({ stage: 'swapping', backup })
      const swapped = await handoff.swap()
      const retained = swapped.preservedPrevious as
        | { venvDir?: string; sourceDir?: string }
        | undefined
      if (
        retained?.venvDir !== `runtime/previous/${operationId}/venv` ||
        retained.sourceDir !== `runtime/previous/${operationId}/repo`
      )
        throw startupHandoffFailure(
          'STARTUP_UPGRADE_SWAP_UNCONFIRMED',
          'Runtime 未确认保留升级前的环境和源码。'
        )
      phase = 'startup_failed'
      update({ stage: 'verifying_boot', preservedPrevious: retained })
      signal.throwIfAborted()
      attemptedStart = true
      const started = await startHandoffBackend(backend, operationId, manifest)
      signal.throwIfAborted()
      if (!started.success)
        throw startupHandoffFailure(
          started.code ?? 'STARTUP_UPGRADE_BACKEND_FAILED',
          started.error ?? '升级后的后端未就绪。'
        )
      update({ stage: 'completed', status: 'ready' })
      saveVersion()
      await archiveCompletedHandoff(appRoot, { operationId, revision }, handoff, assertHeld)
      signal.throwIfAborted()
      await backend.activateAfterHandoff()
    } catch (error) {
      if (attemptedStart) {
        const stopped = await backend.stopBackend()
        if (!stopped.success)
          throw startupHandoffFailure(
            'STARTUP_UPGRADE_BACKEND_UNSETTLED',
            stopped.error ?? '无法确认新后端已退出。'
          )
      }
      if (manifest.stage === 'completed' || signal.aborted) throw error
      const failure =
        error instanceof OperationFailure
          ? error
          : startupHandoffFailure('STARTUP_UPGRADE_FAILED', '整包升级接管失败。')
      if (attemptedStart && manifest.stage === 'verifying_boot') {
        update({ stage: 'rolling_back' })
        const recovered = await handoff.recover()
        if (recovered.recoveryResult !== 'retained_new_sdk_restored_data')
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_RECOVERY_UNCONFIRMED',
            '未确认整包升级的数据还原结果。'
          )
        return repair(failure, phase, [], 'retained_new_sdk_restored_data')
      }
      return repair(failure, phase)
    }
  }
  if (checkpoint)
    return withStartupCheckpoint(
      runtime,
      appRoot,
      dataRoot,
      checkpoint,
      (previous, handoff, assertHeld) => apply(assertHeld, handoff, previous)
    )
  return runtime.withOperationLease(async assertHeld => {
    await ensureInstallerIdle(appRoot)
    if (await readStartupManifest(appRoot))
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '另一次启动交接已经开始。')
    return apply(assertHeld, new OperationHandoff(runtime, appRoot, dataRoot, operationId))
  })
}

/** 只核对丢失回执的换入。正常接管仍需复核发行、基线与撤包状态。 */
export async function inspectInterruptedSwap(
  runtime: StartupHandoffRuntime,
  appRoot: string,
  dataRoot: string,
  checkpoint: StartupCheckpoint
): Promise<never> {
  return withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (_, handoff, assertHeld) => {
      const result = await handoff.verifyTakeover()
      assertHeld()
      assertCheckpoint(activeManifest(appRoot), checkpoint.revision)
      if (result.nextStage === 'verifying_boot')
        throw startupHandoffFailure(
          'STARTUP_HANDOFF_SWAP_AWAITING_BOOT',
          '已确认候选环境换入。完成启动复核前，请保留原环境和备份。'
        )
      throw startupHandoffFailure(
        'STARTUP_HANDOFF_SWAP_UNCONFIRMED',
        '未确认候选环境已完整换入，请保留交接记录和备份。'
      )
    }
  )
}

function handoffQuerySource(
  config: RuntimeLaunchConfig,
  operationId: string,
  receipt: { venvDir?: unknown; sourceDir?: unknown },
  area: 'candidates' | 'previous'
) {
  const { venvDir, sourceDir } = receipt
  const operation = `runtime/${area}/${operationId}`
  if (
    (venvDir !== 'runtime/environment/venv' && venvDir !== operation + '/venv') ||
    (sourceDir !== 'repo' && sourceDir !== operation + '/repo')
  )
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_QUERY_SOURCE_INVALID',
      'Runtime 未确认撤包查询所用的源码和环境。'
    )
  const venv = join(config.appRoot, venvDir)
  return {
    ...resolveSolverPython(config),
    repoRoot: join(config.appRoot, sourceDir),
    python:
      process.platform === 'win32'
        ? join(venv, 'Scripts', 'python.exe')
        : join(venv, 'bin', 'python'),
  }
}

/** 核对实际候选与现时撤包状态，再继续换入或验证已换入的环境。 */
export async function resumeInterruptedCandidateSwap(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  preset: StartupInstalledPreset | undefined,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend,
  saveVersion?: () => void
) {
  const { appRoot, dataRoot } = config
  const { operationId } = checkpoint
  const file = activeManifest(appRoot)
  const result = await withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      const target = manifest.target as Record<string, unknown>
      const baseline = manifest.baseline as Record<string, unknown> | undefined
      const first = manifest.kind === 'first_run'
      const hot = manifest.kind === 'same_sdk_hot_update'
      const previous = manifest.failureEvidence as {
        excludedVersions?: Record<string, string[]>
        retryable?: boolean
        outcome?: string
      }
      if (
        manifest.stage !== 'swapping' ||
        (manifest.status !== 'in_progress' &&
          !(
            manifest.status === 'needs_repair' &&
            previous?.outcome === 'query_incomplete' &&
            previous.retryable
          )) ||
        (hot
          ? target.appVersion !== baseline?.appVersion ||
            target.sdkVersion !== baseline?.sdkVersion ||
            typeof target.targetSourceCommit !== 'string' ||
            target.targetSourceCommit === baseline?.sourceCommit
          : (!first && manifest.kind !== 'full_upgrade') ||
            !preset ||
            manifest.installationReceiptSha256 !== preset.receiptSha256 ||
            target.appVersion !== preset.appVersion ||
            target.targetSourceCommit !== preset.sourceCommit ||
            (!first && target.originAppVersion !== preset.originAppVersion))
      )
        throw startupHandoffFailure(
          'STARTUP_HANDOFF_TARGET_MISMATCH',
          '无法确认中断换入的目标与启动记录。'
        )

      let revision = checkpoint.revision
      const update = (patch: Record<string, unknown>) => {
        const next = { ...manifest, ...patch }
        revision = replaceCheckpoint(file, revision, next, assertHeld)
        manifest = next
      }
      const metadata: ReleaseMetadata = {
        excludedVersions: Object.assign(Object.create(null), previous?.excludedVersions),
      }
      const evidence = () => ({
        ...previous,
        excludedVersions: metadata.excludedVersions,
        t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
      })
      const repair = (
        error: OperationFailure,
        outcome: 'query_incomplete' | 'unsolvable' | 'swap_failed' | 'startup_failed',
        recoveryResult = 'repair_required'
      ) => {
        update({
          status: 'needs_repair',
          failureEvidence: {
            ...evidence(),
            outcome,
            failedStage: error.failedStage,
            code: error.code,
            retryable: error.retryable,
            recoveryResult,
            revokedPackages: Object.entries(metadata.excludedVersions).flatMap(
              ([packageName, versions]) => versions.map(version => ({ packageName, version }))
            ),
          },
        })
        return { report: describeStartupRepair(manifest, revision)!.report }
      }
      const rollBack = () => {
        update({ stage: 'rolling_back', status: 'in_progress', failureEvidence: evidence() })
        return { rollback: { operationId, revision } }
      }

      try {
        signal.throwIfAborted()
        if (hot && isSkippedHotUpdate(appRoot, target.targetSourceCommit as string))
          return rollBack()
        const verified = await handoff.verifyTakeover()
        const receipt = verified.candidateVerification as
          | {
              venvDir?: unknown
              sourceDir?: unknown
              candidateDigest?: unknown
              lockSha256?: unknown
              releases?: unknown
            }
          | undefined
        const candidate = manifest.candidate as { candidateDigest?: string } | undefined
        const lock = manifest.lock as { sha256?: string } | undefined
        if (
          !receipt ||
          !candidate?.candidateDigest ||
          receipt.candidateDigest !== candidate.candidateDigest ||
          !lock?.sha256 ||
          receipt.lockSha256 !== lock.sha256 ||
          !Array.isArray(receipt.releases)
        )
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_CANDIDATE_UNCONFIRMED',
            'Runtime 未确认实际候选及其锁定发行包。'
          )
        const requestedInstalls = receipt.releases.map(
          (item: { package?: string; version?: string } | null) => {
            if (
              typeof item?.package !== 'string' ||
              typeof item.version !== 'string' ||
              !item.package ||
              !item.version
            )
              throw startupHandoffFailure(
                'STARTUP_HANDOFF_CANDIDATE_UNCONFIRMED',
                '候选中的发行包清单无法核对。'
              )
            const packageName = canonicalPackage(item.package)
            return { packageName, pluginName: packageName, version: item.version }
          }
        )
        const failure = await readReleaseMetadata(
          handoffQuerySource(config, operationId, receipt, 'candidates'),
          metadata,
          { candidateOnly: true, checkYanks: true, requestedInstalls },
          signal
        )
        signal.throwIfAborted()
        await ensureInstallerIdle(appRoot)
        if (failure || !metadata.yanksStatus)
          return repair(
            new OperationFailure(
              failure?.code ?? 'YANK_QUERY_INCOMPLETE',
              'candidate.verify',
              true,
              failure?.message ?? '未能查清候选撤包状态。'
            ),
            'query_incomplete'
          )
        if (metadata.yanksStatus === 'yanked') {
          if (hot) return rollBack()
          return repair(
            new OperationFailure(
              'STARTUP_HANDOFF_CANDIDATE_YANKED',
              'candidate.verify',
              false,
              '中断换入的候选包含已撤回的版本。'
            ),
            'unsolvable'
          )
        }
        update({ status: 'in_progress', failureEvidence: evidence() })
        const activated = verified.nextStage === 'verifying_boot' ? verified : await handoff.swap()
        const retained = activated.preservedPrevious as
          | { venvDir?: string; sourceDir?: string }
          | undefined
        if (
          !first &&
          (retained?.venvDir !== `runtime/previous/${operationId}/venv` ||
            retained.sourceDir !== `runtime/previous/${operationId}/repo`)
        )
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_SWAP_UNCONFIRMED',
            'Runtime 未确认保留本次换入前的环境和源码。'
          )
        update({ stage: 'verifying_boot', preservedPrevious: activated.preservedPrevious })
      } catch (error) {
        signal.throwIfAborted()
        await ensureInstallerIdle(appRoot)
        if (hot) return rollBack()
        const failure =
          error instanceof OperationFailure
            ? error
            : startupHandoffFailure('STARTUP_HANDOFF_SWAP_UNCONFIRMED', '未能确认中断换入的候选。')
        return repair(failure, 'swap_failed')
      }

      signal.throwIfAborted()
      try {
        const started = first
          ? await backend.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, true, {
              requireBusinessReady: true,
            })
          : await startHandoffBackend(backend, operationId, manifest)
        signal.throwIfAborted()
        if (!started.success)
          throw startupHandoffFailure(
            started.code ?? 'STARTUP_HANDOFF_RESUMED_BOOT_FAILED',
            started.error ?? '候选环境未能完成业务启动。'
          )
      } catch (error) {
        const stopped = await backend.stopBackend()
        if (!stopped.success || signal.aborted) throw error
        if (hot) return rollBack()
        let recoveryResult = 'repair_required'
        if (!first) {
          rollBack()
          const recovered = await handoff.recover()
          if (recovered.recoveryResult === 'retained_new_sdk_restored_data')
            recoveryResult = recovered.recoveryResult
        }
        const failure =
          error instanceof OperationFailure
            ? error
            : startupHandoffFailure(
                'STARTUP_HANDOFF_RESUMED_BOOT_FAILED',
                '候选环境未能完成业务启动。'
              )
        return repair(failure, 'startup_failed', recoveryResult)
      }
      try {
        update({ stage: 'completed', status: 'ready' })
        saveVersion?.()
        await archiveCompletedHandoff(appRoot, { operationId, revision }, handoff, assertHeld)
        signal.throwIfAborted()
        await backend.activateAfterHandoff()
      } catch (error) {
        const stopped = await backend.stopBackend()
        if (!stopped.success)
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_BACKEND_UNSETTLED',
            stopped.error ?? '无法确认后端已退出。'
          )
        throw error
      }
    }
  )
  if (result && 'rollback' in result)
    return recoverInterruptedHotUpdate(runtime, config, result.rollback, signal, backend)
  return result?.report
}

export async function recordInterruptedFirstRun(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint
) {
  return withStartupCheckpoint(
    runtime,
    config.appRoot,
    config.dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      await handoff.verifyTakeover()
      const repair = {
        ...manifest,
        status: 'needs_repair',
        failureEvidence: {
          ...(manifest.failureEvidence as object),
          code: 'STARTUP_FIRST_RUN_INTERRUPTED',
          outcome: 'startup_failed',
          failedStage: 'verifying_boot',
          retryable: false,
          recoveryResult: 'repair_required',
        },
      }
      const revision = replaceCheckpoint(
        activeManifest(config.appRoot),
        checkpoint.revision,
        repair,
        assertHeld
      )
      return describeStartupRepair(repair, revision)!.report
    }
  )
}

/** 整包换入后中断可能已有配置迁移写入。停稳还原数据，再返回离线修复。 */
export async function recoverInterruptedFullUpgrade(
  runtime: StartupHandoffRuntime,
  appRoot: string,
  dataRoot: string,
  checkpoint: StartupCheckpoint
) {
  try {
    return await withStartupCheckpoint(
      runtime,
      appRoot,
      dataRoot,
      checkpoint,
      async (manifest, handoff, assertHeld) => {
        if (
          manifest.kind !== 'full_upgrade' ||
          manifest.status !== 'in_progress' ||
          (manifest.stage !== 'verifying_boot' && manifest.stage !== 'rolling_back')
        )
          throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '启动交接已离开可恢复阶段。')

        const file = activeManifest(appRoot)
        await handoff.verifyTakeover()
        const rollingBack = { ...manifest, stage: 'rolling_back' }
        const revision =
          manifest.stage === 'rolling_back'
            ? checkpoint.revision
            : replaceCheckpoint(file, checkpoint.revision, rollingBack, assertHeld)
        assertHeld()
        assertCheckpoint(file, revision)
        const result = await handoff.recover()
        if (result.recoveryResult !== 'retained_new_sdk_restored_data')
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_RECOVERY_UNCONFIRMED',
            '未确认整包升级的数据还原结果。'
          )

        const repair = {
          ...rollingBack,
          status: 'needs_repair',
          failureEvidence: {
            ...(manifest.failureEvidence as Record<string, unknown>),
            outcome: 'startup_failed',
            code: 'STARTUP_UPGRADE_INTERRUPTED',
            failedStage: 'verifying_boot',
            retryable: false,
            persistAsActiveNeedsRepair: true,
            recoveryResult: result.recoveryResult,
          },
        }
        const repairRevision = replaceCheckpoint(file, revision, repair, assertHeld)
        return describeStartupRepair(repair, repairRevision)!.report
      }
    )
  } catch (error) {
    if (error instanceof OperationFailure) throw error
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_RECOVERY_FAILED',
      `暂时无法恢复中断的整包升级：${error instanceof Error ? error.message : String(error)}`
    )
  }
}

function startHandoffBackend(
  backend: HandoffBackend,
  operationId: string,
  manifest: Record<string, unknown>
) {
  const process = manifest.processHandoff as
    | { oldBackend?: { timedResumeFrom?: string } }
    | undefined
  const timedResumeFrom = Date.parse(process?.oldBackend?.timedResumeFrom ?? '')
  return backend.startForHandoff(
    {
      AUTO_MAS_OPERATION_ID: operationId,
      AUTO_MAS_START_REASON: 'update_restart',
      AUTO_MAS_TIMED_RESUME_FROM: Number.isFinite(timedResumeFrom)
        ? new Date(timedResumeFrom).toISOString()
        : undefined,
    },
    true,
    { requireBusinessReady: true }
  )
}

/** 接管已确认的同 SDK 候选。准备证据发生变化时，停在换入前。 */
export async function applyPreparedHotUpdate(
  runtime: StartupHandoffRuntime &
    Pick<RuntimeClient, 'baselineDigest' | 'verifyCandidate' | 'run'>,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend
) {
  const { appRoot, dataRoot } = config
  const { operationId } = checkpoint
  const file = activeManifest(appRoot)
  let backendStartAttempted = false
  try {
    const rollback = await withStartupCheckpoint(
      runtime,
      appRoot,
      dataRoot,
      checkpoint,
      async (manifest, handoff, assertHeld) => {
        const target = manifest.target as Record<string, unknown>
        const baseline = manifest.baseline as Record<string, unknown> | undefined
        const lock = manifest.lock as Record<string, unknown> | undefined
        const candidate = manifest.candidate as Record<string, unknown> | undefined
        const decisions = manifest.userDecisions as { confirmedAt?: string } | undefined
        if (
          manifest.kind !== 'same_sdk_hot_update' ||
          !(
            (manifest.stage === 'handoff_pending' && manifest.status === 'waiting_handoff') ||
            (manifest.stage === 'backing_up' && manifest.status === 'in_progress')
          ) ||
          typeof target?.sdkVersion !== 'string' ||
          typeof target.targetSourceCommit !== 'string' ||
          typeof target.platform !== 'string' ||
          typeof target.pythonVersion !== 'string' ||
          baseline?.appVersion !== target.appVersion ||
          baseline?.sdkVersion !== target.sdkVersion ||
          typeof baseline?.sourceCommit !== 'string' ||
          baseline.sourceCommit === target.targetSourceCommit ||
          lock?.path !== `runtime-state/operations/${operationId}/native.uv.lock` ||
          typeof lock.sha256 !== 'string' ||
          !/^[0-9a-f]{64}$/.test(lock.sha256) ||
          lock.preservedVerbatim !== true ||
          candidate?.venvDir !== `runtime/candidates/${operationId}/venv` ||
          candidate.stagedSourceDir !== `runtime/candidates/${operationId}/repo` ||
          typeof candidate.candidateDigest !== 'string' ||
          !/^sha256:[0-9a-f]{64}$/.test(candidate.candidateDigest) ||
          !Number.isFinite(Date.parse(decisions?.confirmedAt ?? ''))
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_CANDIDATE_INVALID',
            '热更候选或确认记录不完整，请重新预检。'
          )
        if (isSkippedHotUpdate(appRoot, target.targetSourceCommit))
          throw startupHandoffFailure('STARTUP_HOTUPDATE_SKIPPED', '本提交已回退，请重新检查更新。')

        await handoff.verifyTakeover()
        signal.throwIfAborted()
        const workspace = await runtime.run(['workspace', 'check'])
        const environment = await runtime.baselineDigest()
        const source = resolveSolverPython(config)
        const current = await readHotUpdateBaseline(source, signal)
        if (
          !workspace.success ||
          workspace.protocolErrors.length ||
          workspace.result.details.healthy !== true ||
          workspace.result.details.version !== baseline.appVersion ||
          workspace.result.details.commit !== baseline.sourceCommit ||
          !environment.success ||
          environment.protocolErrors.length ||
          environment.result.details.environmentDigest !== baseline.environmentDigest ||
          current.sdkVersion !== baseline.sdkVersion ||
          current.installedPluginsDigest !== baseline.installedPluginsDigest
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_BASELINE_CHANGED',
            '现役源码或插件基线已变化，请重新预检并确认。'
          )

        const verified = await runtime.verifyCandidate({
          operationId,
          expectedDigest: candidate.candidateDigest,
        })
        const receipt = verified.result.details
        if (
          !verified.success ||
          verified.exitCode !== 0 ||
          verified.protocolErrors.length ||
          verified.hello.operationId !== operationId ||
          verified.result.operationId !== operationId ||
          receipt.operationId !== operationId ||
          receipt.verified !== true ||
          receipt.candidateDigest !== candidate.candidateDigest ||
          receipt.lockSha256 !== lock.sha256 ||
          receipt.targetSourceCommit !== target.targetSourceCommit ||
          receipt.stagedSourceDir !== candidate.stagedSourceDir ||
          receipt.sdkVersion !== target.sdkVersion ||
          receipt.platform !== target.platform ||
          receipt.pythonVersion !== target.pythonVersion ||
          !Array.isArray(receipt.wheels)
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_CANDIDATE_INVALID',
            'Runtime 核验的候选与已确认方案不一致。'
          )

        const requestedInstalls = []
        for (const wheel of receipt.wheels) {
          if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string')
            throw startupHandoffFailure(
              'STARTUP_HOTUPDATE_CANDIDATE_INVALID',
              '候选锁缺少有效的包版本。'
            )
          const pluginName = current.packages.get(canonicalPackage(wheel.package))
          if (pluginName)
            requestedInstalls.push({
              pluginName,
              packageName: wheel.package,
              version: wheel.version,
            })
        }
        const previous = manifest.failureEvidence as
          | { excludedVersions?: Record<string, string[]> }
          | undefined
        const metadata: ReleaseMetadata = {
          excludedVersions: Object.assign(Object.create(null), previous?.excludedVersions),
        }
        const failure = await readReleaseMetadata(
          source,
          metadata,
          { checkYanks: true, requestedInstalls },
          signal
        )
        signal.throwIfAborted()
        const evidence = {
          ...previous,
          excludedVersions: metadata.excludedVersions,
          t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
        }
        const exclusions = Object.keys(metadata.excludedVersions)
          .sort()
          .map(name => [name, metadata.excludedVersions[name]])
        const revokedDigest =
          'sha256:' + createHash('sha256').update(JSON.stringify(exclusions), 'utf8').digest('hex')
        if (
          failure ||
          metadata.yanksStatus !== 'ok' ||
          revokedDigest !== baseline.revocationSnapshotDigest
        ) {
          replaceCheckpoint(
            file,
            checkpoint.revision,
            { ...manifest, failureEvidence: evidence },
            assertHeld
          )
          throw new OperationFailure(
            failure?.code ?? 'STARTUP_HOTUPDATE_YANKS_CHANGED',
            'startup.handoff',
            failure?.retryable ?? false,
            failure?.message ?? '撤包状态已变化，请重新预检并确认。'
          )
        }
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        const backingUp = {
          ...manifest,
          status: 'in_progress',
          stage: 'backing_up',
          failureEvidence: evidence,
        }
        let revision = replaceCheckpoint(file, checkpoint.revision, backingUp, assertHeld)
        const backup = await handoff.quiescentBackup('same_sdk_hot_update')
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        const rechecked = await readHotUpdateBaseline(source, signal)
        if (
          backup.restoreRequiredBeforeConfigLoad !== true ||
          rechecked.sdkVersion !== current.sdkVersion ||
          rechecked.installedPluginsDigest !== current.installedPluginsDigest
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_BASELINE_CHANGED',
            '无法确认备份后的插件基线仍可回退。'
          )
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        const swapping = { ...backingUp, stage: 'swapping', backup }
        revision = replaceCheckpoint(file, revision, swapping, assertHeld)
        const swapped = await handoff.swap()
        const preserved = swapped.preservedPrevious as
          | { venvDir?: string; sourceDir?: string }
          | undefined
        if (
          preserved?.venvDir !== `runtime/previous/${operationId}/venv` ||
          preserved.sourceDir !== `runtime/previous/${operationId}/repo`
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_SWAP_UNCONFIRMED',
            'Runtime 未确认保留本次热更的旧环境和源码。'
          )
        const verifying = {
          ...swapping,
          stage: 'verifying_boot',
          preservedPrevious: swapped.preservedPrevious,
        }
        revision = replaceCheckpoint(file, revision, verifying, assertHeld)
        signal.throwIfAborted()
        backendStartAttempted = true
        const started = await startHandoffBackend(backend, operationId, manifest)
        signal.throwIfAborted()
        if (!started.success) {
          const stopped = await backend.stopBackend()
          if (!stopped.success)
            throw startupHandoffFailure(
              'STARTUP_HOTUPDATE_BACKEND_UNSETTLED',
              stopped.error ?? '无法确认新后端已退出。'
            )
          backendStartAttempted = false
          return { operationId, revision }
        }
        const completed = { ...verifying, stage: 'completed', status: 'ready' }
        revision = replaceCheckpoint(file, revision, completed, assertHeld)
        await archiveCompletedHandoff(appRoot, { operationId, revision }, handoff, assertHeld)
        signal.throwIfAborted()
        await backend.activateAfterHandoff()
      }
    )
    if (rollback)
      return await recoverInterruptedHotUpdate(runtime, config, rollback, signal, backend)
  } catch (error) {
    if (backendStartAttempted) {
      const stopped = await backend.stopBackend()
      if (!stopped.success)
        throw startupHandoffFailure(
          'STARTUP_HOTUPDATE_BACKEND_UNSETTLED',
          stopped.error ?? '无法确认新后端已退出。'
        )
    }
    if (error instanceof OperationFailure || signal.aborted) throw error
    throw startupHandoffFailure(
      'STARTUP_HOTUPDATE_FAILED',
      '热更接管未完成，请查看操作记录或重试。'
    )
  }
}

/** 先核对旧注册表的发行版本，复核通过才允许 Runtime 换回原环境并还原数据。 */
export async function recoverInterruptedHotUpdate(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend
) {
  const { appRoot, dataRoot } = config
  let backendStartAttempted = false
  try {
    return await withStartupCheckpoint(
      runtime,
      appRoot,
      dataRoot,
      checkpoint,
      async (manifest, handoff, assertHeld) => {
        if (
          manifest.kind !== 'same_sdk_hot_update' ||
          manifest.status !== 'in_progress' ||
          (manifest.stage !== 'verifying_boot' && manifest.stage !== 'rolling_back')
        )
          throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '热更交接已离开可恢复阶段。')
        const target = manifest.target as {
          appVersion?: string
          sdkVersion?: string
          targetSourceCommit?: string
        }
        const baseline = manifest.baseline as
          | { appVersion?: string; sdkVersion?: string; sourceCommit?: string }
          | undefined
        if (
          !target.appVersion ||
          baseline?.appVersion !== target.appVersion ||
          !target.sdkVersion ||
          baseline?.sdkVersion !== target.sdkVersion ||
          baseline?.sourceCommit === target.targetSourceCommit
        )
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_TARGET_MISMATCH',
            '原环境与热更记录的版本或 SDK 不一致。'
          )

        signal.throwIfAborted()
        const file = activeManifest(appRoot)
        const rollingBack = { ...manifest, stage: 'rolling_back' }
        const rollbackStart =
          manifest.stage === 'rolling_back'
            ? checkpoint.revision
            : replaceCheckpoint(file, checkpoint.revision, rollingBack, assertHeld)
        const verified = await handoff.verifyTakeover()
        signal.throwIfAborted()
        const previous = manifest.failureEvidence as { excludedVersions?: Record<string, string[]> }
        const metadata: ReleaseMetadata = {
          excludedVersions: Object.assign(Object.create(null), previous?.excludedVersions),
        }
        const failure = await readReleaseMetadata(
          handoffQuerySource(config, checkpoint.operationId, verified, 'previous'),
          metadata,
          { checkYanks: true, rollback: { appRoot, operationId: checkpoint.operationId } },
          AbortSignal.any([signal, AbortSignal.timeout(80_000)])
        )
        signal.throwIfAborted()
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        const evidence = {
          ...previous,
          excludedVersions: metadata.excludedVersions,
          t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
          rollbackYanksStatus: metadata.yanksStatus ?? 'incomplete',
        }
        if (failure || metadata.yanksStatus !== 'ok') {
          replaceCheckpoint(
            file,
            rollbackStart,
            { ...rollingBack, failureEvidence: evidence },
            assertHeld
          )
          throw new OperationFailure(
            failure?.code ?? 'STARTUP_HOTUPDATE_ROLLBACK_REVOKED',
            'startup.handoff',
            failure?.retryable ?? false,
            failure?.message ?? '回退环境包含已撤回的插件版本，已保留原操作和备份。'
          )
        }
        const rollback = { ...rollingBack, failureEvidence: evidence }
        const revision = replaceCheckpoint(file, rollbackStart, rollback, assertHeld)
        const result = await handoff.recoverStartup()
        assertHeld()
        assertCheckpoint(file, revision)
        recordSkippedCommit(file, checkpoint.operationId, result.skippedCommit)
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        backendStartAttempted = true
        const started = await startHandoffBackend(backend, checkpoint.operationId, manifest)
        signal.throwIfAborted()
        if (started.success) {
          const completed = {
            ...rollback,
            stage: 'completed',
            status: 'rolled_back',
            failureEvidence: {
              ...evidence,
              outcome: 'startup_failed',
              code: 'STARTUP_HOTUPDATE_INTERRUPTED',
              failedStage: 'verifying_boot',
              retryable: false,
              persistAsActiveNeedsRepair: false,
              recoveryResult: 'restored_previous',
            },
          }
          const settledRevision = replaceCheckpoint(file, revision, completed, assertHeld)
          await archiveCompletedHandoff(
            appRoot,
            { operationId: checkpoint.operationId, revision: settledRevision },
            handoff,
            assertHeld
          )
          signal.throwIfAborted()
          await backend.activateAfterHandoff()
          return
        }
        const stopped = await backend.stopBackend()
        if (!stopped.success)
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_RESTART_UNSETTLED',
            stopped.error ?? '无法确认回退后的后端已退出。'
          )
        backendStartAttempted = false
        const repair = {
          ...rollback,
          status: 'needs_repair',
          failureEvidence: {
            ...evidence,
            outcome: 'startup_failed',
            code: 'STARTUP_HOTUPDATE_RESTART_FAILED',
            failedStage: 'verifying_boot',
            retryable: false,
            persistAsActiveNeedsRepair: true,
            recoveryResult: 'restored_previous',
          },
        }
        const repairRevision = replaceCheckpoint(file, revision, repair, assertHeld)
        return describeStartupRepair(repair, repairRevision)!.report
      }
    )
  } catch (error) {
    if (backendStartAttempted) {
      const stopped = await backend.stopBackend()
      if (!stopped.success)
        throw startupHandoffFailure(
          'STARTUP_HOTUPDATE_RESTART_UNSETTLED',
          stopped.error ?? '无法确认回退后的后端已退出。'
        )
    }
    if (error instanceof OperationFailure || signal.aborted) throw error
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_RECOVERY_FAILED',
      `暂时无法恢复中断的热更：${error instanceof Error ? error.message : String(error)}`
    )
  }
}

/** 恢复已完成但未归档的检查点。在本轮业务启动前核对旧记录并完成结算。 */
export async function settleStartupHandoff(
  runtime: StartupHandoffRuntime,
  appRoot: string,
  dataRoot: string,
  completed: StartupCheckpoint,
  saveVersion?: () => void
) {
  try {
    await withStartupCheckpoint(
      runtime,
      appRoot,
      dataRoot,
      completed,
      (_manifest, handoff, assertHeld) => {
        saveVersion?.()
        return archiveCompletedHandoff(appRoot, completed, handoff, assertHeld)
      }
    )
  } catch (error) {
    if (error instanceof OperationFailure) throw error
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_SETTLEMENT_FAILED',
      `暂时无法完成更新交接结算：${error instanceof Error ? error.message : String(error)}`
    )
  }
}

async function archiveCompletedHandoff(
  appRoot: string,
  completed: StartupCheckpoint,
  handoff: OperationHandoff,
  assertHeld: () => void
) {
  if (await handoff.settle())
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_CLEANUP_PENDING',
      '更新交接仍有资料等待清理，请重试。'
    )
  assertHeld()
  const file = activeManifest(appRoot)
  const history = join(dirname(file), 'history')
  mkdirSync(history, { recursive: true })
  if (
    !lstatSync(history).isDirectory() ||
    relative(join(realpathSync(dirname(file)), 'history'), realpathSync(history))
  )
    throw new Error('交接历史目录身份无效')
  const archive = join(history, completed.operationId + '.json')
  assertCheckpoint(file, completed.revision)
  try {
    linkSync(file, archive)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
    if (!lstatSync(archive).isFile() || readFileSync(archive, 'utf8') !== completed.revision)
      throw new Error('交接历史记录与当前记录不同')
  }
  unlinkSync(file)
}

/** 保留失败边界的事实；进程退出只能由本机 RuntimeClient 确认。 */
export interface StartupFailureContext {
  command?: string
  processExited?: boolean
  stage?: string
  failureKind?: string
  windowsError?: number
  businessDeferred?: boolean
  activationRequested?: true
  conflictReport?: PluginConflictReport
}

export function runtimeFailureContext(result: RuntimeRunResult): StartupFailureContext {
  const primary = result.errors.at(-1)
  const details = { ...result.result.details, ...primary?.details }
  const operationId = typeof details.operationId === 'string' ? details.operationId : undefined
  const stage = primary?.stage ?? result.result.stage
  return {
    command: result.hello.command,
    processExited: true,
    stage,
    failureKind: typeof details.failureKind === 'string' ? details.failureKind : undefined,
    windowsError: typeof details.windowsError === 'number' ? details.windowsError : undefined,
    businessDeferred: details.businessDeferred === true,
    conflictReport:
      result.conflictReport ??
      (operationId
        ? candidateConflictReport({ ...result.result, stage, details }, operationId)
        : undefined),
  }
}

interface StartupFailure {
  code?: string
  retryable?: boolean
  remediation?: RuntimeRemediation[]
  runtimeFailure?: StartupFailureContext
  networkUnavailable?: true
}

/** 只重放已有准备与启动操作，不将普通重试升级为重建或权限修复。 */
export function canRetryStartup(result: StartupFailure): boolean {
  if (
    !result.retryable ||
    result.runtimeFailure?.activationRequested ||
    result.runtimeFailure?.processExited === false
  )
    return false
  const context = result.runtimeFailure
  if (context?.failureKind === 'start_failed' && [5, 740].includes(context.windowsError ?? 0)) {
    return false
  }
  switch (result.code) {
    case 'RUNTIME_LATEST_UNAVAILABLE':
    case 'RUNTIME_BINARY_DOWNLOAD_FAILED':
      return result.networkUnavailable === true
    case 'RUNTIME_HANDSHAKE_TIMEOUT':
      return ['workspace check', 'bootstrap', 'environment ensure', 'dependencies sync'].includes(
        context?.command ?? ''
      )
    case 'UV_EXEC_FAILED':
      return (
        context?.stage === 'uv.verify' &&
        ['process_isolation_failed', 'output_read_failed'].includes(context.failureKind ?? '')
      )
    case 'NETWORK_UNAVAILABLE':
    case 'MIRROR_EXHAUSTED':
    case 'UV_DOWNLOAD_FAILED':
    case 'PYTHON_INSTALL_FAILED':
    case 'DEPENDENCY_SYNC_FAILED':
      return (
        result.remediation?.some(value =>
          ['retry', 'retry-other-mirror', 'retry-sync'].includes(value)
        ) === true
      )
    case 'BACKEND_HEALTH_TIMEOUT':
    case 'BACKEND_EXITED_BEFORE_READY':
    case 'BACKEND_SPAWN_FAILED':
      return context?.businessDeferred === true
    default:
      return false
  }
}
