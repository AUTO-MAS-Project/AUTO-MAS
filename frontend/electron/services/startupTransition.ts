import { createHash } from 'node:crypto'
import { createReadStream, createWriteStream } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pipeline } from 'node:stream/promises'
import yauzl from 'yauzl'
import {
  activeManifest,
  isSkippedHotUpdate,
  OperationFailure,
  OperationHandoff,
  recordSkippedCommit,
} from './operationHandoffService'
import { boundPluginReleases, handoffQuerySource } from './startupCandidate'
import {
  canResumeSwap,
  CheckpointSession,
  ensureInstallerIdle,
  isPluginChange,
  retainedUpgradeSdk,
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
async function boot(
  ctx: Transition,
  restoreManifest?: string
): Promise<OperationFailure | undefined> {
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
  if (restoreManifest) env.AUTO_MAS_RESTORE_MANIFEST = restoreManifest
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

async function hashFileSha256(filePath: string): Promise<string> {
  const hash = createHash('sha256')
  await new Promise<void>((resolve, reject) => {
    const stream = createReadStream(filePath)
    stream.on('data', chunk => hash.update(chunk))
    stream.on('error', reject)
    stream.on('end', () => resolve())
  })
  return 'sha256:' + hash.digest('hex')
}

async function extractZipEntryToFile(
  archiveFile: string,
  targetEntry: string,
  outputPath: string
): Promise<boolean> {
  return new Promise((resolve, reject) => {
    yauzl.open(archiveFile, { lazyEntries: true }, (openErr, zipfile) => {
      if (openErr || !zipfile) {
        reject(openErr ?? new Error('无法打开回退备份归档'))
        return
      }
      let settled = false
      const finish = (err?: unknown, found = false) => {
        if (settled) return
        settled = true
        try {
          zipfile.close()
        } catch {
          // 忽略关闭异常
        }
        if (err) reject(err)
        else resolve(found)
      }
      zipfile.on('error', err => finish(err))
      zipfile.on('end', () => finish(undefined, false))
      zipfile.on('entry', entry => {
        const normalized = entry.fileName.replace(/\\/g, '/')
        if (normalized !== targetEntry || normalized.endsWith('/')) {
          zipfile.readEntry()
          return
        }
        zipfile.openReadStream(entry, (streamErr, readStream) => {
          if (streamErr || !readStream) {
            finish(streamErr ?? new Error('无法读取备份归档条目'))
            return
          }
          pipeline(readStream, createWriteStream(outputPath))
            .then(() => finish(undefined, true))
            .catch(err => finish(err))
        })
      })
      zipfile.readEntry()
    })
  })
}

/** 校验同批备份归档并流式提取换入前的 plugin_registry.yaml 到临时目录，避免读取大归档爆内存或读取失败新后端写脏的现盘注册表。 */
async function extractBackupRegistry(
  dataRoot: string,
  operationId: string,
  backup: { backupId?: string; archivePath?: string; archiveSha256?: string } | undefined
): Promise<{ dir: string; registryPath: string }> {
  const expectedPath = `backup/AUTO-MAS-op-${operationId}.zip`
  if (
    backup?.backupId !== operationId ||
    backup.archivePath !== expectedPath ||
    typeof backup.archiveSha256 !== 'string'
  )
    throw startupHandoffFailure('STARTUP_ROLLBACK_BACKUP_INVALID', '无法核验同批回退备份记录。')
  const archiveFile = join(dataRoot, expectedPath)
  const digest = await hashFileSha256(archiveFile).catch(() => {
    throw startupHandoffFailure('STARTUP_ROLLBACK_BACKUP_INVALID', '缺少同批回退备份归档。')
  })
  if (digest !== backup.archiveSha256)
    throw startupHandoffFailure('STARTUP_ROLLBACK_BACKUP_INVALID', '同批回退备份摘要不一致。')
  const dir = await mkdtemp(join(tmpdir(), 'mas-rollback-reg-'))
  const registryPath = join(dir, 'plugin_registry.yaml')
  try {
    await extractZipEntryToFile(archiveFile, 'config/plugin_registry.yaml', registryPath)
  } catch {
    await rm(dir, { recursive: true, force: true })
    throw startupHandoffFailure('STARTUP_ROLLBACK_BACKUP_INVALID', '无法解析同批回退备份归档。')
  }
  return { dir, registryPath }
}

/** 在同一租约下换回旧环境并还原数据。只允许复核后的注册表进入业务启动。 */
async function rollback(ctx: Transition) {
  const { config, session, handoff, signal } = ctx
  const { operationId, manifest } = session
  const hot = manifest.kind === 'same_sdk_hot_update'
  checkRollbackTarget(manifest)
  await guard(ctx)
  if (
    manifest.stage !== 'rolling_back' ||
    manifest.status !== 'in_progress' ||
    session.evidence.rollbackYanksStatus !== 'pending'
  )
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
    if (hot)
      recordSkippedCommit(
        config.appRoot,
        (manifest.target as { targetSourceCommit?: string } | undefined)?.targetSourceCommit,
        result.skippedCommit
      )

    // 回退后先复核同批备份中的旧注册表撤包状态，再由旧后端在读配置前按 AUTO_MAS_RESTORE_MANIFEST 还原同批数据。
    const source = resolveSolverPython(config)
    const metadata = releaseMetadata(manifest)
    let failure: Awaited<ReturnType<typeof readReleaseMetadata>>
    let extracted: { dir: string; registryPath: string } | undefined
    try {
      if (result.dataRestored !== true) {
        extracted = await extractBackupRegistry(
          config.dataRoot,
          operationId,
          manifest.backup as
            | { backupId?: string; archivePath?: string; archiveSha256?: string }
            | undefined
        )
      }
      failure = await readReleaseMetadata(
        source,
        metadata,
        { checkYanks: true, registryPath: extracted?.registryPath },
        AbortSignal.any([signal, AbortSignal.timeout(80_000)])
      )
    } finally {
      if (extracted) await rm(extracted.dir, { recursive: true, force: true })
    }
    await guard(ctx)
    // 回退查询与候选查询分开，重试不能把旧注册表的查询结果当作换入凭据。
    const evidence = {
      ...session.evidence,
      excludedVersions: metadata.excludedVersions,
      rollbackYanksStatus: metadata.yanksStatus ?? 'incomplete',
      dataRestored: result.dataRestored === true,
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
    session.update({
      failureEvidence: {
        ...evidence,
        t02YanksStatus: 'ok',
        rollbackYanksStatus: 'ok',
        outcome: 'startup_failed',
        code: hot ? 'STARTUP_HOTUPDATE_INTERRUPTED' : 'STARTUP_PLUGIN_INTERRUPTED',
        failedStage: 'verifying_boot',
        retryable: false,
        persistAsActiveNeedsRepair: false,
        recoveryResult: 'restored_previous',
      },
    })
    // 撤包复核通过后，再调用 Runtime recover 复核排除集并发布可启动状态，避免离线还原绕过启动门禁。
    const published = await handoff.recover()
    if (published.recoveryResult !== 'restored_previous')
      throw startupHandoffFailure('STARTUP_HANDOFF_RECOVERY_UNCONFIRMED', '未确认恢复原环境。')
    await guard(ctx)
    const restoreManifest =
      result.dataRestored === true ? undefined : (result.restoreManifest as string | undefined)
    const failureToRestart = await boot(ctx, restoreManifest)
    if (failureToRestart)
      return session.repair(
        failureToRestart,
        'startup_failed',
        { ...evidence, persistAsActiveNeedsRepair: true },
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
    if (hot) {
      session.update({ failureEvidence: evidence })
      return { rollback: true } as const
    }
    const untouched = verified.swapUnstarted === true && !verified.nextStage
    const first = manifest.kind === 'first_run'
    const retryRetainedUpgrade = untouched && retainedUpgradeSdk(manifest)
    return {
      report: session.repair(
        new OperationFailure(
          'STARTUP_HANDOFF_CANDIDATE_YANKED',
          'candidate.verify',
          (untouched && first) || retryRetainedUpgrade,
          '中断换入的候选包含已撤回的版本。'
        ),
        'unsolvable',
        evidence,
        retryRetainedUpgrade ? 'retained_new_sdk_restored_data' : 'repair_required',
        untouched
          ? {
              stage: 'preparing',
              candidate: null,
              lock: null,
              ...(first ? { backup: null } : {}),
            }
          : undefined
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
