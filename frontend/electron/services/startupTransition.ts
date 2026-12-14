import {
  activeManifest,
  isSkippedHotUpdate,
  OperationFailure,
  OperationHandoff,
  recordSkippedCommit,
  restoreStartupData,
} from './operationHandoffService'
import { boundPluginReleases, handoffQuerySource } from './startupCandidate'
import {
  canResumeSwap,
  CheckpointSession,
  ensureInstallerIdle,
  isPluginChange,
  startupHandoffFailure,
  withStartupCheckpoint,
  type HandoffBackend,
  type StartupCheckpoint,
  type StartupHandoffRuntime,
} from './startupCheckpoint'
import {
  readStartupInstalledPreset,
  type StartupInstalledPreset,
  type StartupInstallReceipt,
} from './startupInstalledPreset'
import type { RuntimeLaunchConfig } from './runtime/launchConfig'
import type { PluginConflictReport, PluginPreviewTarget } from './runtime/pluginConflictReport'
import {
  readReleaseMetadata,
  resolveSolverPython,
  type ReleaseMetadata,
} from './runtime/solverInputPreview'

type RecordData = Record<string, unknown>

interface Transition {
  session: CheckpointSession
  handoff: OperationHandoff
  config: RuntimeLaunchConfig
  signal: AbortSignal
  backend: HandoffBackend
  preset?: StartupInstalledPreset
  saveVersion?: () => void
}

export function releaseMetadata(record?: RecordData): ReleaseMetadata {
  const prior = record?.failureEvidence as
    | { excludedVersions?: Record<string, string[]> }
    | undefined
  return { excludedVersions: Object.assign(Object.create(null), prior?.excludedVersions) }
}

export function releaseEvidence(metadata: ReleaseMetadata) {
  return {
    excludedVersions: metadata.excludedVersions,
    t02YanksStatus: metadata.yanksStatus ?? 'incomplete',
  }
}

// 复核只查实际绑定的候选版本，历史排除项仍然有效。
export async function checkCandidateYanks(
  source: ReturnType<typeof resolveSolverPython>,
  metadata: ReleaseMetadata,
  requestedInstalls: readonly PluginPreviewTarget[],
  signal: AbortSignal,
  catalogTarget?: Parameters<typeof readReleaseMetadata>[2]['catalogTarget']
) {
  metadata.yanksChecked = false
  const failure = await readReleaseMetadata(
    source,
    metadata,
    { checkYanks: true, candidateOnly: true, requestedInstalls, catalogTarget },
    signal
  )
  signal.throwIfAborted()
  if (failure || !metadata.yanksStatus)
    return new OperationFailure(
      failure?.code ?? 'YANK_QUERY_INCOMPLETE',
      'candidate.verify',
      failure?.retryable ?? true,
      failure?.message ?? '未能查清候选撤包状态。'
    )
  return metadata.yanksStatus === 'yanked' ||
    requestedInstalls.some(item =>
      metadata.excludedVersions[item.packageName]?.includes(item.version)
    )
    ? 'yanked'
    : 'ok'
}

async function guard(ctx: Transition) {
  await ensureInstallerIdle(ctx.config.appRoot)
  ctx.signal.throwIfAborted()
  ctx.session.assertCurrent()
}

/** 只有本次启动确认就绪才归档。启动或结算失败都先停稳，不能在后端仍运行时回退。 */
async function boot(ctx: Transition): Promise<OperationFailure | undefined> {
  const { session, config, signal, backend, handoff, saveVersion } = ctx
  const { operationId, manifest } = session
  const first = manifest.kind === 'first_run'
  const rollback = manifest.stage === 'rolling_back'
  const process = manifest.processHandoff as
    | { oldBackend?: { timedResumeFrom?: string } }
    | undefined
  const cursor = Date.parse(process?.oldBackend?.timedResumeFrom ?? '')
  const env: NodeJS.ProcessEnv = { AUTO_MAS_OPERATION_ID: operationId }
  if (!first) {
    env.AUTO_MAS_START_REASON = 'update_restart'
    if (Number.isFinite(cursor)) env.AUTO_MAS_TIMED_RESUME_FROM = new Date(cursor).toISOString()
  }
  await guard(ctx)
  try {
    const started = await backend.startForHandoff(env, true, { requireBusinessReady: true })
    signal.throwIfAborted()
    if (!started.success)
      throw new OperationFailure(
        rollback
          ? manifest.kind === 'same_sdk_hot_update'
            ? 'STARTUP_HOTUPDATE_RESTART_FAILED'
            : 'STARTUP_PLUGIN_RESTART_FAILED'
          : (started.code ?? 'STARTUP_HANDOFF_BACKEND_FAILED'),
        'verifying_boot',
        false,
        started.error ?? '后端未能完成业务启动。'
      )
    await session.settleAndActivate(config.appRoot, handoff, backend, signal, saveVersion)
  } catch (error) {
    const stopped = await backend.stopBackend()
    if (!stopped.success)
      throw startupHandoffFailure(
        'STARTUP_HANDOFF_BACKEND_UNSETTLED',
        stopped.error ?? '无法确认后端已退出。'
      )
    if (signal.aborted || session.manifest.stage === 'completed') throw error
    return error instanceof OperationFailure
      ? error
      : new OperationFailure(
          'STARTUP_HANDOFF_BACKEND_FAILED',
          'verifying_boot',
          false,
          '后端启动失败。'
        )
  }
}

/** 新 SDK 不降级，只还原同批数据。首次安装没有旧环境可供回退。 */
async function repairInstallation(
  session: CheckpointSession,
  handoff: OperationHandoff,
  error: OperationFailure
) {
  if (session.manifest.kind === 'first_run') return session.repair(error, 'startup_failed')
  if (session.manifest.kind !== 'full_upgrade')
    throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '交接记录不属于整包升级。')
  if (session.manifest.stage !== 'rolling_back') session.update({ stage: 'rolling_back' })
  session.assertCurrent()
  const result = await handoff.recover()
  if (result.recoveryResult !== 'retained_new_sdk_restored_data')
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_RECOVERY_UNCONFIRMED',
      '未确认整包升级的数据还原结果。'
    )
  return session.repair(
    error,
    'startup_failed',
    {
      ...session.evidence,
      persistAsActiveNeedsRepair: true,
    },
    result.recoveryResult
  )
}

export async function recoverInterruptedInstallation(
  runtime: StartupHandoffRuntime,
  appRoot: string,
  dataRoot: string,
  checkpoint: StartupCheckpoint
) {
  return withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      const first = manifest.kind === 'first_run'
      if (
        (!first && manifest.kind !== 'full_upgrade') ||
        manifest.status !== 'in_progress' ||
        (manifest.stage !== 'verifying_boot' && (first || manifest.stage !== 'rolling_back'))
      )
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '安装交接已离开可恢复阶段。')
      await handoff.verifyTakeover()
      return repairInstallation(
        new CheckpointSession(activeManifest(appRoot), manifest, checkpoint.revision, assertHeld),
        handoff,
        new OperationFailure(
          first ? 'STARTUP_FIRST_RUN_INTERRUPTED' : 'STARTUP_UPGRADE_INTERRUPTED',
          'verifying_boot',
          false,
          '安装后启动中断。'
        )
      )
    }
  )
}

function checkRollbackTarget(manifest: RecordData) {
  const target = manifest.target as RecordData
  const baseline = manifest.baseline as RecordData | undefined
  const plugins = isPluginChange(manifest)
  if (
    (!plugins && manifest.kind !== 'same_sdk_hot_update') ||
    !target?.appVersion ||
    baseline?.appVersion !== target.appVersion ||
    !target.sdkVersion ||
    baseline.sdkVersion !== target.sdkVersion ||
    !baseline.sourceCommit ||
    !target.targetSourceCommit ||
    (plugins
      ? baseline.sourceCommit !== target.targetSourceCommit
      : baseline.sourceCommit === target.targetSourceCommit)
  )
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_TARGET_MISMATCH',
      '原环境与交接记录的版本或源码不一致。'
    )
}

/** 在同一租约下换回旧环境并还原数据。只允许复核后的注册表进入业务启动。 */
async function rollback(ctx: Transition) {
  const { config, session, handoff, signal } = ctx
  const { operationId, manifest } = session
  const hot = manifest.kind === 'same_sdk_hot_update'
  checkRollbackTarget(manifest)
  await guard(ctx)
  // pending 仅允许在停机时恢复旧环境。还原注册表并核验撤包之后才能启动。
  session.update({
    stage: 'rolling_back',
    status: 'in_progress',
    failureEvidence: { ...session.evidence, rollbackYanksStatus: 'pending' },
  })
  try {
    await handoff.verifyTakeover()
    await guard(ctx)
    const result = await handoff.recover()
    if (result.recoveryResult !== 'restored_previous')
      throw startupHandoffFailure('STARTUP_HANDOFF_RECOVERY_UNCONFIRMED', '未确认恢复原环境。')
    await guard(ctx)
    if (hot) recordSkippedCommit(activeManifest(config.appRoot), operationId, result.skippedCommit)

    // recover 仅返回还原清单时，由停稳的旧环境执行一次。后端不再接收还原指令。
    const source = resolveSolverPython(config)
    const backup = manifest.backup as { backupId?: string; archiveSha256?: string } | undefined
    const digest = backup?.backupId === operationId ? backup.archiveSha256 : undefined
    const restored =
      manifest.stage === 'rolling_back' &&
      digest &&
      session.evidence.restoredArchiveSha256 === digest
    if (!restored && result.dataRestored !== true) {
      try {
        await restoreStartupData(source, config.appRoot, operationId)
      } catch {
        return session.repair(
          new OperationFailure(
            'STARTUP_RESTORE_FAILED',
            'rolling_back',
            true,
            '还原同批数据失败，请重试。'
          ),
          'startup_failed'
        )
      }
    }
    // 只在查询期间复用同批还原结果。启动前清除，以免下次跳过被失败后端写过的数据。
    if (!restored && digest)
      session.update({ failureEvidence: { ...session.evidence, restoredArchiveSha256: digest } })
    await guard(ctx)
    const metadata = releaseMetadata(manifest)
    const failure = await readReleaseMetadata(
      source,
      metadata,
      { checkYanks: true },
      AbortSignal.any([signal, AbortSignal.timeout(80_000)])
    )
    await guard(ctx)
    // 回退查询与候选查询分开，重试不能把旧注册表的查询结果当作换入凭据。
    const evidence = {
      ...session.evidence,
      excludedVersions: metadata.excludedVersions,
      rollbackYanksStatus: metadata.yanksStatus ?? 'incomplete',
    }
    if (failure || metadata.yanksStatus !== 'ok') {
      const incomplete = !!failure || !metadata.yanksStatus
      return session.repair(
        new OperationFailure(
          failure?.code ??
            (incomplete
              ? 'YANK_QUERY_INCOMPLETE'
              : hot
                ? 'STARTUP_HOTUPDATE_ROLLBACK_REVOKED'
                : 'STARTUP_ROLLBACK_YANKED'),
          'rolling_back',
          failure?.retryable ?? true,
          failure?.message ?? '回退环境未通过撤包检查，已保留原操作和备份。'
        ),
        incomplete ? 'query_incomplete' : 'unsolvable',
        evidence,
        'restored_previous'
      )
    }
    const cleared = { ...evidence, restoredArchiveSha256: undefined }
    session.update({
      failureEvidence: {
        ...cleared,
        outcome: 'startup_failed',
        code: hot ? 'STARTUP_HOTUPDATE_INTERRUPTED' : 'STARTUP_PLUGIN_INTERRUPTED',
        failedStage: 'verifying_boot',
        retryable: false,
        persistAsActiveNeedsRepair: false,
        recoveryResult: 'restored_previous',
      },
    })
    const failureToRestart = await boot(ctx)
    if (failureToRestart)
      return session.repair(
        failureToRestart,
        'startup_failed',
        { ...cleared, persistAsActiveNeedsRepair: true },
        'restored_previous'
      )
  } catch (error) {
    if (error instanceof OperationFailure || signal.aborted) throw error
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_RECOVERY_FAILED',
      '暂时无法完成回退，请检查启动日志。'
    )
  }
}

export async function recoverInterruptedChange(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend
) {
  return withStartupCheckpoint(
    runtime,
    config.appRoot,
    config.dataRoot,
    checkpoint,
    (manifest, handoff, assertHeld) => {
      if (
        !['in_progress', 'needs_repair'].includes(String(manifest.status)) ||
        !['verifying_boot', 'rolling_back'].includes(String(manifest.stage))
      )
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '交接已离开可恢复阶段。')
      const session = new CheckpointSession(
        activeManifest(config.appRoot),
        manifest,
        checkpoint.revision,
        assertHeld
      )
      return rollback({ session, handoff, config, signal, backend })
    }
  )
}

/** 中断后按实际磁盘位置复核候选。已完成目录换入时，直接验证启动。 */
async function verifyInterruptedSwap(ctx: Transition) {
  const { session, handoff, config, preset, signal } = ctx
  const { operationId, manifest } = session
  const target = manifest.target as RecordData
  const hot = manifest.kind === 'same_sdk_hot_update'
  if (hot && isSkippedHotUpdate(config.appRoot, target.targetSourceCommit as string))
    return { rollback: true } as const
  const verified = await handoff.verifyTakeover()
  const receipt = verified.candidateVerification as RecordData | undefined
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
  const requestedInstalls = boundPluginReleases(config.appRoot, manifest, receipt.releases, preset)
  const metadata = releaseMetadata(manifest)
  const check = await checkCandidateYanks(
    handoffQuerySource(config, operationId, receipt),
    metadata,
    requestedInstalls,
    signal
  )
  await guard(ctx)
  const evidence = { ...session.evidence, ...releaseEvidence(metadata) }
  if (check instanceof OperationFailure)
    return { report: session.repair(check, 'query_incomplete', evidence) }
  if (check === 'yanked') {
    const untouched = verified.swapUnstarted === true && !verified.nextStage
    if (hot || (isPluginChange(manifest) && !untouched)) {
      session.update({ failureEvidence: evidence })
      return { rollback: true } as const
    }
    if (untouched) {
      // 只有 Runtime 核实没有移动任何组件，才允许废弃原锁并在原环境重算。
      session.update({
        stage: 'preparing',
        candidate: null,
        lock: null,
        backup: null,
        ...(isPluginChange(manifest) && {
          replanPackages: requestedInstalls.map(({ packageName }) => ({ packageName })),
        }),
        failureEvidence: evidence,
      })
    }
    return {
      report: session.repair(
        new OperationFailure(
          'STARTUP_HANDOFF_CANDIDATE_YANKED',
          'candidate.verify',
          untouched,
          '候选包含已撤回的版本。'
        ),
        untouched ? 'prepare_failed' : 'unsolvable',
        evidence
      ),
    }
  }
  session.update({ status: 'in_progress', failureEvidence: evidence })
  return { activated: verified.nextStage === 'verifying_boot' ? verified : undefined }
}

/** 所有候选只在这里推进备份、换入、验证启动和结算。中断续接从落盘阶段继续。 */
export async function runStartupStages(
  ctx: Transition,
  afterBackup?: () => Promise<void>
): Promise<PluginConflictReport | undefined> {
  const { session, handoff, signal } = ctx
  const { operationId, manifest } = session
  const first = manifest.kind === 'first_run'
  const plugin = isPluginChange(manifest)
  const hot = manifest.kind === 'same_sdk_hot_update'
  const resumed = manifest.stage === 'swapping'
  if (plugin || hot) checkRollbackTarget(manifest)
  if (!resumed && manifest.stage !== 'backing_up')
    throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '候选未进入可换入阶段。')
  await guard(ctx)
  try {
    if (!resumed) {
      const backup = await handoff.quiescentBackup(String(manifest.kind))
      if (!first && backup.restoreRequiredBeforeConfigLoad !== true)
        throw startupHandoffFailure('STARTUP_HANDOFF_BACKUP_INVALID', '缺少可恢复的同批数据备份。')
      await guard(ctx)
      if (afterBackup) {
        await afterBackup()
        await guard(ctx)
      }
      session.update({ stage: 'swapping', backup })
    }

    let activated: RecordData | undefined
    if (resumed || plugin) {
      const checked = await verifyInterruptedSwap(ctx)
      if ('rollback' in checked) return rollback(ctx)
      if ('report' in checked) return checked.report
      activated = checked.activated
    }
    activated ??= await handoff.swap()
    const retained = activated.preservedPrevious as RecordData | undefined
    if (
      !first &&
      (retained?.venvDir !== `runtime/previous/${operationId}/venv` ||
        (!plugin && retained.sourceDir !== `runtime/previous/${operationId}/repo`))
    )
      throw startupHandoffFailure(
        hot ? 'STARTUP_HOTUPDATE_SWAP_UNCONFIRMED' : 'STARTUP_HANDOFF_SWAP_UNCONFIRMED',
        'Runtime 未确认保留换入前的环境和源码。'
      )
    session.update({ stage: 'verifying_boot', preservedPrevious: retained })
  } catch (error) {
    await guard(ctx)
    const swapping = session.manifest.stage === 'swapping'
    const failure =
      error instanceof OperationFailure
        ? error
        : startupHandoffFailure(
            'STARTUP_HANDOFF_FAILED',
            error instanceof Error ? error.message : '候选换入失败。'
          )
    if (hot && swapping && !failure.retryable) {
      if (resumed) return rollback(ctx)
      // 目录可能只移动了一部分，保留 swapping 供下次从磁盘核验。
      throw failure
    }
    return session.repair(failure, swapping ? 'swap_failed' : 'prepare_failed')
  }
  signal.throwIfAborted()
  const failed = await boot(ctx)
  if (!failed) return
  return hot || plugin ? rollback(ctx) : repairInstallation(session, handoff, failed)
}

export async function resumeInterruptedCandidateSwap(
  runtime: StartupHandoffRuntime,
  config: RuntimeLaunchConfig,
  receipt: StartupInstallReceipt | undefined,
  checkpoint: StartupCheckpoint,
  signal: AbortSignal,
  backend: HandoffBackend,
  saveVersion?: () => void
) {
  const { appRoot, dataRoot } = config
  return withStartupCheckpoint(
    runtime,
    appRoot,
    dataRoot,
    checkpoint,
    async (manifest, handoff, assertHeld) => {
      if (
        manifest.stage !== 'swapping' ||
        (manifest.status !== 'in_progress' && !canResumeSwap(manifest))
      )
        throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '交接已离开换入阶段。')
      let preset: StartupInstalledPreset | undefined
      if (!isPluginChange(manifest) && manifest.kind !== 'same_sdk_hot_update') {
        const first = manifest.kind === 'first_run'
        const target = manifest.target as RecordData
        if (receipt) {
          preset = await readStartupInstalledPreset(
            appRoot,
            receipt.appVersion,
            receipt.originAppVersion
          )
          if (preset?.receiptSha256 !== receipt.receiptSha256)
            throw startupHandoffFailure('STARTUP_HANDOFF_CHANGED', '安装收据已变化。')
        }
        if (
          (!first && manifest.kind !== 'full_upgrade') ||
          !preset ||
          manifest.installationReceiptSha256 !== preset.receiptSha256 ||
          target.appVersion !== preset.appVersion ||
          target.targetSourceCommit !== preset.sourceCommit ||
          (!first && target.originAppVersion !== preset.originAppVersion)
        )
          throw startupHandoffFailure(
            'STARTUP_HANDOFF_TARGET_MISMATCH',
            '无法确认中断换入的目标与启动记录。'
          )
      }
      const session = new CheckpointSession(
        activeManifest(appRoot),
        manifest,
        checkpoint.revision,
        assertHeld
      )
      return runStartupStages({ session, handoff, config, signal, backend, preset, saveVersion })
    }
  )
}
