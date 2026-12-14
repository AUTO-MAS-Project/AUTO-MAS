import { createHash } from 'node:crypto'
import { join } from 'node:path'
import {
  activeManifest,
  isSkippedHotUpdate,
  OperationFailure,
  OperationHandoff,
  recordSkippedCommit,
  restoreStartupData,
} from './operationHandoffService'
import {
  createCommandId,
  type RuntimeClient,
  type RuntimeRunResult,
  type RuntimeSolverInput,
} from './runtime/client'
import { type RuntimeLaunchConfig } from './runtime/launchConfig'
import { readStartupInstalledPreset, type StartupInstalledPreset } from './startupInstalledPreset'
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
  canonicalPackage,
  candidateConflictReport,
  uninstallConflictReport,
  type PluginConflictReport,
  type PluginConflictRow,
} from './runtime/pluginConflictReport'

import {
  archiveCompletedHandoff,
  startupHandoffFailure,
  assertCheckpoint,
  CheckpointSession,
  readStartupManifest,
  withStartupCheckpoint,
  describeStartupRepair,
  type StartupCheckpoint,
  type StartupHandoffRuntime,
  type HandoffBackend,
  saveRepair,
  isPluginChange,
  canResumeSwap,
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
  selectedPluginWheels,
  selectedUninstalls,
  reviewPluginChanges,
  confirmStartupChanges,
  handoffQuerySource,
  boundPluginReleases,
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
      if (!checked.success || checked.protocolErrors.length) throw runtimeStartupFailure(checked)
      const environment = await runtime.baselineDigest()
      if (!environment.success || environment.protocolErrors.length)
        throw runtimeStartupFailure(environment)
      const source = resolveSolverPython(config)
      const { healthy, version: sourceVersion, commit } = checked.result.details
      if (
        healthy !== true ||
        typeof commit !== 'string' ||
        !/^[0-9a-f]{40}$/.test(commit) ||
        typeof sourceVersion !== 'string' ||
        compareVersions(sourceVersion, version) !== 0 ||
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
      userDecisions: pending?.manifest.userDecisions,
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
    const manifest: Record<string, unknown> = {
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
    const session = new CheckpointSession(
      file,
      manifest,
      replaceCheckpoint(file, checkpoint?.revision, manifest, assertHeld),
      assertHeld
    )
    let started = false
    let failurePhase: NonNullable<PluginConflictReport['startupOutcome']> = 'prepare_failed'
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
      const candidate = {
        venvDir,
        candidateDigest,
        pluginPackages: preset.requestedInstalls.map(item => item.packageName),
      }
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
      session.update({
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
      session.update({ stage: 'swapping', backup })
      await handoff.swap()
      failurePhase = 'startup_failed'
      session.update({ stage: 'verifying_boot' })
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
      await session.settleAndActivate(appRoot, handoff, backend, signal, saveVersion)
    } catch (error) {
      if (started) {
        const stopped = await backend.stopBackend()
        if (!stopped.success)
          throw startupHandoffFailure(
            'STARTUP_PRESET_BACKEND_UNSETTLED',
            stopped.error ?? '无法确认首装后端已退出。'
          )
      }
      if (session.manifest.stage === 'completed' || signal.aborted) throw error
      const failure =
        error instanceof OperationFailure
          ? error
          : startupHandoffFailure('STARTUP_PRESET_FAILED', '首次启动预检或接管未完成。')
      return session.repair(failure, failurePhase, evidence())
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
  saveVersion: () => void,
  confirm = confirmStartupChanges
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
    let reuse =
      previous?.stage === 'handoff_pending' ||
      (previous?.stage === 'backing_up' && previous.status === 'in_progress')
    const confirmedUninstalls = selectedUninstalls(previous)
    const processHandoff = previous?.processHandoff as { oldBackend?: unknown } | undefined
    const manifest: Record<string, unknown> = {
      ...previous,
      schemaVersion: 1,
      handoffProtocol: 1,
      writer: 'electron',
      operationId,
      kind: 'full_upgrade',
      stage: reuse ? 'backing_up' : 'preparing',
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
    const session = new CheckpointSession(
      file,
      manifest,
      replaceCheckpoint(file, checkpoint?.revision, manifest, assertHeld),
      assertHeld
    )
    const repair = (
      error: OperationFailure,
      outcome: NonNullable<PluginConflictReport['startupOutcome']>,
      conflicts: PluginConflictRow[] = [],
      recoveryResult: PluginConflictReport['recovery'] = 'repair_required'
    ) => session.repair(error, outcome, { ...evidence(), conflicts }, recoveryResult)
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
      let reused: Awaited<ReturnType<typeof verifyStartupCandidate>> | undefined
      let lockSha256: string
      let stagedSourceDir: string
      if (reuse) {
        const saved = previous?.candidate as
          | { stagedSourceDir?: string; venvDir?: string; candidateDigest?: string }
          | undefined
        const lock = previous?.lock as
          | { path?: string; sha256?: string; preservedVerbatim?: boolean }
          | undefined
        const decisions = previous?.userDecisions as { confirmedAt?: string } | undefined
        const baseline = previous?.baseline as RuntimeSolverInput['baseline'] | undefined
        if (
          !saved?.candidateDigest ||
          saved.stagedSourceDir !== `runtime/candidates/${operationId}/repo` ||
          saved.venvDir !== `runtime/candidates/${operationId}/venv` ||
          !lock?.sha256 ||
          !/^[a-f0-9]{64}$/.test(lock.sha256) ||
          lock.path !== `runtime-state/operations/${operationId}/native.uv.lock` ||
          lock.preservedVerbatim !== true ||
          !baseline?.sourceCommit ||
          !baseline.environmentDigest ||
          !baseline.installedPluginsDigest ||
          !baseline.sdkVersion ||
          !Number.isFinite(Date.parse(decisions?.confirmedAt ?? ''))
        )
          throw startupHandoffFailure(
            'STARTUP_PRESET_CANDIDATE_INVALID',
            '升级确认、候选或原生锁不完整。'
          )
        stagedSourceDir = saved.stagedSourceDir
        lockSha256 = lock.sha256
        reused = await verifyStartupCandidate(
          runtime,
          preset,
          operationId,
          lockSha256,
          signal,
          stagedSourceDir,
          saved.candidateDigest
        )
      } else {
        stagedSourceDir = await stageInstalledSource(runtime, preset, operationId)
      }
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
      ) {
        // 已确认的锁仅适用于原基线。保留选择，按当前基线重新求解，要求再次确认。
        reuse = false
        reused = undefined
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
      let candidate = reused
      if (!candidate) {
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
        const solvedLock = solved.result.details.lockSha256
        if (
          solved.hello.operationId !== operationId ||
          solved.result.operationId !== operationId ||
          typeof solvedLock !== 'string' ||
          !/^[0-9a-f]{64}$/.test(solvedLock)
        )
          throw startupHandoffFailure(
            'STARTUP_PRESET_CANDIDATE_INVALID',
            '求解结果缺少对应操作的原生锁。'
          )
        lockSha256 = solvedLock
        candidate = await verifyStartupCandidate(
          runtime,
          preset,
          operationId,
          lockSha256,
          signal,
          stagedSourceDir
        )
      }
      const requestedInstalls = selectedPluginWheels(candidate.wheels, preview.plugins)
      const changes = reviewPluginChanges(preview.plugins, requestedInstalls, confirmedUninstalls)
      metadata.yanksChecked = false
      const fresh = await readReleaseMetadata(
        queries,
        metadata,
        {
          checkYanks: true,
          candidateOnly: true,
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
        userDecisions: reuse
          ? previous?.userDecisions
          : {
              confirmedAt: new Date().toISOString(),
              confirmedUninstalls,
              inFlightTaskPolicy: null,
            },
        failureEvidence: evidence(),
        lock: {
          ...(reuse ? (previous?.lock as object) : {}),
          path: `runtime-state/operations/${operationId}/native.uv.lock`,
          sha256: lockSha256!,
          preservedVerbatim: true,
        },
        candidate: {
          ...(reuse ? (previous?.candidate as object) : {}),
          venvDir: candidate.venvDir,
          candidateDigest: candidate.candidateDigest,
          pluginPackages: requestedInstalls.map(item => item.packageName),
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
      session.update({ stage: 'swapping', backup })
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
      session.update({ stage: 'verifying_boot', preservedPrevious: retained })
      signal.throwIfAborted()
      attemptedStart = true
      const started = await startHandoffBackend(backend, operationId, session.manifest)
      signal.throwIfAborted()
      if (!started.success)
        throw startupHandoffFailure(
          started.code ?? 'STARTUP_UPGRADE_BACKEND_FAILED',
          started.error ?? '升级后的后端未就绪。'
        )
      await session.settleAndActivate(appRoot, handoff, backend, signal, saveVersion)
    } catch (error) {
      if (attemptedStart) {
        const stopped = await backend.stopBackend()
        if (!stopped.success)
          throw startupHandoffFailure(
            'STARTUP_UPGRADE_BACKEND_UNSETTLED',
            stopped.error ?? '无法确认新后端已退出。'
          )
      }
      if (session.manifest.stage === 'completed' || signal.aborted) throw error
      const failure =
        error instanceof OperationFailure
          ? error
          : startupHandoffFailure('STARTUP_UPGRADE_FAILED', '整包升级接管失败。')
      if (attemptedStart && session.manifest.stage === 'verifying_boot') {
        session.update({ stage: 'rolling_back' })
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

async function recoverPluginChange(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend
) {
  const { appRoot, dataRoot } = config
  const { operationId } = checkpoint
  const file = activeManifest(appRoot)
  return withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      await handoff.verifyTakeover()
      const rolling = { ...manifest, stage: 'rolling_back', status: 'in_progress' }
      let revision = replaceCheckpoint(file, checkpoint.revision, rolling, assertHeld)
      let started = false
      try {
        signal.throwIfAborted()
        const recovered = await handoff.recover()
        if (
          recovered.recoveryResult !== 'restored_previous' ||
          typeof recovered.restoreManifest !== 'string'
        )
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_RECOVERY_UNCONFIRMED',
            '未确认插件环境回退。'
          )
        const source = resolveSolverPython(config)
        await ensureInstallerIdle(appRoot)
        assertHeld()
        assertCheckpoint(file, revision)
        await restoreStartupData(source, appRoot, operationId)
        const prior = manifest.failureEvidence as { excludedVersions?: Record<string, string[]> }
        const metadata: ReleaseMetadata = {
          excludedVersions: Object.assign(Object.create(null), prior?.excludedVersions),
        }
        const failure = await readReleaseMetadata(source, metadata, { checkYanks: true }, signal)
        signal.throwIfAborted()
        if (failure || metadata.yanksStatus !== 'ok') {
          return saveRepair(
            file,
            revision,
            {
              ...rolling,
              failureEvidence: { ...prior, excludedVersions: metadata.excludedVersions },
            },
            assertHeld,
            new OperationFailure(
              failure?.code ?? 'STARTUP_ROLLBACK_YANKED',
              'rolling_back',
              true,
              '回退版本未通过撤包检查。'
            ),
            failure ? 'query_incomplete' : 'unsolvable'
          )
        }
        await ensureInstallerIdle(appRoot)
        started = true
        const result = await startHandoffBackend(
          backend,
          operationId,
          rolling,
          recovered.restoreManifest
        )
        signal.throwIfAborted()
        if (!result.success)
          throw new OperationFailure(
            result.code ?? 'STARTUP_PLUGIN_RESTART_FAILED',
            'rolling_back',
            true,
            result.error ?? '原环境启动失败。'
          )
        revision = replaceCheckpoint(
          file,
          revision,
          { ...rolling, stage: 'completed', status: 'rolled_back' },
          assertHeld
        )
        await archiveCompletedHandoff(appRoot, { operationId, revision }, handoff, assertHeld)
        await backend.activateAfterHandoff()
      } catch (error) {
        if (started && !(await backend.stopBackend()).success) throw error
        if (signal.aborted) throw error
        if (started && (await readStartupManifest(appRoot))?.manifest.stage !== 'rolling_back')
          throw error
        return saveRepair(
          file,
          revision,
          rolling,
          assertHeld,
          error instanceof OperationFailure
            ? error
            : new OperationFailure(
                'STARTUP_PLUGIN_RECOVERY_FAILED',
                'rolling_back',
                true,
                '无法恢复原环境。'
              ),
          'startup_failed'
        )
      }
    }
  )
}

type ChangeRuntime = InstalledStartupRuntime &
  Pick<RuntimeClient, 'baselineDigest' | 'solveCandidate'>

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
    return recoverPluginChange(runtime, config, checkpoint, signal, backend)
  const next = await withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      const session = new CheckpointSession(file, manifest, checkpoint.revision, assertHeld)
      const baseline = session.manifest.baseline as RuntimeSolverInput['baseline']
      const target = session.manifest.target as RuntimeSolverInput['target']
      const prior = session.manifest.failureEvidence as {
        excludedVersions?: Record<string, string[]>
      }
      const source = resolveSolverPython(config)
      await handoff.verifyTakeover()
      signal.throwIfAborted()
      if (
        session.manifest.kind === 'online_plugin_batch' &&
        !session.manifest.candidate &&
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
        return { cancelled: true } as const
      }
      try {
        const checkBaseline = async () => {
          const workspace = await runtime.run(['workspace', 'check'])
          const digest = await runtime.baselineDigest()
          const plugins = await readHotUpdateBaseline(source, signal)
          if (
            !workspace.success ||
            workspace.protocolErrors.length ||
            !digest.success ||
            digest.protocolErrors.length ||
            workspace.result.details.healthy !== true ||
            !baseline?.sourceCommit ||
            workspace.result.details.commit !== baseline.sourceCommit ||
            baseline.sourceCommit !== target.targetSourceCommit ||
            baseline.appVersion !== target.appVersion ||
            !baseline.environmentDigest ||
            digest.result.details.environmentDigest !== baseline.environmentDigest ||
            plugins.installedPluginsDigest !== baseline.installedPluginsDigest ||
            plugins.sdkVersion !== baseline.sdkVersion ||
            target.sdkVersion !== baseline.sdkVersion
          )
            throw startupHandoffFailure(
              'STARTUP_PLUGIN_BASELINE_CHANGED',
              '现役环境与已确认的插件基线不一致。'
            )
        }
        await checkBaseline()
        if (
          session.manifest.kind === 'existing_install_repair' &&
          session.manifest.stage === 'preparing'
        ) {
          const confirmedUninstalls = selectedUninstalls(session.manifest)
          const preview = await readSolverInputPreview(
            source,
            {
              operationKind: session.manifest.kind,
              operationId,
              target,
              confirmedUninstalls,
              excludedVersions: prior.excludedVersions,
            },
            signal
          )
          if (preview.status === 'error')
            return {
              report: saveRepair(
                file,
                session.revision,
                session.manifest,
                assertHeld,
                new OperationFailure(
                  preview.code,
                  'candidate.input',
                  !!preview.retryable,
                  preview.message
                ),
                preview.queryIncomplete ? 'query_incomplete' : 'prepare_failed'
              ),
            }
          const solved =
            preview.readyToSolve && !preview.uninstallConflicts.length
              ? await runtime.solveCandidate({
                  operationId,
                  solverInput: { ...preview.solverInput, baseline },
                  plugins: preview.plugins,
                })
              : undefined
          if (!solved?.success || solved.protocolErrors.length) {
            const report = solved
              ? solved.conflictReport
              : uninstallConflictReport(operationId, preview.uninstallConflicts, preview.plugins)
            if (!report && solved) throw runtimeStartupFailure(solved)
            return {
              report: saveRepair(
                file,
                session.revision,
                { ...manifest, failureEvidence: { ...prior, conflicts: report?.conflicts } },
                assertHeld,
                new OperationFailure(
                  report?.code ?? 'STARTUP_NO_REPLACEMENT',
                  'candidate.solve',
                  !!report?.retryable,
                  report?.message ?? '找不到可用的替代版本。'
                ),
                report?.outcome === 'query_incomplete' ? 'query_incomplete' : 'unsolvable'
              ),
            }
          }
          const { lockSha256 } = solved.result.details
          if (
            typeof lockSha256 !== 'string' ||
            !/^[a-f0-9]{64}$/.test(lockSha256) ||
            solved.result.operationId !== operationId ||
            solved.hello.operationId !== operationId
          )
            throw startupHandoffFailure('STARTUP_PRESET_CANDIDATE_INVALID', '无法核对插件候选锁。')
          const actual = preview.solverInput.target
          const candidate = await verifyStartupCandidate(
            runtime,
            { ...actual, sourceCommit: baseline.sourceCommit! },
            operationId,
            lockSha256,
            signal
          )
          const selected = selectedPluginWheels(candidate.wheels, preview.plugins)
          const changes = reviewPluginChanges(preview.plugins, selected, confirmedUninstalls)
          if (!(await confirm(target.appVersion, changes)))
            throw new OperationFailure(
              'STARTUP_REPAIR_CONFIRMATION_REQUIRED',
              'candidate.verify',
              true,
              '修复尚未确认。'
            )
          signal.throwIfAborted()
          session.update({
            target: actual,
            userDecisions: {
              confirmedUninstalls,
              confirmedAt: new Date().toISOString(),
              inFlightTaskPolicy: null,
            },
            candidate: {
              candidateDigest: candidate.candidateDigest,
              venvDir: candidate.venvDir,
              pluginPackages: selected.map(item => item.packageName),
            },
            lock: {
              path: `runtime-state/operations/${operationId}/native.uv.lock`,
              sha256: lockSha256,
              preservedVerbatim: true,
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
        const backup = await handoff.quiescentBackup(String(session.manifest.kind))
        if (backup.restoreRequiredBeforeConfigLoad !== true)
          throw startupHandoffFailure('STARTUP_PLUGIN_BACKUP_INVALID', '缺少可恢复的同批备份。')
        await checkBaseline()
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        session.update({ stage: 'swapping', backup })
        return { checkpoint: { operationId, revision: session.revision } }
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
        return {
          report: saveRepair(
            file,
            session.revision,
            session.manifest,
            assertHeld,
            failure,
            'prepare_failed'
          ),
        }
      }
    }
  )
  if ('cancelled' in next) return 'cancelled' as const
  if (next.report) return next.report
  return resumeInterruptedCandidateSwap(
    runtime,
    config,
    undefined,
    next.checkpoint!,
    signal,
    backend
  )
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
      const pluginChange = isPluginChange(manifest)
      if (preset) {
        const installed = await readStartupInstalledPreset(
          appRoot,
          preset.appVersion,
          preset.originAppVersion
        )
        if (installed?.receiptSha256 !== preset.receiptSha256)
          throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '安装收据已变化。')
      }
      const previous = manifest.failureEvidence as {
        excludedVersions?: Record<string, string[]>
      }
      if (
        manifest.stage !== 'swapping' ||
        (manifest.status !== 'in_progress' && !canResumeSwap(manifest)) ||
        (pluginChange
          ? target.appVersion !== baseline?.appVersion ||
            target.sdkVersion !== baseline?.sdkVersion ||
            !baseline?.sourceCommit ||
            target.targetSourceCommit !== baseline.sourceCommit
          : hot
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

      const session = new CheckpointSession(file, manifest, checkpoint.revision, assertHeld)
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
        outcome: NonNullable<PluginConflictReport['startupOutcome']>,
        recoveryResult: PluginConflictReport['recovery'] = 'repair_required'
      ) => ({ report: session.repair(error, outcome, evidence(), recoveryResult) })
      const rollBack = () => {
        session.update({
          stage: 'rolling_back',
          status: 'in_progress',
          failureEvidence: evidence(),
        })
        return { rollback: { operationId, revision: session.revision }, pluginChange }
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
        const candidate = session.manifest.candidate as { candidateDigest?: string } | undefined
        const lock = session.manifest.lock as { sha256?: string } | undefined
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
        // 来源是换入前绑定的插件集。部分换入时活动注册表可能已不对应候选。
        const requestedInstalls = boundPluginReleases(
          appRoot,
          session.manifest,
          receipt.releases,
          preset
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
        if (
          metadata.yanksStatus === 'yanked' ||
          requestedInstalls.some(item =>
            metadata.excludedVersions[item.packageName]?.includes(item.version)
          )
        ) {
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
        session.update({ status: 'in_progress', failureEvidence: evidence() })
        const activated = verified.nextStage === 'verifying_boot' ? verified : await handoff.swap()
        const retained = activated.preservedPrevious as
          | { venvDir?: string; sourceDir?: string }
          | undefined
        if (
          !first &&
          (retained?.venvDir !== `runtime/previous/${operationId}/venv` ||
            (!pluginChange && retained.sourceDir !== `runtime/previous/${operationId}/repo`))
        )
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_SWAP_UNCONFIRMED',
            'Runtime 未确认保留本次换入前的环境和源码。'
          )
        session.update({ stage: 'verifying_boot', preservedPrevious: activated.preservedPrevious })
      } catch (error) {
        signal.throwIfAborted()
        await ensureInstallerIdle(appRoot)
        if (
          hot &&
          !(
            error instanceof OperationFailure &&
            error.retryable &&
            error.code === 'DIRECTORY_OCCUPIED'
          )
        )
          return rollBack()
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
          : await startHandoffBackend(backend, operationId, session.manifest)
        signal.throwIfAborted()
        if (!started.success)
          throw startupHandoffFailure(
            started.code ?? 'STARTUP_HANDOFF_RESUMED_BOOT_FAILED',
            started.error ?? '候选环境未能完成业务启动。'
          )
      } catch (error) {
        const stopped = await backend.stopBackend()
        if (!stopped.success || signal.aborted) throw error
        if (hot || pluginChange) return rollBack()
        let recoveryResult: PluginConflictReport['recovery'] = 'repair_required'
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
        await session.settleAndActivate(appRoot, handoff, backend, signal, saveVersion)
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
    return result.pluginChange
      ? recoverPluginChange(runtime, config, result.rollback, signal, backend)
      : recoverInterruptedHotUpdate(runtime, config, result.rollback, signal, backend)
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
  manifest: Record<string, unknown>,
  restoreManifest?: string
) {
  const process = manifest.processHandoff as
    | { oldBackend?: { timedResumeFrom?: string } }
    | undefined
  const timedResumeFrom = Date.parse(process?.oldBackend?.timedResumeFrom ?? '')
  return backend.startForHandoff(
    {
      AUTO_MAS_OPERATION_ID: operationId,
      ...(restoreManifest ? { AUTO_MAS_RESTORE_MANIFEST: restoreManifest } : {}),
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
        let revision = checkpoint.revision
        let pending = manifest
        try {
          const decisions = manifest.userDecisions as { confirmedAt?: string } | undefined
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
            throw startupHandoffFailure(
              'STARTUP_HOTUPDATE_SKIPPED',
              '本提交已回退，请重新检查更新。'
            )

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
            'sha256:' +
            createHash('sha256').update(JSON.stringify(exclusions), 'utf8').digest('hex')
          if (
            failure ||
            metadata.yanksStatus !== 'ok' ||
            revokedDigest !== baseline.revocationSnapshotDigest
          ) {
            pending = { ...manifest, failureEvidence: evidence }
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
          revision = replaceCheckpoint(file, checkpoint.revision, backingUp, assertHeld)
          pending = backingUp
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
          const swapping = {
            ...backingUp,
            stage: 'swapping',
            backup,
            candidate: {
              ...candidate,
              pluginPackages: requestedInstalls.map(item => item.packageName),
            },
          }
          revision = replaceCheckpoint(file, revision, swapping, assertHeld)
          pending = swapping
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
          pending = verifying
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
            return { rollback: { operationId, revision } }
          }
          const completed = { ...verifying, stage: 'completed', status: 'ready' }
          revision = replaceCheckpoint(file, revision, completed, assertHeld)
          await archiveCompletedHandoff(appRoot, { operationId, revision }, handoff, assertHeld)
          signal.throwIfAborted()
          await backend.activateAfterHandoff()
        } catch (error) {
          if (signal.aborted || pending.stage === 'swapping' || pending.stage === 'verifying_boot')
            throw error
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
          const outcome =
            failure.code === 'YANK_QUERY_INCOMPLETE' ? 'query_incomplete' : 'prepare_failed'
          return {
            report: saveRepair(
              file,
              revision,
              { ...pending, stage: 'backing_up' },
              assertHeld,
              failure,
              outcome
            ),
          }
        }
      }
    )
    if (rollback?.rollback)
      return await recoverInterruptedHotUpdate(runtime, config, rollback.rollback, signal, backend)
    return rollback?.report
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

/** 先还原同批数据，只有恢复后的注册表通过撤包复核才允许启动旧环境。 */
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
          (manifest.status !== 'in_progress' && manifest.status !== 'needs_repair') ||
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
        const rollingBack = { ...manifest, stage: 'rolling_back', status: 'in_progress' }
        const rollbackStart =
          manifest.stage === 'rolling_back' && manifest.status === 'in_progress'
            ? checkpoint.revision
            : replaceCheckpoint(file, checkpoint.revision, rollingBack, assertHeld)
        const verified = await handoff.verifyTakeover()
        signal.throwIfAborted()
        const previous = manifest.failureEvidence as { excludedVersions?: Record<string, string[]> }
        const metadata: ReleaseMetadata = {
          excludedVersions: Object.assign(Object.create(null), previous?.excludedVersions),
        }
        const source = handoffQuerySource(config, checkpoint.operationId, verified, 'previous')
        await ensureInstallerIdle(appRoot)
        assertHeld()
        assertCheckpoint(file, rollbackStart)
        try {
          await restoreStartupData(source, appRoot, checkpoint.operationId)
        } catch {
          return saveRepair(
            file,
            rollbackStart,
            rollingBack,
            assertHeld,
            new OperationFailure(
              'STARTUP_RESTORE_FAILED',
              'rolling_back',
              true,
              '还原同批数据失败，请重试。'
            ),
            'startup_failed'
          )
        }
        signal.throwIfAborted()
        const failure = await readReleaseMetadata(
          source,
          metadata,
          { checkYanks: true },
          AbortSignal.any([signal, AbortSignal.timeout(80_000)])
        )
        signal.throwIfAborted()
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        const evidence = {
          ...previous,
          excludedVersions: metadata.excludedVersions,
          t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
        }
        if (failure || metadata.yanksStatus !== 'ok') {
          return saveRepair(
            file,
            rollbackStart,
            { ...rollingBack, failureEvidence: evidence },
            assertHeld,
            new OperationFailure(
              failure?.code ?? 'STARTUP_HOTUPDATE_ROLLBACK_REVOKED',
              'rolling_back',
              failure?.retryable ?? true,
              failure?.message ?? '回退环境包含已撤回的插件版本，已保留原操作和备份。'
            ),
            failure ? 'query_incomplete' : 'unsolvable'
          )
        }
        const rollback = { ...rollingBack, failureEvidence: evidence }
        const revision = replaceCheckpoint(file, rollbackStart, rollback, assertHeld)
        const result = await handoff.recover()
        if (
          result.recoveryResult !== 'restored_previous' ||
          typeof result.restoreManifest !== 'string'
        )
          throw startupHandoffFailure('STARTUP_HANDOFF_RECOVERY_UNCONFIRMED', '未确认恢复原环境。')
        assertHeld()
        assertCheckpoint(file, revision)
        recordSkippedCommit(file, checkpoint.operationId, result.skippedCommit)
        await ensureInstallerIdle(appRoot)
        signal.throwIfAborted()
        backendStartAttempted = true
        const started = await startHandoffBackend(
          backend,
          checkpoint.operationId,
          manifest,
          result.restoreManifest
        )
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
