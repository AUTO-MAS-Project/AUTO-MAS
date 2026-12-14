import { createHash } from 'node:crypto'
import { join } from 'node:path'
import {
  activeManifest,
  isSkippedHotUpdate,
  OperationFailure,
  OperationHandoff,
} from './operationHandoffService'
import {
  createCommandId,
  type RuntimeClient,
  type RuntimeRunResult,
  type RuntimeSolverInput,
} from './runtime/client'
import { type RuntimeLaunchConfig } from './runtime/launchConfig'
import {
  readStartupInstalledPreset,
  type StartupInstalledPreset,
  type StartupInstallReceipt,
} from './startupInstalledPreset'
import {
  readReleaseMetadata,
  readHotUpdateBaseline,
  readSolverInputPreview,
  resolveSolverPython,
  type ReleaseMetadata,
} from './runtime/solverInputPreview'
import { compareVersions } from './updateVersion'
import type { RuntimeRemediation } from './runtime/protocol'
import {
  candidateConflictReport,
  uninstallConflictReport,
  type PluginConflictReport,
} from './runtime/pluginConflictReport'

import {
  archiveCompletedHandoff,
  preserveCheckpoint,
  supersedesPendingInstall,
  startupHandoffFailure,
  CheckpointSession,
  readStartupManifest,
  withStartupCheckpoint,
  saveRepair,
  type StartupCheckpoint,
  type StartupHandoffRuntime,
  type HandoffBackend,
  replaceCheckpoint,
  ownedOperationDirectory,
  ensureInstallerIdle,
} from './startupCheckpoint'
import {
  writeInstalledPreset,
  pathExists,
  type InstalledStartupRuntime,
  runtimeStartupFailure,
  stageInstalledSource,
  prepareInstalledCandidate,
  verifyStartupCandidate,
  verifyConfirmedCandidate,
  selectedPluginWheels,
  selectedUninstalls,
  reviewPluginChanges,
  confirmStartupChanges,
} from './startupCandidate'
export {
  checkStartupHandoff,
  confirmStartupRepair,
  discardStartupRepairCandidate,
  ensureInstallerIdle,
  readStartupRepair,
  readStartupConflictReport,
  settleStartupHandoff,
} from './startupCheckpoint'

import {
  runStartupStages,
  checkCandidateYanks,
  releaseMetadata,
  releaseEvidence,
  recoverInterruptedChange,
  resumeInterruptedCandidateSwap,
} from './startupTransition'
export {
  recoverInterruptedChange,
  recoverInterruptedInstallation,
  resumeInterruptedCandidateSwap,
} from './startupTransition'

function currentOwner() {
  return {
    pid: process.pid,
    executable: process.execPath,
    startedAt: new Date(Date.now() - process.uptime() * 1000).toISOString(),
  }
}

type BaselineRuntime = Pick<RuntimeClient, 'run' | 'baselineDigest'>

async function workspaceBaseline(runtime: BaselineRuntime, version: string, code: string) {
  const workspace = await runtime.run(['workspace', 'check'])
  if (!workspace.success || workspace.protocolErrors.length) throw runtimeStartupFailure(workspace)
  const environment = await runtime.baselineDigest()
  if (!environment.success || environment.protocolErrors.length)
    throw runtimeStartupFailure(environment)
  const { commit, healthy, version: actual } = workspace.result.details
  const { environmentDigest } = environment.result.details
  if (
    healthy !== true ||
    typeof commit !== 'string' ||
    !/^[a-f0-9]{40}$/.test(commit) ||
    typeof actual !== 'string' ||
    compareVersions(actual, version) !== 0 ||
    typeof environmentDigest !== 'string' ||
    !/^sha256:[a-f0-9]{64}$/.test(environmentDigest)
  )
    throw startupHandoffFailure(code, '无法确认现役源码与环境基线。')
  return { commit, environmentDigest }
}

async function checkConfirmedBaseline(
  runtime: BaselineRuntime,
  source: ReturnType<typeof resolveSolverPython>,
  manifest: Record<string, unknown>,
  signal: AbortSignal
) {
  const hot = manifest.kind === 'same_sdk_hot_update'
  const code = hot ? 'STARTUP_HOTUPDATE_BASELINE_CHANGED' : 'STARTUP_PLUGIN_BASELINE_CHANGED'
  const baseline = manifest.baseline as RuntimeSolverInput['baseline']
  const target = manifest.target as RuntimeSolverInput['target']
  const { commit, environmentDigest } = await workspaceBaseline(runtime, target.appVersion, code)
  const current = await readHotUpdateBaseline(source, signal)
  if (
    !baseline ||
    baseline.sourceCommit !== commit ||
    (!hot && baseline.sourceCommit !== target.targetSourceCommit) ||
    baseline.appVersion !== target.appVersion ||
    target.sdkVersion !== baseline.sdkVersion ||
    environmentDigest !== baseline.environmentDigest ||
    current.sdkVersion !== baseline.sdkVersion ||
    current.installedPluginsDigest !== baseline.installedPluginsDigest
  )
    throw startupHandoffFailure(code, '现役源码或插件基线已变化，请重新预检并确认。')
  return current
}

/** 有发行身份的已有安装只有通过基线和撤包检查才允许复用。 */
export async function checkInstalledEnvironment(
  runtime: StartupHandoffRuntime & Pick<RuntimeClient, 'run' | 'baselineDigest'>,
  config: RuntimeLaunchConfig,
  version: string,
  sdkVersion: string,
  signal: AbortSignal,
  checkpoint?: StartupCheckpoint
) {
  const { appRoot } = config
  return runtime.withOperationLease(async assertHeld => {
    await ensureInstallerIdle(appRoot)
    const pending = await readStartupManifest(appRoot)
    if (checkpoint ? pending?.revision !== checkpoint.revision : pending)
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '另一次启动交接已经开始。')
    const metadata = releaseMetadata(pending?.manifest)
    let baseline: RuntimeSolverInput['baseline'] = { appVersion: version, sdkVersion }
    let failure: { code: string; retryable?: boolean; queryIncomplete?: boolean } | undefined
    let targetCommit: string | undefined
    try {
      const { commit, environmentDigest } = await workspaceBaseline(
        runtime,
        version,
        'STARTUP_INSTALLED_BASELINE_UNCONFIRMED'
      )
      const source = resolveSolverPython(config)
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
        environmentDigest,
      }
      failure = await readReleaseMetadata(source, metadata, { checkYanks: true }, signal)
      if (!failure && metadata.yanksStatus !== 'ok')
        failure =
          metadata.yanksStatus === 'yanked'
            ? { code: 'STARTUP_INSTALLED_YANKED', retryable: true }
            : { code: 'YANK_QUERY_INCOMPLETE', retryable: true, queryIncomplete: true }
    } catch (error) {
      signal.throwIfAborted()
      failure = {
        code:
          error instanceof OperationFailure ? error.code : 'STARTUP_INSTALLED_BASELINE_UNCONFIRMED',
        retryable: error instanceof OperationFailure ? error.retryable : true,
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
      return
    }
    const operationId = checkpoint?.operationId ?? createCommandId()
    ownedOperationDirectory(appRoot, operationId)
    return saveRepair(
      activeManifest(appRoot),
      checkpoint?.revision,
      {
        schemaVersion: 1,
        handoffProtocol: 1,
        writer: 'electron',
        operationId,
        kind: 'existing_install_repair',
        stage: 'preparing',
        target: { appVersion: version, sdkVersion, targetSourceCommit: targetCommit },
        baseline,
        userDecisions: pending?.manifest.userDecisions,
        processHandoff: {
          owner: currentOwner(),
          oldBackend:
            (pending?.manifest.processHandoff as { oldBackend?: unknown } | undefined)
              ?.oldBackend ?? null,
        },
        failureEvidence: releaseEvidence(metadata),
      },
      assertHeld,
      new OperationFailure(
        failure.code,
        'candidate.input',
        failure.retryable === true,
        '现役环境预检失败。'
      ),
      failure.queryIncomplete
        ? 'query_incomplete'
        : metadata.yanksStatus === 'yanked'
          ? 'unsolvable'
          : 'prepare_failed'
    )
  })
}

type ChangeRuntime = InstalledStartupRuntime &
  Pick<RuntimeClient, 'baselineDigest' | 'solveCandidate'>

type Preview = Awaited<ReturnType<typeof readSolverInputPreview>>
type Candidate = Awaited<ReturnType<typeof verifyStartupCandidate>>

function candidateLock(operationId: string, sha256: string) {
  return {
    path: `runtime-state/operations/${operationId}/native.uv.lock`,
    sha256,
    preservedVerbatim: true,
  }
}

function confirmedPlan(confirmedUninstalls: string[]) {
  return { confirmedUninstalls, confirmedAt: new Date().toISOString(), inFlightTaskPolicy: null }
}

/** 两种求解入口共用冲突报告、操作身份和原生锁核验。已确认的方案只重新核对预览。 */
async function solvePlan(
  runtime: ChangeRuntime,
  session: CheckpointSession,
  preview: Preview,
  baseline: RuntimeSolverInput['baseline'],
  metadata: ReleaseMetadata,
  signal: AbortSignal,
  stagedSourceDir?: string,
  reuse?: { candidate: Candidate; lockSha256: string }
) {
  const { operationId } = session
  signal.throwIfAborted()
  const evidence = releaseEvidence(metadata)
  if (preview.status === 'error')
    return {
      report: session.repair(
        new OperationFailure(preview.code, 'candidate.input', !!preview.retryable, preview.message),
        preview.queryIncomplete ? 'query_incomplete' : 'prepare_failed',
        evidence
      ),
    }
  const conflict = (report: PluginConflictReport) => ({
    report: session.repair(
      new OperationFailure(
        report.code ?? 'UNINSTALL_CONFLICT',
        report.stage,
        !!report.retryable,
        report.message
      ),
      report.outcome === 'uninstall_blocked'
        ? 'unsolvable'
        : report.outcome === 'unsolvable' || report.outcome === 'query_incomplete'
          ? report.outcome
          : 'prepare_failed',
      { ...evidence, conflicts: report.conflicts }
    ),
  })
  if (!preview.readyToSolve || preview.uninstallConflicts.length)
    return conflict(
      uninstallConflictReport(operationId, preview.uninstallConflicts, preview.plugins)
    )
  const { plugins, solverInput } = preview
  if (reuse) return { ...reuse, plugins, target: solverInput.target }
  if (stagedSourceDir) {
    const ensured = await runtime.run(['environment', 'ensure'])
    if (!ensured.success || ensured.protocolErrors.length) throw runtimeStartupFailure(ensured)
  }
  const solved = await runtime.solveCandidate({
    operationId,
    solverInput: { ...solverInput, baseline, ...(stagedSourceDir && { stagedSourceDir }) },
    plugins,
  })
  signal.throwIfAborted()
  if (!solved.success || solved.protocolErrors.length) {
    if (solved.conflictReport) return conflict(solved.conflictReport)
    throw runtimeStartupFailure(solved)
  }
  const { lockSha256 } = solved.result.details
  if (
    solved.hello.operationId !== operationId ||
    solved.result.operationId !== operationId ||
    typeof lockSha256 !== 'string' ||
    !/^[a-f0-9]{64}$/.test(lockSha256)
  )
    throw startupHandoffFailure(
      'STARTUP_PRESET_CANDIDATE_INVALID',
      '求解结果缺少对应操作的原生锁。'
    )
  const target = solverInput.target
  const expected = stagedSourceDir
    ? (session.manifest.target as RuntimeSolverInput['target'])
    : target
  const candidate = await verifyStartupCandidate(
    runtime,
    { ...expected, sourceCommit: expected.targetSourceCommit ?? baseline.sourceCommit! },
    operationId,
    lockSha256,
    signal,
    stagedSourceDir
  )
  return { candidate, lockSha256, plugins, target }
}

type Installation = {
  runtime: ChangeRuntime
  config: RuntimeLaunchConfig
  preset: StartupInstalledPreset
  session: CheckpointSession
  handoff: OperationHandoff
  signal: AbortSignal
  metadata: ReleaseMetadata
  directory: string
  assertHeld: () => void
  previous?: Record<string, unknown>
  confirm: typeof confirmStartupChanges
}

async function prepareFirstRun({
  runtime,
  config,
  preset,
  session,
  handoff,
  signal,
  metadata,
  directory,
  assertHeld,
  confirm,
}: Installation) {
  const { appRoot, dataRoot } = config
  if (
    (await pathExists(join(appRoot, 'runtime', 'environment', 'venv'))) ||
    (await pathExists(join(dataRoot, 'config', 'plugin_registry.yaml')))
  )
    throw startupHandoffFailure(
      'STARTUP_FIRST_RUN_BASELINE_PRESENT',
      '检测到已有环境或插件注册表，请先预检已有安装。'
    )
  const { operationId } = session
  const previous = session.manifest.baseline as { sourceCommit?: string } | undefined
  await prepareInstalledCandidate(
    runtime,
    config,
    preset,
    previous?.sourceCommit,
    handoff,
    signal,
    assertHeld
  )
  // 同批重算会替换原生锁和证据，重启时不能再用随包锁覆盖它们。
  let replan = Object.keys(metadata.excludedVersions).length > 0
  writeInstalledPreset(directory, preset, replan ? ['version-plugins.json'] : undefined)
  const baseline = {
    appVersion: preset.appVersion,
    sdkVersion: preset.sdkVersion,
    sourceCommit: preset.sourceCommit,
  }
  for (;;) {
    let lockSha256 = preset.lockSha256
    let candidate: Candidate
    if (replan) {
      session.update({ failureEvidence: releaseEvidence(metadata), candidate: null, lock: null })
      const plan = await solvePlan(
        runtime,
        session,
        {
          status: 'ok',
          readyToSolve: true,
          plugins: [],
          uninstallConflicts: [],
          solverInput: { ...preset.solverInput, excludedVersions: metadata.excludedVersions },
        },
        baseline,
        metadata,
        signal
      )
      if (plan.report) return plan.report
      candidate = plan.candidate
      lockSha256 = plan.lockSha256
    } else {
      candidate = await verifyStartupCandidate(runtime, preset, operationId, lockSha256, signal)
    }
    const requestedInstalls = selectedPluginWheels(candidate.wheels, preset.requestedInstalls)
    const versions = new Map(requestedInstalls.map(item => [item.packageName, item.version]))
    if (versions.size !== requestedInstalls.length)
      throw startupHandoffFailure('STARTUP_PRESET_CANDIDATE_INVALID', '预置插件候选包含重复版本。')
    const changes: string[] = []
    for (const item of preset.requestedInstalls) {
      const version = versions.get(item.packageName)
      if (!version || (!replan && version !== item.version))
        throw startupHandoffFailure('STARTUP_PRESET_CANDIDATE_INVALID', '预置插件与候选不一致。')
      if (version !== item.version) changes.push(`${item.pluginName}  ${item.version} → ${version}`)
    }
    const check = await checkCandidateYanks(
      {
        ...resolveSolverPython(config),
        python: join(
          appRoot,
          candidate.venvDir,
          process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'
        ),
      },
      metadata,
      requestedInstalls,
      signal,
      { appVersion: preset.appVersion, manifest: join(directory, 'version-plugins.json') }
    )
    if (check instanceof OperationFailure)
      return session.repair(check, 'query_incomplete', releaseEvidence(metadata))
    if (check === 'yanked') {
      if (!replan) {
        replan = true
        continue
      }
      return session.repair(
        new OperationFailure(
          'STARTUP_PRESET_YANKED',
          'candidate.verify',
          true,
          '替代版本已撤包，请重新求解。'
        ),
        'prepare_failed',
        releaseEvidence(metadata)
      )
    }
    await ensureInstallerIdle(appRoot)
    session.assertCurrent()
    if (changes.length && !(await confirm(preset.appVersion, changes)))
      return session.repair(
        new OperationFailure(
          'STARTUP_PRESET_CONFIRMATION_REQUIRED',
          'candidate.verify',
          true,
          '预置插件替代方案尚未确认。'
        ),
        'prepare_failed',
        releaseEvidence(metadata)
      )
    signal.throwIfAborted()
    session.update({
      stage: 'backing_up',
      failureEvidence: releaseEvidence(metadata),
      lock: candidateLock(operationId, lockSha256),
      candidate: {
        venvDir: candidate.venvDir,
        candidateDigest: candidate.candidateDigest,
        pluginPackages: requestedInstalls.map(item => item.packageName),
      },
    })
    return
  }
}

async function prepareUpgrade(
  {
    runtime,
    config,
    preset,
    session,
    signal,
    metadata,
    directory,
    previous,
    confirm,
  }: Installation,
  originAppVersion: string
) {
  const { appRoot } = config
  const { operationId } = session
  const repair = (
    error: OperationFailure,
    outcome: NonNullable<PluginConflictReport['startupOutcome']>
  ) => session.repair(error, outcome, releaseEvidence(metadata))
  writeInstalledPreset(directory, preset, ['version-plugins.json'])
  const confirmedUninstalls = selectedUninstalls(previous)
  const { commit, environmentDigest } = await workspaceBaseline(
    runtime,
    originAppVersion,
    'STARTUP_DIRECT_INSTALL_BASELINE_UNCONFIRMED'
  )
  const source = resolveSolverPython(config)
  const confirmed = previous?.baseline as Partial<RuntimeSolverInput['baseline']> | undefined
  let reuse: Awaited<ReturnType<typeof verifyConfirmedCandidate>> | undefined
  if (session.manifest.stage === 'backing_up') {
    if (
      !confirmed?.sourceCommit ||
      !confirmed.environmentDigest ||
      !confirmed.installedPluginsDigest ||
      !confirmed.sdkVersion
    )
      throw startupHandoffFailure('STARTUP_PRESET_CANDIDATE_INVALID', '无法确认原方案的求解基线。')
    reuse = await verifyConfirmedCandidate(runtime, session, preset, signal)
  }
  const stagedSourceDir =
    reuse?.stagedSourceDir ?? (await stageInstalledSource(runtime, preset, operationId))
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
  if (
    (confirmed?.sourceCommit && confirmed.sourceCommit !== baseline.sourceCommit) ||
    (confirmed?.sdkVersion && confirmed.sdkVersion !== baseline.sdkVersion) ||
    (confirmed?.environmentDigest && confirmed.environmentDigest !== baseline.environmentDigest) ||
    (confirmed?.installedPluginsDigest &&
      confirmed.installedPluginsDigest !== baseline.installedPluginsDigest)
  ) {
    // 已确认的锁仅适用于原基线。保留选择，按当前基线重新求解，要求再次确认。
    reuse = undefined
  }
  if (!reuse)
    session.update({ stage: 'preparing', baseline, candidate: { stagedSourceDir }, lock: null })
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
  // 每次预检最多立即重算一次，持续变化的发行源留给用户重试。只有求解器能判定无解。
  for (let retried = false; ; retried = true) {
    const preview = await readSolverInputPreview(
      { ...queries, repoRoot: source.repoRoot, stagedSourceRoot },
      {
        operationKind: 'full_upgrade',
        confirmedUninstalls,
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
        ...preset.solverHost,
        excludedVersions: metadata.excludedVersions,
      },
      signal,
      stagedSourceRoot
    )

    const plan = await solvePlan(
      runtime,
      session,
      preview,
      baseline,
      metadata,
      signal,
      stagedSourceDir,
      reuse
    )
    if (plan.report) return plan.report
    const { candidate, plugins } = plan
    const requestedInstalls = selectedPluginWheels(candidate.wheels, plugins)
    const changes = reviewPluginChanges(plugins, requestedInstalls, confirmedUninstalls)
    const check = await checkCandidateYanks(queries, metadata, requestedInstalls, signal)
    if (check instanceof OperationFailure) return repair(check, 'query_incomplete')
    if (check === 'yanked') {
      // 只在换入前重算。先撤销旧锁的效力，保留原升级区间、用户选择与撤包证据。
      session.update({
        stage: 'preparing',
        baseline,
        candidate: { stagedSourceDir },
        lock: null,
        failureEvidence: releaseEvidence(metadata),
      })
      if (!retried) {
        reuse = undefined
        continue
      }
      return repair(
        new OperationFailure(
          'STARTUP_UPGRADE_YANKED',
          'candidate.verify',
          true,
          '候选版本已撤包，请重新求解。'
        ),
        'prepare_failed'
      )
    }
    await ensureInstallerIdle(appRoot)
    if (!reuse && !(await confirm(preset.appVersion, changes)))
      return repair(
        new OperationFailure(
          'STARTUP_UPGRADE_CONFIRMATION_REQUIRED',
          'candidate.verify',
          true,
          '升级尚未确认。'
        ),
        'prepare_failed'
      )
    signal.throwIfAborted()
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
    session.update({
      stage: 'backing_up',
      userDecisions: reuse ? previous?.userDecisions : confirmedPlan(confirmedUninstalls),
      failureEvidence: releaseEvidence(metadata),
      lock: {
        ...(reuse ? (previous?.lock as object) : {}),
        ...candidateLock(operationId, plan.lockSha256),
      },
      candidate: {
        ...(reuse ? (previous?.candidate as object) : {}),
        venvDir: candidate.venvDir,
        candidateDigest: candidate.candidateDigest,
        pluginPackages: requestedInstalls.map(item => item.packageName),
        stagedSourceDir,
      },
    })
    return
  }
}

/** 首装与覆盖安装只在准备候选时分流，收据验证、持锁和换入共用。 */
export async function applyInstalledStartup(
  runtime: ChangeRuntime,
  config: RuntimeLaunchConfig,
  receipt: StartupInstallReceipt,
  checkpoint: StartupCheckpoint | undefined,
  signal: AbortSignal,
  backend: HandoffBackend,
  saveVersion: () => void,
  confirm = confirmStartupChanges
) {
  const { appRoot, dataRoot } = config
  const { originAppVersion } = receipt
  if (originAppVersion && compareVersions(originAppVersion, receipt.appVersion) >= 0)
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_TARGET_MISMATCH',
      '无法确认覆盖安装的原版本与目标版本。'
    )
  const file = activeManifest(appRoot)
  const apply = async (
    assertHeld: () => void,
    pending?: OperationHandoff,
    previous?: Record<string, unknown>
  ) => {
    signal.throwIfAborted()
    const preset = await readStartupInstalledPreset(appRoot, receipt.appVersion, originAppVersion)
    if (preset?.receiptSha256 !== receipt.receiptSha256)
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '安装收据已变化。')
    let previousSeed: string | undefined
    if (
      previous &&
      pending &&
      checkpoint &&
      supersedesPendingInstall(previous, preset.appVersion, originAppVersion)
    ) {
      if (checkpoint.operationId === preset.operationId)
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '新旧交接的操作编号相同。')
      await pending.verifyTakeover()
      if (!originAppVersion) {
        if (
          (await pathExists(join(appRoot, 'runtime/environment/venv'))) ||
          (await pathExists(join(dataRoot, 'config/plugin_registry.yaml')))
        )
          throw startupHandoffFailure(
            'STARTUP_FIRST_RUN_BASELINE_PRESENT',
            '已有运行环境，不能覆盖首装记录。'
          )
        previousSeed = (previous.target as { targetSourceCommit: string }).targetSourceCommit
      }
      await ensureInstallerIdle(appRoot)
      signal.throwIfAborted()
      preserveCheckpoint(appRoot, checkpoint, assertHeld)
      // 独立安装不继承旧操作的确认、候选、锁和排除集。
      previous = undefined
      pending = undefined
    }
    const operationId = pending && checkpoint ? checkpoint.operationId : preset.operationId
    const handoff = pending ?? new OperationHandoff(runtime, appRoot, dataRoot, operationId)
    if (
      !originAppVersion &&
      pending &&
      (operationId !== preset.operationId ||
        previous?.installationReceiptSha256 !== preset.receiptSha256)
    )
      throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '首装交接与当前安装收据不一致。')
    const oldTarget = previous?.target as
      | {
          appVersion?: string
          targetSourceCommit?: string
          sdkVersion?: string
          originAppVersion?: string
        }
      | undefined
    if (
      originAppVersion &&
      oldTarget &&
      (oldTarget.appVersion !== preset.appVersion ||
        oldTarget.targetSourceCommit !== preset.sourceCommit ||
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

    const metadata = releaseMetadata(previous)
    const reuse =
      originAppVersion &&
      (previous?.stage === 'handoff_pending' ||
        (previous?.stage === 'backing_up' && previous.status === 'in_progress'))
    const processHandoff = previous?.processHandoff as { oldBackend?: unknown } | undefined
    const manifest: Record<string, unknown> = {
      ...previous,
      schemaVersion: 1,
      handoffProtocol: 1,
      writer: 'electron',
      operationId,
      kind: originAppVersion ? 'full_upgrade' : 'first_run',
      stage: reuse ? 'backing_up' : 'preparing',
      status: 'in_progress',
      installationReceiptSha256: preset.receiptSha256,
      processHandoff: {
        ...processHandoff,
        owner: currentOwner(),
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

      ...(previousSeed && { baseline: { sourceCommit: previousSeed } }),
      ...(originAppVersion && { baseline: previous?.baseline ?? { appVersion: originAppVersion } }),
      failureEvidence: releaseEvidence(metadata),
    }
    const session = new CheckpointSession(
      file,
      manifest,
      replaceCheckpoint(file, checkpoint?.revision, manifest, assertHeld),
      assertHeld
    )

    const installation = {
      runtime,
      config,
      preset,
      previous,
      session,
      handoff,
      signal,
      metadata,
      directory,
      assertHeld,
      confirm,
    }
    try {
      await handoff.verifyTakeover()
      const report = originAppVersion
        ? await prepareUpgrade(installation, originAppVersion)
        : await prepareFirstRun(installation)
      if (report) return report
    } catch (error) {
      signal.throwIfAborted()
      return session.repair(
        error instanceof OperationFailure
          ? error
          : startupHandoffFailure('STARTUP_PRESET_FAILED', '安装候选准备失败。'),
        'prepare_failed',
        releaseEvidence(metadata)
      )
    }
    return runStartupStages({ session, handoff, config, signal, backend, saveVersion })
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
    return apply(assertHeld)
  })
}

/** 复用在线批次与已有安装修复的环境换入、验证和回退。 */
export async function resumePluginChange(
  runtime: ChangeRuntime,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend,
  confirm = confirmStartupChanges
) {
  const { appRoot, dataRoot } = config
  const { operationId } = checkpoint
  const file = activeManifest(appRoot)
  const record = JSON.parse(checkpoint.revision)
  if (record.stage === 'swapping')
    return resumeInterruptedCandidateSwap(runtime, config, undefined, checkpoint, signal, backend)
  if (record.stage === 'verifying_boot' || record.stage === 'rolling_back')
    return recoverInterruptedChange(runtime, config, checkpoint, signal, backend)
  return withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      const session = new CheckpointSession(file, manifest, checkpoint.revision, assertHeld)
      const baseline = session.manifest.baseline as RuntimeSolverInput['baseline']
      const target = session.manifest.target as RuntimeSolverInput['target']

      const metadata = releaseMetadata(manifest)
      const source = resolveSolverPython(config)
      await handoff.verifyTakeover()
      signal.throwIfAborted()
      if (
        session.manifest.kind === 'online_plugin_batch' &&
        !session.manifest.candidate &&
        !manifest.replanPackages &&
        (session.manifest.stage === 'preparing' ||
          session.manifest.stage === 'draining_and_preparing')
      ) {
        // 未生成候选的在线计划不能替用户再次确认，保持原环境，重新走启动检查。
        session.update({ stage: 'completed', status: 'cancelled' })
        await archiveCompletedHandoff(
          appRoot,
          { operationId, revision: session.revision },
          handoff,
          assertHeld,
          true
        )

        return 'cancelled' as const
      }
      const checkBaseline = () => checkConfirmedBaseline(runtime, source, manifest, signal)
      try {
        const installed = await checkBaseline()
        if (manifest.kind === 'online_plugin_batch' && Array.isArray(manifest.replanPackages)) {
          // 已装项由注册表提供，不能同时作为新增请求阻止用户选择卸载。
          session.update({
            replanPackages: manifest.replanPackages.filter(
              item => !installed.packages.has(item.packageName)
            ),
          })
        }
        if (
          (session.manifest.kind === 'existing_install_repair' ||
            Array.isArray(manifest.replanPackages)) &&
          session.manifest.stage === 'preparing'
        ) {
          const confirmedUninstalls = selectedUninstalls(session.manifest)
          const preview = await readSolverInputPreview(
            source,
            {
              operationKind: session.manifest.kind,
              operationId,
              requestedInstalls:
                manifest.kind === 'online_plugin_batch'
                  ? session.manifest.replanPackages
                  : undefined,
              target,
              confirmedUninstalls,
              excludedVersions: metadata.excludedVersions,
            },
            signal
          )

          const plan = await solvePlan(runtime, session, preview, baseline, metadata, signal)
          if (plan.report) return plan.report
          const { candidate, plugins } = plan
          const selected = selectedPluginWheels(candidate.wheels, plugins)
          const changes = reviewPluginChanges(plugins, selected, confirmedUninstalls)
          if (!(await confirm(target.appVersion, changes)))
            throw new OperationFailure(
              'STARTUP_REPAIR_CONFIRMATION_REQUIRED',
              'candidate.verify',
              true,
              '修复尚未确认。'
            )
          signal.throwIfAborted()
          session.update({
            target: plan.target,
            userDecisions: confirmedPlan(confirmedUninstalls),
            lock: candidateLock(operationId, plan.lockSha256),
            candidate: {
              candidateDigest: candidate.candidateDigest,
              venvDir: candidate.venvDir,
              pluginPackages: selected.map(item => item.packageName),
            },
          })
        }
        const decisions = session.manifest.userDecisions as { confirmedAt?: string }
        if (
          !Number.isFinite(Date.parse(decisions?.confirmedAt ?? '')) ||
          !session.manifest.candidate ||
          !session.manifest.lock
        )
          throw startupHandoffFailure('STARTUP_HANDOFF_RECORD_INVALID', '缺少已确认的插件方案。')
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        session.update({ stage: 'backing_up', status: 'in_progress' })
      } catch (error) {
        signal.throwIfAborted()
        const failure =
          error instanceof OperationFailure
            ? error
            : new OperationFailure(
                'STARTUP_PLUGIN_PREPARE_FAILED',
                'candidate.prepare',
                true,
                '插件准备失败。'
              )

        return session.repair(failure, 'prepare_failed')
      }
      return runStartupStages({ session, handoff, config, signal, backend }, async () => {
        await checkBaseline()
      })
    }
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
  const file = activeManifest(appRoot)

  return withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      const session = new CheckpointSession(file, manifest, checkpoint.revision, assertHeld)
      const metadata = releaseMetadata(manifest)
      const target = manifest.target as Record<string, unknown>
      const baseline = manifest.baseline as Record<string, unknown> | undefined
      const candidate = manifest.candidate as Record<string, unknown> | undefined

      let current: Awaited<ReturnType<typeof readHotUpdateBaseline>>
      try {
        if (
          manifest.kind !== 'same_sdk_hot_update' ||
          !(
            (manifest.stage === 'handoff_pending' && manifest.status === 'waiting_handoff') ||
            (manifest.stage === 'backing_up' &&
              (manifest.status === 'in_progress' || manifest.status === 'needs_repair'))
          ) ||
          typeof target?.sdkVersion !== 'string' ||
          typeof target.targetSourceCommit !== 'string' ||
          typeof target.platform !== 'string' ||
          typeof target.pythonVersion !== 'string' ||
          baseline?.appVersion !== target.appVersion ||
          baseline?.sdkVersion !== target.sdkVersion ||
          typeof baseline?.sourceCommit !== 'string' ||
          baseline.sourceCommit === target.targetSourceCommit
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_CANDIDATE_INVALID',
            '热更候选或确认记录不完整，请重新预检。'
          )
        if (isSkippedHotUpdate(appRoot, target.targetSourceCommit))
          throw startupHandoffFailure('STARTUP_HOTUPDATE_SKIPPED', '本提交已回退，请重新检查更新。')

        await handoff.verifyTakeover()
        signal.throwIfAborted()
        const source = resolveSolverPython(config)
        current = await checkConfirmedBaseline(runtime, source, manifest, signal)
        const { candidate: verified } = await verifyConfirmedCandidate(
          runtime,
          session,
          {
            sourceCommit: target.targetSourceCommit,
            sdkVersion: target.sdkVersion,
            platform: target.platform,
            pythonVersion: target.pythonVersion,
          },
          signal
        )
        const requestedInstalls = selectedPluginWheels(
          verified.wheels,
          Array.from(current.packages, ([packageName, pluginName]) => ({ packageName, pluginName }))
        )
        const failure = await readReleaseMetadata(
          source,
          metadata,
          { checkYanks: true, requestedInstalls },
          signal
        )
        signal.throwIfAborted()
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
          throw new OperationFailure(
            failure?.code ?? 'STARTUP_HOTUPDATE_YANKS_CHANGED',
            'startup.handoff',
            failure?.retryable ?? false,
            failure?.message ?? '撤包状态已变化，请重新预检并确认。'
          )
        }
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()

        session.update({
          stage: 'backing_up',
          status: 'in_progress',
          failureEvidence: { ...session.evidence, ...releaseEvidence(metadata) },
          candidate: {
            ...candidate,
            pluginPackages: requestedInstalls.map(item => item.packageName),
          },
        })
      } catch (error) {
        signal.throwIfAborted()
        await ensureInstallerIdle(appRoot)
        const failure =
          error instanceof OperationFailure
            ? error
            : new OperationFailure(
                'STARTUP_HOTUPDATE_FAILED',
                'candidate.verify',
                true,
                '热更预检失败，请重试。'
              )
        if (session.manifest.stage === 'handoff_pending')
          session.update({ stage: 'backing_up', status: 'in_progress' })
        return session.repair(
          failure,
          failure.code === 'YANK_QUERY_INCOMPLETE' ? 'query_incomplete' : 'prepare_failed',
          { ...session.evidence, ...releaseEvidence(metadata) }
        )
      }
      return runStartupStages({ session, handoff, config, signal, backend }, async () => {
        const rechecked = await readHotUpdateBaseline(resolveSolverPython(config), signal)
        if (
          rechecked.sdkVersion !== current.sdkVersion ||
          rechecked.installedPluginsDigest !== current.installedPluginsDigest
        )
          throw startupHandoffFailure(
            'STARTUP_HOTUPDATE_BASELINE_CHANGED',
            '无法确认备份后的插件基线仍可回退。'
          )
      })
    }
  )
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
