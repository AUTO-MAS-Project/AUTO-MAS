import { join } from 'node:path'
import { acquireOperationWriter } from './runtime/operationWriter'
import { getLogger } from './logger'
import { activeManifest, OperationFailure, OperationHandoff } from './operationHandoffService'
import type { RuntimeClient, RuntimeLaunchConfig } from './runtime'
import type { PluginConflictReport } from './runtime/pluginConflictReport'
import { checked, checkHotStage, planCandidate, runSourceCommand } from './startupCandidate'
import {
  archive,
  checkpoint,
  commitPattern,
  newOperation,
  readJson,
  readOperation,
  readSkippedCommits,
  tag,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'

const logger = getLogger('同 SDK 热更')

export type OnlineHotUpdateResult =
  /**
   * 候选已准备并核验，交接记录已落盘，下次启动由启动接管换入。
   * remoteCommit 是记录中实际待换入的提交；远端已前进时仍是先准备好的那一个。
   * confirmAtStartup 表示包版本有变化，启动换入前需用户确认方案。
   */
  | {
      status: 'ready'
      operationId: string
      remoteCommit: string
      confirmAtStartup: boolean
      commitMessage?: string
    }
  /** 该提交此前热更失败并已回退，不再自动准备。 */
  | { status: 'skipped' }
  /** 交接锁或其他操作占用，稍后重试即可，当前后端不受影响。 */
  | { status: 'busy'; message: string }
  | {
      status: 'rejected'
      code: string
      retryable: boolean
      message: string
      /** 插件 SDK 变化，只能通过完整安装包升级。 */
      requiresFullUpgrade: boolean
      /** 求解无解或查询未完成时的结构化冲突明细，供共用冲突面板展示。 */
      conflictReport?: PluginConflictReport
    }

export interface OnlineHotUpdateRequest {
  baseUrl: string
  /** 当前主程序版本。热更不改变主程序版本。 */
  appVersion: string
  /** Runtime 远端检查返回的发布分支版本，用于暂存。 */
  releaseVersion: string
  remoteCommit: string
  /**
   * 受监督的 Python 后端进程及其系统创建时间。下次启动时 Runtime 凭它确认旧后端已退出，
   * 才允许备份与换入。不得用 Runtime 监督进程或后端就绪时间代替。
   */
  oldBackend: { pid: number; startedAt: string }
  signal?: AbortSignal
}

/** 本模块写出、候选已就绪并等待下次启动接管的热更记录。 */
function pendingHotUpdate(op: StartupOperation) {
  return (
    op.kind === 'same_sdk_hot_update' &&
    op.stage === 'handoff_pending' &&
    op.status === 'waiting_handoff' &&
    !!op.candidate
  )
}

function ready(op: StartupOperation, commitMessage?: string): OnlineHotUpdateResult {
  return {
    status: 'ready',
    operationId: op.operationId,
    remoteCommit: op.target.targetSourceCommit!,
    confirmAtStartup: !op.userDecisions.confirmedAt,
    commitMessage,
  }
}

/**
 * 运行中放弃本次热更：记为已取消并交由 Runtime 清理候选目录，再归档。
 * 清理失败时保留 completed 记录，下次启动会补做结案，不影响当前业务。
 */
async function abandon(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  error: unknown
) {
  const evidence = op.failureEvidence
  if (evidence.outcome === 'none') evidence.outcome = 'cancelled'
  if (error instanceof OperationFailure) {
    evidence.failedStage = error.failedStage
    evidence.code = error.code
    evidence.retryable = error.retryable
  } else {
    evidence.failedStage = op.stage
    evidence.code = 'HOT_UPDATE_PREPARE_FAILED'
    evidence.retryable = true
  }
  checkpoint(config.appRoot, op, 'completed', 'cancelled')
  try {
    const pending = await new OperationHandoff(client, config.dataRoot, op.operationId).settle()
    if (!pending) archive(config.appRoot, op)
  } catch (cleanupError) {
    logger.warn('热更候选清理失败，下次启动将重试结案', cleanupError)
  }
}

function rejected(error: unknown, op?: StartupOperation): OnlineHotUpdateResult {
  const failure = error instanceof OperationFailure ? error : undefined
  const code = failure?.code ?? 'HOT_UPDATE_PREPARE_FAILED'
  const message = error instanceof Error ? error.message : String(error)
  const evidence = op?.failureEvidence
  const outcome = evidence?.outcome
  return {
    status: 'rejected',
    code,
    retryable: failure?.retryable ?? true,
    message,
    requiresFullUpgrade: code === 'SDK_VERSION_MISMATCH',
    // 记录归档前取出冲突插件、依赖者与缺包明细，否则界面只剩一句摘要。
    conflictReport:
      op && failure && (outcome === 'unsolvable' || outcome === 'query_incomplete')
        ? {
            operationId: op.operationId,
            code,
            stage: failure.failedStage,
            retryable: failure.retryable,
            outcome,
            message,
            ...(outcome === 'query_incomplete' &&
              evidence?.diagnostics && { diagnostics: evidence.diagnostics }),
            conflicts: outcome === 'query_incomplete' ? [] : (evidence?.conflicts ?? []),
            confirmedUninstalls: op.userDecisions.confirmedUninstalls,
          }
        : undefined,
  }
}

/**
 * 应用运行时准备同 SDK 热更：把暂存钉到远端检查的提交，复用启动接管的求解与候选准备，
 * 核对 SDK 后写入交接记录。换入、回退与失败提交记账均由下次启动的接管流程完成。
 */
export async function prepareOnlineHotUpdate(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  request: OnlineHotUpdateRequest
): Promise<OnlineHotUpdateResult> {
  const { appRoot, dataRoot } = config
  const { remoteCommit } = request
  const version = tag(request.appVersion)
  if (!commitPattern.test(remoteCommit))
    return rejected(
      new OperationFailure(
        'INVALID_COMMIT',
        'workspace.check',
        true,
        'Runtime 未返回有效的更新提交'
      )
    )
  const { oldBackend } = request
  if (
    !Number.isSafeInteger(oldBackend.pid) ||
    oldBackend.pid <= 0 ||
    !Number.isFinite(Date.parse(oldBackend.startedAt))
  )
    return { status: 'busy', message: '后端尚未就绪，暂不准备后端更新' }
  const saved = readJson<StartupConfig>(join(dataRoot, 'config/frontend_config.json')) ?? {}
  if (!saved.initializedVersion || tag(saved.initializedVersion) !== version)
    return { status: 'busy', message: '当前版本尚未完成启动检查，暂不准备后端更新' }

  const controller = new AbortController()
  const signal = request.signal
    ? AbortSignal.any([request.signal, controller.signal])
    : controller.signal
  let unlock: () => Promise<void>
  try {
    unlock = await acquireOperationWriter(client, appRoot, version, () => controller.abort())
  } catch (error) {
    return { status: 'busy', message: error instanceof Error ? error.message : String(error) }
  }
  try {
    let existing: StartupOperation | undefined
    try {
      existing = readOperation(readJson(activeManifest(appRoot)))
    } catch (error) {
      return { status: 'busy', message: error instanceof Error ? error.message : String(error) }
    }
    if (existing) {
      if (!pendingHotUpdate(existing) || existing.target.appVersion !== version)
        return { status: 'busy', message: '存在尚未完成的启动或插件操作' }
      // 已备好的候选保留到下次启动换入。Runtime 只能清理当前记录的候选，
      // 不能先毁掉它再去验证远端的新提交；新提交在换入后的下一轮检查再准备。
      if (existing.target.targetSourceCommit !== remoteCommit)
        logger.info('远端已有更新的提交，先保留已就绪的热更，换入后再准备新提交')
      // 后端崩溃被重新拉起后，记录必须指向当前仍在运行的进程。
      const recorded = existing.processHandoff.oldBackend
      if (recorded?.pid !== oldBackend.pid || recorded.startedAt !== oldBackend.startedAt) {
        existing.processHandoff.oldBackend = { ...oldBackend }
        checkpoint(appRoot, existing, existing.stage, existing.status)
      }
      return ready(existing)
    }
    // 先核对已就绪的记录再查跳过名单：远端落到失败提交时，已备好的候选仍会在下次启动换入。
    if (readSkippedCommits(appRoot).includes(remoteCommit)) return { status: 'skipped' }

    const op = newOperation(
      version,
      version,
      undefined,
      false,
      saved.initializedEnvironment?.excludedVersions ?? {}
    )
    op.kind = 'same_sdk_hot_update'
    op.target.originAppVersion = version
    op.target.targetSourceCommit = remoteCommit
    op.baseline.sdkVersion = saved.initializedEnvironment?.sdkVersion ?? ''
    // 下次接管时由实际启动来源确定退出原因，后台准备时用户尚未决定是否重启。
    op.processHandoff.oldBackend = { ...oldBackend }
    // 先落盘再暂存，中途退出时启动接管能认领或清理候选目录。
    checkpoint(appRoot, op, 'preparing', 'waiting_handoff')
    try {
      const staged = checked(
        await runSourceCommand(
          client,
          [
            'workspace',
            'stage',
            '--operation-id',
            op.operationId,
            '--version',
            request.releaseVersion,
            '--release-commit',
            remoteCommit,
          ],
          signal
        ),
        'workspace.stage'
      )
      const hostDependencies = checkHotStage(staged, op)
      checkpoint(appRoot, op, 'preparing', 'waiting_handoff')
      let confirmAtStartup = false
      const prepare = await planCandidate(
        config,
        client,
        op,
        undefined,
        saved.initializedEnvironment,
        signal,
        message => logger.debug(message),
        async ({ changes }) => {
          // 后台检查不能弹窗。照常准备候选，有包变化（含宿主间接依赖）时只把确认留到启动换入前。
          confirmAtStartup =
            changes.uninstalls.length > 0 ||
            changes.resolved.length > 0 ||
            (changes.removed?.length ?? 0) > 0
          return true
        },
        { baseUrl: request.baseUrl, hostDependencies }
      )
      if (!prepare || !(await prepare()))
        throw new OperationFailure(
          'CANDIDATE_INVALID',
          'candidate.prepare',
          true,
          '未能准备热更候选环境'
        )
      signal.throwIfAborted()
      if (confirmAtStartup) {
        // 清除确认后，启动接管会重新展示方案；锁与输入未变时复核并复用此候选。
        op.userDecisions.confirmedAt = null
        delete op.userDecisions.confirmedPlan
      }
      checkpoint(appRoot, op, 'handoff_pending', 'waiting_handoff')
      return ready(op, typeof staged.commitMessage === 'string' ? staged.commitMessage : undefined)
    } catch (error) {
      // 应用退出或丢失交接锁时保留记录，由下次启动接管继续或清理。
      if (signal.aborted) throw error
      await abandon(config, client, op, error)
      return rejected(error, op)
    }
  } finally {
    await unlock()
  }
}
