/**
 * 初始化总流程服务
 * 协调 Runtime 准备与后端启动
 */

import { app } from 'electron'
import { BackendService, BackendStartResult } from './backendService'
import { getBackendOwnership } from './instanceConfig'
import type { ApplicationExitReason, OwnedAutomaticApplicationExit } from './applicationExit'
import type { DesktopSessionQuitPolicy } from './desktopSessionProtocol'
import { RUNTIME_KILL_WAIT_MS, RUNTIME_STOP_TIMEOUT_MS, waitForSettle } from './runtime/shutdown'
import {
  type RuntimeProgressEvent,
  RuntimeLaunchMode,
  RuntimeRemediation,
  resolveRuntimeLaunchConfig,
} from './runtime'
import {
  BootstrapProgressUpdate,
  INITIALIZATION_STAGE_INDEX,
  InitializationRunStage,
  InitializationStage,
  InitializationStageStatus,
  RuntimeInitializationService,
  RuntimeRetryMode,
  RuntimeStageOutcome,
  emitDevelopmentSkipProgress,
} from './runtimeInitializationService'

// 导入日志服务
import { getLogger } from './logger'
import { installBlockMessage } from './installGuard'
import { checkStartupVersion } from './installedRelease'
import { StartupHandoff } from './startupHandoff'
import { hasStartupOperation } from './startupOperation'
import type { StartupRetry, StartupPlan } from './runtime/pluginConflictReport'
import { canRetryStartup } from './startupRecovery'
import { StartupRetries, temporaryError } from './startupRetry'
import { localStartupAttempt, inStartupOperation } from './startupHardware/monitor'
const logger = getLogger('初始化服务')

// ==================== 类型定义 ====================

export interface InitializationProgress {
  startupPlan?: StartupPlan
  stage: InitializationStage
  stageIndex: number
  totalStages: number
  progress: number
  message: string
  /** Runtime 给出的机器可读段状态。 */
  status?: InitializationStageStatus
  /** 本次进度对应的 Runtime 模式。 */
  runtimeMode?: RuntimeLaunchMode
  /** 当前阶段没有可靠总量，界面应展示持续活动状态而不是精确百分比。 */
  indeterminate?: boolean
  /** 以下字段只有 Runtime 链路产生，原样透传 `BootstrapProgressUpdate` 的同名字段。 */
  runtimeStage?: string
  runtimeStatus?: string
  item?: string
  source?: string
  targetVersion?: string
  sourceName?: string
  sourceIndex?: number
  sourceCount?: number
  bytesPerSecond?: number
  current?: number
  total?: number
  details?: {
    checkInfo?: unknown // Runtime 检查详情
    currentMirror?: string
    mirrorProgress?: { current: number; total: number }
    downloadSpeed?: number
    downloadSize?: number
    operationDesc?: string
  }
}

export type InitializationProgressCallback = (progress: InitializationProgress) => void

export interface InitializationResult {
  installCheckFailed?: boolean
  installLaunchFailed?: boolean
  recoveryMessage?: string
  recoveryKind?: 'hot' | 'plugins'
  success: boolean
  error?: string
  completedStages: string[]
  failedStage?: string
  failureOrigin?: 'runtime_binary'
  networkUnavailable?: true
  /** 失败时按需透传 Runtime 的结构化详情。 */
  code?: string
  retryable?: boolean
  remediation?: RuntimeRemediation[]
  logs?: string
  logPath?: string
  runtimeFailure?: BackendStartResult['runtimeFailure']
}

interface StartupPreferences {
  version: string
  initializedVersion?: string
  autoUpdate: boolean
  autoStart?: boolean
}

interface DesktopStartupAttempt {
  attempt: number
  durationMs: number
  result: InitializationResult
}

// ==================== 初始化服务类 ====================

export class InitializationService {
  readonly ownsBackend = getBackendOwnership() === 'owned'
  private appRoot: string
  private backendService: BackendService
  /** 同一初始化生命周期复用编排器，保留失败后的处置动作。 */
  private runtimeService: RuntimeInitializationService | null = null

  constructor(appRoot: string) {
    this.appRoot = appRoot
    this.backendService = new BackendService(appRoot)
  }

  private desktopStartup: Promise<InitializationResult> | null = null
  private handoff?: StartupHandoff
  private handoffCompletion?: Promise<void>
  private pendingPlan?: { id: string; finish: (accepted: boolean) => void }

  respondStartupPlan(id: string, accepted: boolean) {
    if (!this.pendingPlan || this.pendingPlan.id !== id || typeof accepted !== 'boolean')
      throw new Error('启动方案已变化')
    this.pendingPlan.finish(accepted)
  }
  private startupPreferences?: StartupPreferences
  private startupInstallBlock: string | null = null
  private desktopState: {
    runtimeMode: RuntimeLaunchMode
    flowKind: 'startup' | 'first-run' | 'update'
    fullInitialization: boolean
    state: 'running' | 'ready' | 'failed'
    progress: InitializationProgress[]
    attempts: DesktopStartupAttempt[]
  } | null = null
  private closing = false
  private environmentOperation: Promise<unknown> | null = null
  private stopFlight: Promise<void> | null = null
  private shutdownRequested = false

  /** 进程拥有启动任务；晚到的窗口读取快照并接回同一结果，包括失败。 */
  startDesktopStartup(
    preferences: StartupPreferences,
    onProgress?: InitializationProgressCallback,
    retry?: StartupRetry
  ): Promise<InitializationResult> {
    if (!this.ownsBackend) return Promise.resolve({ success: true, completedStages: [] })
    if (this.desktopStartup) return this.desktopStartup
    this.startupPreferences = preferences
    const config = resolveRuntimeLaunchConfig(this.appRoot)
    const runtimeMode = config.mode
    const takeover =
      runtimeMode === 'managed' && hasStartupOperation(config.appRoot, app?.isPackaged)
    const fullInitialization =
      runtimeMode === 'managed' &&
      (takeover || preferences.autoUpdate || preferences.initializedVersion !== preferences.version)
    this.desktopState = {
      runtimeMode,
      flowKind: fullInitialization
        ? preferences.initializedVersion
          ? 'update'
          : 'first-run'
        : 'startup',
      fullInitialization,
      state: 'running',
      progress: [],
      attempts: [],
    }
    const state = this.desktopState
    const publish = (progress: InitializationProgress) => {
      const index = state.progress.findIndex(item => item.stage === progress.stage)
      if (index < 0) state.progress.push(progress)
      else state.progress[index] = progress
      onProgress?.(progress)
    }
    // 先登记 Promise，再执行，窗口创建无需等待这条链。
    // 激活已放行窗口时，上一次交接可能仍持锁清理。等待后再检查退出状态。
    this.desktopStartup = Promise.resolve(this.handoffCompletion)
      .then(async () => {
        if (this.closing) return this.cancelledStartup()
        if (runtimeMode === 'managed') {
          let currentHandoff: StartupHandoff | undefined
          try {
            checkStartupVersion(preferences.version, preferences.initializedVersion)
            if (takeover) {
              const progress = (
                message: string,
                transfer?: RuntimeProgressEvent,
                startupPlan?: StartupPlan,
                runtimeStatus: string | undefined = transfer?.status
              ) =>
                publish({
                  stage: 'dependency',
                  stageIndex: INITIALIZATION_STAGE_INDEX.dependency,
                  totalStages: 7,
                  progress: transfer?.percent ?? 0,
                  indeterminate: transfer?.percent == null,
                  status: 'running',
                  message,
                  runtimeStage: transfer?.stage,
                  runtimeStatus,
                  item: transfer?.item,
                  source: transfer?.source,
                  current: transfer?.current,
                  total: transfer?.total,
                  bytesPerSecond: transfer?.bytesPerSecond,
                  startupPlan,
                })
              const handoff = new StartupHandoff(
                config,
                this.backendService,
                async (plan, signal) => {
                  signal.throwIfAborted()
                  return new Promise<boolean>(resolve => {
                    const abort = () => finish(false)
                    const finish = (accepted: boolean) => {
                      this.pendingPlan = undefined
                      signal.removeEventListener('abort', abort)
                      progress('')
                      resolve(accepted)
                    }
                    this.pendingPlan = { id: plan.operationId, finish }
                    signal.addEventListener('abort', abort, { once: true })
                    progress('', undefined, plan)
                  })
                },
                new StartupRetries(preferences.autoStart === true, () =>
                  progress('正在重新尝试启动', undefined, undefined, 'retrying')
                )
              )
              currentHandoff = handoff
              this.handoff = handoff
              const startedAt = performance.now()
              // 只有完成结案尝试并放行业务后才通知页面成功。
              const completion = inStartupOperation(() =>
                handoff.run(preferences.version, preferences.initializedVersion, progress, retry)
              )
              const handoffCompletion = completion.then(
                () => undefined,
                () => undefined
              )
              this.handoffCompletion = handoffCompletion
              void handoffCompletion.then(() => {
                if (this.handoffCompletion === handoffCompletion) this.handoffCompletion = undefined
              })
              const result = await completion
              if (this.closing) return this.cancelledStartup()
              state.attempts.push({ attempt: 1, durationMs: performance.now() - startedAt, result })
              return result
            }
          } catch (error) {
            if (this.closing) return this.cancelledStartup()
            this.startupInstallBlock = error instanceof Error ? error.message : String(error)
            const retryable = !!currentHandoff && !!temporaryError(error)
            return {
              success: false,
              completedStages: [],
              failedStage: 'python',
              code: 'STARTUP_BLOCKED',
              ...currentHandoff?.installNotice,
              error: this.startupInstallBlock,
              retryable,
              remediation: retryable ? ['retry', 'open-log'] : undefined,
            }
          }
        }
        if (fullInitialization && preferences.version !== preferences.initializedVersion) {
          this.startupInstallBlock = await installBlockMessage(undefined, preferences)
          if (this.closing) return this.cancelledStartup()
          if (this.startupInstallBlock) {
            return {
              success: false,
              completedStages: [],
              failedStage: 'python' as const,
              error: this.startupInstallBlock,
              retryable: false,
            }
          }
        }
        let prepareEnvironment = fullInitialization
        for (let attempt = 1; attempt <= 2; attempt += 1) {
          if (this.closing) return this.cancelledStartup()
          if (attempt > 1) localStartupAttempt()?.retry()
          const startedAt = performance.now()
          logger.info(`桌面启动尝试 ${attempt}/2 开始`)
          let failedProgress: InitializationProgress | undefined
          const attemptProgress = (progress: InitializationProgress) => {
            // 自动恢复仍属同一次进行中的启动，不向窗口提前发布最终失败。
            if (progress.status === 'failed') failedProgress = progress
            else publish(progress)
          }
          const result = prepareEnvironment
            ? await this.initialize(attemptProgress)
            : await this.startBackendStage(attemptProgress, 7, [])
          const durationMs = performance.now() - startedAt
          state.attempts.push({ attempt, durationMs, result })
          if (this.closing) return this.cancelledStartup()
          logger.info(
            `桌面启动尝试 ${attempt}/2 ${result.success ? '完成' : '失败'}，耗时 ${durationMs.toFixed(1)}ms` +
              (result.code ? `，code=${result.code}` : '')
          )
          const recover = attempt === 1 && canRetryStartup(result)
          if (result.success || !recover || this.closing) {
            if (failedProgress) publish(failedProgress)
            return result
          }
          const deadline = performance.now() + RUNTIME_STOP_TIMEOUT_MS + RUNTIME_KILL_WAIT_MS
          try {
            const [stopped] = await Promise.all([
              this.backendService.stopBackend(),
              this.runtimeService?.settleFailedAttempt(Math.max(0, deadline - performance.now())),
            ])
            if (!stopped.success) throw new Error(stopped.error || '无法确认上一轮后端已结束')
          } catch (error) {
            const cleanupError = error instanceof Error ? error.message : String(error)
            logger.error(`启动恢复前收口失败：${cleanupError}`)
            if (failedProgress) publish(failedProgress)
            return {
              ...result,
              retryable: false,
              logs: [result.logs, cleanupError].filter(Boolean).join('\n'),
            }
          }
          if (this.closing) return this.cancelledStartup()
          prepareEnvironment &&= !result.completedStages.includes('dependency')
          logger.warn('上一轮启动已收口，自动再试一次')
          if (failedProgress)
            publish({
              ...failedProgress,
              status: 'running',
              progress: 0,
              indeterminate: true,
              runtimeStatus: 'retrying',
              message: '正在重新尝试启动',
            })
        }
        throw new Error('启动尝试次数已耗尽')
      })
      .catch((error: unknown): InitializationResult => ({
        success: false,
        completedStages: [],
        failedStage: fullInitialization ? 'python' : 'backend',
        error: error instanceof Error ? error.message : String(error),
      }))
      .then(result => {
        state.state = result.success ? 'ready' : 'failed'
        return result
      })
    return this.desktopStartup
  }

  getDesktopStartupSnapshot() {
    return this.desktopState ? structuredClone(this.desktopState) : null
  }

  waitForDesktopStartup(): Promise<InitializationResult> | null {
    return this.desktopStartup
  }

  retryDesktopStartup(retry?: StartupRetry, onProgress?: InitializationProgressCallback) {
    if (!this.startupPreferences || !this.managedHandoff)
      throw new Error('当前没有可重试的启动操作')
    if (this.desktopState?.state === 'running' || this.backendService.getStatus().isRunning)
      return this.desktopStartup ?? Promise.resolve({ success: true, completedStages: ['backend'] })
    this.resetDesktopStartup()
    this.startupInstallBlock = null
    return this.startDesktopStartup(
      { ...this.startupPreferences, autoStart: false },
      onProgress,
      retry
    )
  }

  get managedHandoff() {
    return !!this.handoff || !!this.startupInstallBlock
  }

  /** 失败页沿用启动时的安装拒绝原因，放行前仍要检查当前安装标记。 */
  async runtimeUpdateBlockMessage(): Promise<string | null> {
    if (this.handoff) {
      await this.handoffCompletion
      return installBlockMessage()
    }
    return this.startupInstallBlock ?? installBlockMessage()
  }

  /** 显式重试或修复才清除终态；启动期间不允许另一条环境变更链插入。 */
  resetDesktopStartup(): void {
    if (this.desktopState?.state === 'running') throw new Error('启动尚未结束，请稍后再试')
    if (this.closing) throw new Error('应用正在关闭')
    if (this.environmentOperation) throw new Error('运行环境操作尚未结束，请稍后再试。')
    this.desktopStartup = null
    this.desktopState = null
  }

  get isClosing(): boolean {
    return this.closing
  }

  get isEnvironmentBusy(): boolean {
    return this.environmentOperation !== null || this.runtimeService?.isBusy === true
  }

  localWindowExitProof(allowUnknown = false): symbol | undefined {
    if (
      !this.ownsBackend ||
      this.closing ||
      this.isEnvironmentBusy ||
      // 业务已就绪时也可能还在持锁清理，仅关窗口不能绕过收尾。
      this.handoffCompletion !== undefined ||
      this.desktopState?.state === 'running'
    )
      return undefined
    return this.backendService.localWindowExitProof(allowUnknown)
  }

  reserveLocalWindowExit(proof: symbol): boolean {
    if (
      this.localWindowExitProof(true) !== proof ||
      !this.backendService.reserveLocalWindowExit(proof)
    )
      return false
    this.closing = true
    this.shutdownRequested = true
    return true
  }

  /** 手动准备、修复和更新共用占用边界，内部仍复用各服务的启停队列。 */
  async runEnvironmentOperation<T>(operation: () => Promise<T>): Promise<T> {
    this.assertBackendOwnership()
    this.resetDesktopStartup()
    const running = Promise.resolve(this.handoffCompletion).then(() => operation())
    this.environmentOperation = running
    try {
      return await running
    } finally {
      if (this.environmentOperation === running) this.environmentOperation = null
    }
  }

  private cancelledStartup(): InitializationResult {
    return { success: false, completedStages: [], code: 'OPERATION_CANCELLED', error: '启动已取消' }
  }

  /** 取消覆盖 Runtime 对齐、bootstrap 和尚未就绪的 supervise。 */
  stopDesktopStartup(
    shutdown = false,
    reason?: ApplicationExitReason,
    automatic?: OwnedAutomaticApplicationExit,
    allowUncleanExit = false,
    sessionPolicy: DesktopSessionQuitPolicy = 'default'
  ): Promise<void> {
    if (!this.ownsBackend) return Promise.resolve()
    if (this.stopFlight) {
      // 日常停止不能给应用退出提供成功凭证；等它完成后重新核验本次退出。
      if (reason || allowUncleanExit)
        return this.stopFlight.then(() =>
          this.stopDesktopStartup(shutdown, reason, automatic, allowUncleanExit, sessionPolicy)
        )
      this.shutdownRequested ||= shutdown
      return this.stopFlight
    }
    const previouslyShuttingDown = this.shutdownRequested
    this.shutdownRequested ||= shutdown
    this.closing = true
    this.handoff?.cancel()
    this.stopFlight = (async () => {
      const stop = async () => {
        if (reason) {
          const result = await this.backendService.stopBackendForApplicationExit(
            reason,
            automatic,
            sessionPolicy,
            shutdown && allowUncleanExit
          )
          if (!result.success) throw new Error(result.error || '无法停止后端')
          await this.runtimeService?.shutdown()
          return result
        }
        const [result] = await Promise.all([
          this.backendService.stopBackend(),
          this.runtimeService?.shutdown(),
        ])
        return result
      }
      const result = await stop()
      const settled = await waitForSettle(
        Promise.allSettled([
          this.desktopStartup,
          this.handoffCompletion,
          this.environmentOperation,
        ]),
        // 停止后端有独立时限，不能消耗其余环境操作的清理预算。
        RUNTIME_STOP_TIMEOUT_MS + RUNTIME_KILL_WAIT_MS
      )
      if (!settled) throw new Error('无法确认运行环境操作已结束，请重试退出。')
      if (!result.success) {
        // 无退出原因的最终清理只负责结束本地窗口。
        if (!shutdown || !allowUncleanExit || !result.processExited)
          throw new Error(result.error || '无法停止后端')
        logger.warn('后端已异常退出，仅结束前端，未确认数据落盘', result.termination)
      }
      await this.handoff?.discardOnExit()
      this.desktopStartup = null
      this.desktopState = null
      this.runtimeService = null
    })()
      .catch(error => {
        if (reason) this.shutdownRequested = previouslyShuttingDown
        throw error
      })
      .finally(() => {
        this.closing = this.shutdownRequested
        this.stopFlight = null
      })
    return this.stopFlight
  }

  /**
   * 取本次生命周期的 Runtime 编排器。
   *
   * 单步重试与 doctor 走的是另外的 IPC 入口，需要复用同一个实例才能记住上一次失败
   * 给出的处置动作（决定重试用 `dependencies sync` 还是 `dependencies rebuild`）。
   */
  getRuntimeService(): RuntimeInitializationService {
    this.assertBackendOwnership()
    const launchConfig = resolveRuntimeLaunchConfig(this.appRoot)
    if (!this.runtimeService || this.runtimeService.launchConfig.mode !== launchConfig.mode) {
      this.runtimeService = new RuntimeInitializationService({
        launchConfig,
      })
    }
    return this.runtimeService
  }

  /**
   * 执行完整的初始化流程
   */
  async initialize(
    onProgress?: InitializationProgressCallback,
    startBackend: boolean = true
  ): Promise<InitializationResult> {
    this.assertBackendOwnership()
    if (resolveRuntimeLaunchConfig(this.appRoot).mode === 'development') {
      return this.initializeViaDevelopmentRuntime(onProgress, startBackend)
    }
    return this.initializeViaRuntime(onProgress, startBackend)
  }

  /** 把 Runtime 的段进度补齐成现有 7 段进度的形状。 */
  private forwardRuntimeProgress(
    onProgress: InitializationProgressCallback | undefined,
    totalStages: number
  ): (update: BootstrapProgressUpdate) => void {
    const runtimeMode = resolveRuntimeLaunchConfig(this.appRoot).mode
    return update =>
      onProgress?.({
        stage: update.stage,
        stageIndex: INITIALIZATION_STAGE_INDEX[update.stage],
        totalStages,
        progress: update.progress,
        message: update.message,
        status: update.status,
        runtimeMode,
        indeterminate: update.indeterminate,
        runtimeStage: update.runtimeStage,
        runtimeStatus: update.runtimeStatus,
        item: update.item,
        source: update.source,
        targetVersion: update.targetVersion,
        sourceName: update.sourceName,
        sourceIndex: update.sourceIndex,
        sourceCount: update.sourceCount,
        bytesPerSecond: update.bytesPerSecond,
        current: update.current,
        total: update.total,
      })
  }

  /**
   * development 模式：跳过全部安装步骤，直接起后端。
   *
   * 开发检出自带 `.venv`，Runtime 的 development 模式只监督这份源码，既不创建也不更新它。
   * 唯一要准备的是 Runtime 自己的 uv（`backend supervise` 不下载它），这一步由
   * `backendService` 在 supervise 之前以 `environment ensure` 完成，不占用界面上的段。
   */
  private async initializeViaDevelopmentRuntime(
    onProgress?: InitializationProgressCallback,
    startBackend: boolean = true
  ): Promise<InitializationResult> {
    logger.info('Runtime development 模式：跳过全部安装步骤')
    const totalStages = startBackend ? 7 : 6
    const completedStages = ['mirror', 'python', 'pip', 'git', 'repository', 'dependency']

    emitDevelopmentSkipProgress(this.forwardRuntimeProgress(onProgress, totalStages))

    if (!startBackend) {
      this.emitComplete(onProgress, totalStages)
      return { success: true, completedStages }
    }

    return this.startBackendStage(onProgress, totalStages, completedStages)
  }

  /**
   * managed 模式：一次 `bootstrap --version <应用自身版本>` 完成环境准备。
   *
   * 目标版本用应用自身版本（Runtime 据此拼 `release/<版本>` 分支名）；更新流程的目标版本
   * 由更新任务另行给出，不走这里。
   */
  private async initializeViaRuntime(
    onProgress?: InitializationProgressCallback,
    startBackend: boolean = true
  ): Promise<InitializationResult> {
    // 覆盖升级时版本对不上会先走这里：在 Runtime 对齐、bootstrap 之前确认安装程序已结束，
    // 否则会在新旧文件混合的目录上同步源码和依赖。
    const blocked = await installBlockMessage()
    if (this.closing) return this.cancelledStartup()
    if (blocked) {
      logger.warn(`覆盖安装未确认结束，取消初始化：${blocked}`)
      return {
        success: false,
        completedStages: [],
        failedStage: 'python',
        error: blocked,
        retryable: false,
      }
    }
    const runtimeService = this.getRuntimeService()
    logger.info('Runtime managed 模式：以 bootstrap 完成全部准备工作')
    const totalStages = startBackend ? 7 : 6
    const completedStages: string[] = []

    const outcome = await runtimeService.bootstrap(
      this.forwardRuntimeProgress(onProgress, totalStages)
    )

    if (!outcome.success) {
      return this.buildRuntimeFailure(outcome, completedStages)
    }

    completedStages.push('mirror', 'python', 'pip', 'git', 'repository', 'dependency')

    if (!startBackend) {
      this.emitComplete(onProgress, totalStages)
      return { success: true, completedStages }
    }

    return this.startBackendStage(onProgress, totalStages, completedStages)
  }

  /** Runtime 链路的后端段：仍由 backendService 起 `backend supervise`。 */
  private async startBackendStage(
    onProgress: InitializationProgressCallback | undefined,
    totalStages: number,
    completedStages: string[]
  ): Promise<InitializationResult> {
    if (this.closing) return this.cancelledStartup()
    onProgress?.({
      stage: 'backend',
      stageIndex: INITIALIZATION_STAGE_INDEX.backend,
      totalStages,
      progress: 0,
      message: '正在启动后端服务...',
      status: 'started',
    })

    const backendResult = await inStartupOperation(() =>
      this.backendService.startBackend({
        onProgress: message =>
          onProgress?.({
            stage: 'backend',
            stageIndex: INITIALIZATION_STAGE_INDEX.backend,
            totalStages,
            progress: 0,
            message,
            status: 'started',
          }),
      })
    )
    if (!backendResult.success) {
      onProgress?.({
        stage: 'backend',
        stageIndex: INITIALIZATION_STAGE_INDEX.backend,
        totalStages,
        progress: 0,
        message: backendResult.error ?? '后端启动失败',
        status: 'failed',
      })
      return {
        success: false,
        error: backendResult.error,
        completedStages,
        failedStage: 'backend',
        code: backendResult.code,
        retryable: backendResult.retryable,
        remediation: backendResult.remediation,
        logs: backendResult.logs,
        runtimeFailure: backendResult.runtimeFailure,
      }
    }

    const status = this.backendService.getStatus()
    onProgress?.({
      stage: 'backend',
      stageIndex: INITIALIZATION_STAGE_INDEX.backend,
      totalStages,
      progress: 100,
      message: `后端服务已启动，PID: ${status.pid}`,
      status: 'completed',
    })
    completedStages.push('backend')

    this.emitComplete(onProgress, totalStages)
    return { success: true, completedStages }
  }

  private emitComplete(
    onProgress: InitializationProgressCallback | undefined,
    totalStages: number
  ): void {
    onProgress?.({
      stage: 'complete',
      stageIndex: totalStages,
      totalStages,
      progress: 100,
      message: '初始化完成',
      status: 'completed',
    })
  }

  /** Runtime 失败转成现有失败形状，额外带上结构化字段供 W9d 使用。 */
  private buildRuntimeFailure(
    outcome: RuntimeStageOutcome,
    completedStages: string[]
  ): InitializationResult {
    return {
      success: false,
      error: outcome.error,
      completedStages,
      failedStage: outcome.failedStage,
      failureOrigin: outcome.failureOrigin,
      networkUnavailable: outcome.networkUnavailable,
      code: outcome.code,
      retryable: outcome.retryable,
      remediation: outcome.remediation,
      logs: outcome.logs,
      logPath: outcome.logPath,
      runtimeFailure: outcome.runtimeFailure,
    }
  }

  /**
   * Runtime 链路下的单步重试。
   *
   * 由各步 IPC handler（`install-python` / `pull-repository` / `install-dependencies` 等）
   * 复用，所有执行均交给 Runtime。
   */
  async retryStageViaRuntime(
    stage: InitializationRunStage,
    onProgress?: InitializationProgressCallback,
    mode: RuntimeRetryMode = 'auto'
  ): Promise<RuntimeStageOutcome> {
    if (this.managedHandoff)
      return {
        success: false,
        code: 'STARTUP_BLOCKED',
        error: '请重试完整启动检查，不能单独修改受管环境。',
        retryable: true,
      }
    const runtimeService = this.getRuntimeService()

    return runtimeService.retryStage(stage, this.forwardRuntimeProgress(onProgress, 7), mode)
  }

  /**
   * 获取后端服务实例（用于外部访问）
   */
  getBackendService(): BackendService {
    this.assertBackendOwnership()
    return this.backendService
  }

  private assertBackendOwnership(): void {
    if (!this.ownsBackend) throw new Error('当前仅连接外部后端，请在其终端中管理后端。')
  }
}
