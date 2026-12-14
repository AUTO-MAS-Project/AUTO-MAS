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
import { randomUUID } from 'node:crypto'
import { dirname, join, relative } from 'node:path'
import {
  activeManifest,
  OperationFailure,
  OperationHandoff,
  ULID_PATTERN as OPERATION_ID,
} from './operationHandoffService'
import { createCommandId, type RuntimeClient } from './runtime/client'
import {
  resolveRuntimeLaunchConfig,
  resolveRuntimeLaunchMode,
  type RuntimeLaunchConfig,
} from './runtime/launchConfig'
import { createRuntimeClient } from './runtime/runtimeClientFactory'
import type { BackendService } from './backendService'
import { compareVersions, RELEASE_VERSION } from './updateVersion'
import { isPreviousHandoffOwnerAlive } from './updateStaging'
import {
  canonicalPackage,
  type PluginConflictReport,
  type PluginConflictRow,
} from './runtime/pluginConflictReport'

export async function readStartupManifest(appRoot: string) {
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

/** 修复记录的原文也用于检查预检期间记录是否被其他进程替换。 */
export async function readStartupRepair(appRoot: string) {
  try {
    const record = await readStartupManifest(appRoot)
    if (record) return describeStartupRepair(record.manifest, record.revision)
  } catch {
    // 旧版或首次启动可以没有操作记录，继续显示启动流程原有的失败原因。
  }
}

export function describeStartupRepair(manifest: Record<string, unknown>, revision: string) {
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

export function startupHandoffFailure(code: string, message: string) {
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
export type StartupCheckpoint = { operationId: string; revision: string }
export type StartupHandoffRuntime = Pick<RuntimeClient, 'withOperationLease' | 'operation'>
export type HandoffBackend = Pick<
  BackendService,
  'startForHandoff' | 'activateAfterHandoff' | 'stopBackend'
>

export function canResumeSwap(manifest: Record<string, unknown>) {
  const evidence = manifest.failureEvidence as { outcome?: string; retryable?: boolean } | undefined
  return (
    manifest.stage === 'swapping' &&
    manifest.status === 'needs_repair' &&
    evidence?.retryable === true &&
    (evidence.outcome === 'query_incomplete' || evidence.outcome === 'swap_failed')
  )
}

// 独立安装的新版本只能取代尚未落位源码的失败首装，或同一起点、尚未开始换入的旧等待记录。
export function supersedesPendingUpgrade(
  manifest: Record<string, unknown>,
  version: string,
  initializedVersion?: string
) {
  const target = manifest.target as { appVersion?: string; originAppVersion?: string }
  if (
    manifest.backup ||
    manifest.preservedPrevious ||
    !target?.appVersion ||
    compareVersions(version, target.appVersion) <= 0
  )
    return false
  if (!initializedVersion)
    return (
      manifest.kind === 'first_run' &&
      manifest.stage === 'preparing' &&
      manifest.status === 'needs_repair'
    )
  const baseline = manifest.baseline as { appVersion?: string } | undefined
  return (
    manifest.kind === 'full_upgrade' &&
    manifest.stage === 'handoff_pending' &&
    manifest.status === 'waiting_handoff' &&
    !!target.originAppVersion &&
    !!baseline?.appVersion &&
    compareVersions(baseline.appVersion, initializedVersion) === 0 &&
    compareVersions(target.originAppVersion, initializedVersion) === 0 &&
    compareVersions(target.appVersion, initializedVersion) > 0
  )
}

export async function isUnseededFirstRunDirectory(appRoot: string, dataRoot = appRoot) {
  for (const target of [
    join(appRoot, 'runtime', 'environment', 'venv'),
    join(dataRoot, 'config', 'plugin_registry.yaml'),
  ]) {
    const exists = await lstat(target).then(
      () => true,
      (error: NodeJS.ErrnoException) => {
        if (error.code === 'ENOENT') return false
        throw error
      }
    )
    if (exists) return false
  }
  return true
}

/** 单点状态路由表：按 (kind, stage, status, retry) 决定唯一启动交接出口。 */
function resolveStartupRoute(
  manifest: Record<string, unknown>,
  checkpoint: StartupCheckpoint,
  version: string,
  initializedVersion: string | undefined,
  resumePreflight: boolean
) {
  const target = manifest.target as Record<string, unknown>
  const { kind, stage, status } = manifest
  const sameInitialized = !!initializedVersion && compareVersions(version, initializedVersion) === 0
  const fromInstalled =
    !!initializedVersion &&
    typeof target.originAppVersion === 'string' &&
    compareVersions(initializedVersion, target.originAppVersion) === 0
  const first = kind === 'first_run' && !initializedVersion
  const upgrade = kind === 'full_upgrade' && fromInstalled
  const hot = kind === 'same_sdk_hot_update' && sameInitialized
  const install = first || upgrade
  const repair = describeStartupRepair(manifest, checkpoint.revision)
  const retry = Boolean(resumePreflight && repair?.report.retryable)
  const running = status === 'in_progress'
  const waiting = stage === 'handoff_pending' && status === 'waiting_handoff'
  const to = <T extends string>(action: T) => ({ action, checkpoint })

  if (stage === 'completed') {
    if (sameInitialized && ['ready', 'rolled_back', 'cancelled'].includes(String(status)))
      return to('settle')
    if (status === 'ready' && install && typeof manifest.installationReceiptSha256 === 'string')
      return { ...to('settleReceipt'), receiptSha256: manifest.installationReceiptSha256 }
  }
  if (sameInitialized && isPluginChange(manifest) && stage !== 'completed') {
    const confirmed = Boolean(
      (manifest.userDecisions as { confirmedAt?: string } | undefined)?.confirmedAt
    )
    if (kind === 'existing_install_repair' && stage === 'preparing' && retry && !confirmed)
      return to('checkInstalled')
    if (
      running ||
      waiting ||
      (retry &&
        (canResumeSwap(manifest) ||
          stage === 'rolling_back' ||
          stage === 'backing_up' ||
          (kind === 'existing_install_repair' && stage === 'preparing' && confirmed)))
    )
      return to('plugins')
  }
  if (stage === 'swapping' && (running || (retry && canResumeSwap(manifest)))) {
    if (install) return to('resumeInstall')
    if (hot) return to('resumeHot')
  }
  if ((stage === 'preparing' || stage === 'backing_up') && (running || retry)) {
    if (install) return to('install')
    if (hot && stage === 'backing_up') return to('hot')
  }
  if (waiting) {
    if (upgrade) return to('install')
    if (hot) return to('hot')
  }
  if (
    running &&
    ((stage === 'verifying_boot' && first) ||
      ((stage === 'rolling_back' || stage === 'verifying_boot') && upgrade))
  )
    return to('recoverInstall')
  if (stage === 'rolling_back' || stage === 'verifying_boot') {
    if (hot && (running || (retry && stage === 'rolling_back'))) return to('restoreHot')
  }
  return repair ? ({ action: 'report', report: repair.report, checkpoint } as const) : undefined
}

function isUnappliedFullUpgradeForBaseline(
  manifest: Record<string, unknown>,
  version: string,
  initializedVersion?: string
) {
  if (manifest.kind !== 'full_upgrade') return false
  if (!['preparing', 'draining_and_preparing', 'handoff_pending'].includes(String(manifest.stage)))
    return false
  if (manifest.backup || manifest.preservedPrevious) return false
  const baseline = manifest.baseline as { appVersion?: string } | undefined
  const target = manifest.target as { originAppVersion?: string } | undefined
  const origin =
    typeof baseline?.appVersion === 'string'
      ? baseline.appVersion
      : typeof target?.originAppVersion === 'string'
        ? target.originAppVersion
        : undefined
  if (!origin || compareVersions(origin, version) !== 0) return false
  return !initializedVersion || compareVersions(initializedVersion, version) === 0
}

export async function cancelActiveCheckpoint(
  appRoot: string,
  manifest: Record<string, unknown>,
  checkpoint: StartupCheckpoint,
  handoff: OperationHandoff,
  assertHeld: () => void,
  beforeBoot = true
) {
  const revision = replaceCheckpoint(
    activeManifest(appRoot),
    checkpoint.revision,
    { ...manifest, stage: 'completed', status: 'cancelled' },
    assertHeld
  )
  await archiveCompletedHandoff(
    appRoot,
    { operationId: checkpoint.operationId, revision },
    handoff,
    assertHeld,
    beforeBoot
  )
}

export async function cancelUnappliedFullUpgrade(
  runtime: StartupHandoffRuntime,
  appRoot: string,
  dataRoot: string,
  checkpoint: StartupCheckpoint,
  version: string,
  initializedVersion?: string
) {
  await withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      if (!isUnappliedFullUpgradeForBaseline(manifest, version, initializedVersion))
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '当前交接记录已离开可取消阶段。')
      await handoff.verifyTakeover()
      await cancelActiveCheckpoint(appRoot, manifest, checkpoint, handoff, assertHeld)
    }
  )
}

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
  const checkpoint = { operationId: manifest.operationId, revision }
  if (
    supersedesPendingUpgrade(manifest, version, initializedVersion) &&
    (initializedVersion || (await isUnseededFirstRunDirectory(appRoot)))
  )
    return { action: 'install', checkpoint } as const
  if (isUnappliedFullUpgradeForBaseline(manifest, version, initializedVersion))
    return { action: 'cancelUpgrade', checkpoint } as const
  if (compareVersions(target.appVersion, version) !== 0)
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_TARGET_MISMATCH',
      `启动交接的目标版本为 ${target.appVersion}，当前安装版本为 ${version}。`
    )

  const resolved = resolveStartupRoute(
    manifest,
    checkpoint,
    version,
    initializedVersion,
    resumePreflight
  )
  if (resolved) return resolved

  throw startupHandoffFailure(
    'STARTUP_HANDOFF_UNSETTLED',
    '检测到尚未完成的更新交接，请保留操作记录与候选环境。'
  )
}

export async function withStartupCheckpoint<T>(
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
    const owner = processHandoff?.owner as
      | { pid?: number; startedAt?: string; executable?: string }
      | undefined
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
    if (await isPreviousHandoffOwnerAlive(owner.pid, owner.startedAt, owner.executable))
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

export function assertCheckpoint(file: string, revision: string) {
  if (!lstatSync(file).isFile() || readFileSync(file, 'utf8') !== revision)
    throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '启动交接记录已变化，请重试。')
}

// 只允许在同批数据已还原、业务尚未重启时对旧环境重算。旧候选及锁属于失败的操作。
export function restoredRepairTarget(manifest: Record<string, unknown>) {
  const evidence = manifest.failureEvidence as Record<string, unknown> | undefined
  const backup = manifest.backup as Record<string, unknown> | undefined
  const baseline = manifest.baseline as Record<string, unknown> | undefined
  if (
    manifest.stage !== 'rolling_back' ||
    manifest.status !== 'needs_repair' ||
    (manifest.kind !== 'same_sdk_hot_update' && !isPluginChange(manifest)) ||
    evidence?.recoveryResult !== 'restored_previous' ||
    evidence.rollbackYanksStatus !== 'yanked' ||
    backup?.backupId !== manifest.operationId ||
    !backup?.archiveSha256 ||
    !baseline?.appVersion ||
    !baseline.sdkVersion ||
    !baseline.sourceCommit
  )
    return
  return {
    appVersion: baseline.appVersion,
    sdkVersion: baseline.sdkVersion,
    targetSourceCommit: baseline.sourceCommit,
  }
}

export function isRestoredFullUpgrade(manifest: Record<string, unknown>) {
  const evidence = manifest.failureEvidence as Record<string, unknown> | undefined
  return (
    manifest.kind === 'full_upgrade' &&
    manifest.stage === 'rolling_back' &&
    manifest.status === 'needs_repair' &&
    evidence?.recoveryResult === 'retained_new_sdk_restored_data'
  )
}

export async function confirmStartupRepair(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint,
  uninstalls: readonly string[],
  excludedVersions: Record<string, string[]>
) {
  const { appRoot, dataRoot } = config
  await withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, _operation, assertHeld) => {
      const restored = restoredRepairTarget(manifest)
      if (restored) {
        // 已还原的操作保留证据，新的卸载计划按现役环境重新核验并独立备份。
        preserveCheckpoint(appRoot, checkpoint, assertHeld)
        const evidence = manifest.failureEvidence as Record<string, unknown>
        manifest = {
          schemaVersion: 1,
          handoffProtocol: 1,
          writer: 'electron',
          operationId: createCommandId(),
          kind: 'existing_install_repair',
          stage: 'preparing',
          status: 'needs_repair',
          target: restored,
          baseline: manifest.baseline,
          processHandoff: manifest.processHandoff,
          failureEvidence: {
            code: evidence.code,
            outcome: 'unsolvable',
            failedStage: 'candidate.input',
            recoveryResult: 'restored_previous',
            revokedPackages: evidence.revokedPackages,
          },
        }
      }
      const restoredUpgrade = isRestoredFullUpgrade(manifest)
      if (restoredUpgrade) {
        // 整包升级数据已还原且保留新版 SDK：保留原操作与已还原证据，退回 preparing 为新 SDK 重算。
        manifest = { ...manifest, stage: 'preparing', candidate: null, lock: null }
      }
      if (
        manifest.status !== 'needs_repair' ||
        manifest.stage !== 'preparing' ||
        !['existing_install_repair', 'full_upgrade', 'first_run', 'online_plugin_batch'].includes(
          String(manifest.kind)
        )
      )
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '当前阶段不允许重新应用插件方案。')
      const evidence = manifest.failureEvidence as Record<string, unknown>
      // 重新求解并核验最终候选。临时尝试目录不能直接作为换入来源。
      replaceCheckpoint(
        activeManifest(appRoot),
        checkpoint.revision,
        {
          ...manifest,
          userDecisions: {
            ...(manifest.userDecisions as object),
            confirmedUninstalls: uninstalls,
            confirmedAt: new Date().toISOString(),
          },
          failureEvidence: { ...evidence, retryable: true, excludedVersions },
        },
        assertHeld
      )
    }
  )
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
  if (handoff?.action !== 'report' || handoff.report.operationId !== operationId) return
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
    async (current, operation, assertHeld) => {
      await operation.discardCandidate()
      if (current.kind === 'same_sdk_hot_update') {
        await cancelActiveCheckpoint(appRoot, current, record, operation, assertHeld, false)
      }
    }
  )
}

export function replaceCheckpoint(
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

export function ownedOperationDirectory(appRoot: string, operationId: string) {
  const dir = join(dirname(activeManifest(appRoot)), operationId)
  mkdirSync(dir, { recursive: true })
  return dir
}

export function isPluginChange(manifest: Record<string, unknown>) {
  return manifest.kind === 'online_plugin_batch' || manifest.kind === 'existing_install_repair'
}

export class CheckpointSession {
  constructor(
    private file: string,
    public manifest: Record<string, unknown>,
    public revision: string,
    private assertHeld: () => void
  ) {}
  get operationId() {
    return this.manifest.operationId as string
  }
  get evidence() {
    return (this.manifest.failureEvidence ?? {}) as Record<string, unknown>
  }
  assertCurrent() {
    this.assertHeld()
    assertCheckpoint(this.file, this.revision)
  }
  update(patch: Record<string, unknown>) {
    const next = { ...this.manifest, ...patch }
    this.revision = replaceCheckpoint(this.file, this.revision, next, this.assertHeld)
    this.manifest = next
  }
  async settleAndActivate(
    appRoot: string,
    handoff: OperationHandoff,
    backend: HandoffBackend,
    signal: AbortSignal,
    saveVersion?: () => void
  ) {
    const rollback = this.manifest.stage === 'rolling_back'
    this.update({ stage: 'completed', status: rollback ? 'rolled_back' : 'ready' })
    if (!rollback) saveVersion?.()
    await archiveCompletedHandoff(
      appRoot,
      { operationId: this.manifest.operationId as string, revision: this.revision },
      handoff,
      this.assertHeld
    )
    signal.throwIfAborted()
    await backend.activateAfterHandoff()
  }
  repair(
    error: OperationFailure,
    outcome: NonNullable<PluginConflictReport['startupOutcome']>,
    failureEvidence: Record<string, unknown> = this.evidence,
    recoveryResult: PluginConflictReport['recovery'] = 'repair_required',
    patch?: Record<string, unknown>
  ) {
    return saveRepair(
      this.file,
      this.revision,
      { ...this.manifest, ...patch, failureEvidence },
      this.assertHeld,
      error,
      outcome,
      recoveryResult
    )
  }
}

export function saveRepair(
  file: string,
  revision: string | undefined,
  manifest: Record<string, unknown>,
  assertHeld: () => void,
  error: OperationFailure,
  outcome: PluginConflictReport['startupOutcome'],
  recoveryResult: PluginConflictReport['recovery'] = 'repair_required'
) {
  const evidence = manifest.failureEvidence as
    | { excludedVersions?: Record<string, string[]> }
    | undefined
  const repair = {
    ...manifest,
    status: 'needs_repair',
    failureEvidence: {
      ...evidence,
      code: error.code,
      failedStage: error.failedStage,
      retryable: error.retryable,
      outcome,
      recoveryResult,
      revokedPackages: Object.entries(evidence?.excludedVersions ?? {}).flatMap(
        ([packageName, versions]) => versions.map(version => ({ packageName, version }))
      ),
    },
  }
  const next = replaceCheckpoint(file, revision, repair, assertHeld)
  return describeStartupRepair(repair, next)!.report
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
        return archiveCompletedHandoff(appRoot, completed, handoff, assertHeld, true)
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

export async function archiveCompletedHandoff(
  appRoot: string,
  completed: StartupCheckpoint,
  handoff: OperationHandoff,
  assertHeld: () => void,
  beforeBoot = false
) {
  if (await handoff.settle()) {
    // 已就绪后保留 completed，下一次启动再结算，不中断当前业务。
    if (!beforeBoot) return
    throw new OperationFailure(
      'STARTUP_HANDOFF_CLEANUP_PENDING',
      'settle',
      true,
      '更新交接仍有资料等待清理，请重试。'
    )
  }
  const file = preserveCheckpoint(appRoot, completed, assertHeld)
  unlinkSync(file)
}

/** 先保留原始证据，调用方再按同一 revision 完成替换或归档。 */
export function preserveCheckpoint(
  appRoot: string,
  completed: StartupCheckpoint,
  assertHeld: () => void
) {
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
  return file
}
