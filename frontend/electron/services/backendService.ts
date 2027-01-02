import { beginMainFeature } from './featureAnalytics'
import { getFluxdownInstallEnvironment } from './fluxdownInstallService'
import { prepareOnlineHotUpdate, type OnlineHotUpdateResult } from './onlineHotUpdate'
import { processStart } from './updateStaging'
import type { PluginConflictReport } from './runtime/pluginConflictReport'
import { captureScheduledWakeupContext, scheduledWakeupBackendReady } from './scheduledWakeup'
/**
 * 后端服务管理
 * 重构版本 - 只负责后端进程的启动、停止和管理
 * WebSocket连接由前端的useWebSocket模块处理
 */

import * as fs from 'fs'
import { OperationFailure } from './operationHandoffService'
import { handoffFetch } from './handoffFetch'
import { installBlockMessage } from './installGuard'
import { readInstalledRuntimeVersion } from './runtimeBinaryService'
import { compareVersions } from './updateVersion'
import { app } from 'electron'
import { upgradeBackupToken } from '../ipc/upgradeBackupHandlers'
import { getBackendOwnership, isDevelopmentEnvironment, resolveHttpPort } from './instanceConfig'
import { desktopSessionControlToken, getDesktopSessionChildId } from './desktopSessionControl'
import type { DesktopSessionQuitPolicy } from './desktopSessionProtocol'
import {
  abortApplicationExit,
  claimApplicationExit,
  prepareApplicationExit,
  readPendingApplicationExit,
  type ApplicationExitReceipt,
  type ApplicationExitReason,
  type AutomaticApplicationExit,
  type OwnedAutomaticApplicationExit,
} from './applicationExit'

import {
  RUNTIME_CLIENT_ERROR_DEFINITIONS,
  RUNTIME_EXIT_CODES,
  RuntimeClient,
  RuntimeRemediation,
  RuntimeRunResult,
  RuntimeLogEvent,
  RuntimeSuperviseHandle,
  RuntimeLaunchConfig,
  createRuntimeClient,
  formatStartupLogs,
  isRuntimeClientError,
  readRuntimeBaseUrl,
  resolveRuntimeLaunchConfig,
} from './runtime'
import { resolveRuntimeTargetVersion, toRuntimeVersion } from './runtimeInitializationService'
import { RuntimeLifecycleLog } from './runtimeLifecycleLog'

import { getLogger } from './logger'
import { observeMainOperation, recordMainCount, recordMainDuration } from './sentry'
import { analyticsService, refreshAnalyticsPreference } from './analyticsService'
import { analyticsDuration } from './analyticsPolicy'
import type { AnalyticsRuntimeMode } from '../../src/core/telemetry/analyticsTypes'
import { runtimeFailureContext, type StartupFailureContext } from './startupRecovery'
import {
  HEALTH_POLL_INTERVAL_MS,
  readStartupHealth,
  StartupHealthTimeout,
  waitForHealthPoll,
  type StartupHealth,
} from './startupHealth'
const logger = getLogger('后端服务')

/** 为开发环境常见 `.venv` 故障提供直接可执行的人话提示，其余错误保持原样。 */
export function formatRuntimeStartErrorMessage(
  code: string | undefined,
  details: Record<string, unknown> | undefined,
  fallback: string
): string {
  if (
    code === 'ENVIRONMENT_BROKEN' &&
    details?.mode === 'development' &&
    details?.field === '.venv'
  ) {
    if (details.reason === 'missing') {
      return '开发虚拟环境 .venv 不存在。请在仓库根目录运行 uv sync --locked 创建后再启动。'
    }
    if (details.reason === 'reparse_point') {
      return '开发虚拟环境 .venv 不能是符号链接或目录联接。请删除该链接后在仓库根目录运行 uv sync --locked 创建实体目录，或改用分离调试模式（main.py + vp run dev:frontend）。'
    }
  }
  return fallback
}

export function resolveUpgradeBackupVersion(mode: RuntimeLaunchConfig['mode']): string | undefined {
  if (mode !== 'managed' || isDevelopmentEnvironment() || getBackendOwnership() !== 'owned')
    return undefined
  const version = app.getVersion()
  return toRuntimeVersion(version) === resolveRuntimeTargetVersion() ? version : undefined
}

// Runtime 链路等待 state:running 的兜底上限。正常情况下 Runtime 自己的健康超时会先给出
// BACKEND_HEALTH_TIMEOUT，这个上限只防止 Runtime 既不就绪也不给终态时把启动流程挂死。
const RUNTIME_READY_TIMEOUT_MS = 180000
// 插件镜像解析和安装各有超时；这里等待业务终态，不占 Runtime 的核心健康期限。
const BUSINESS_READY_TIMEOUT_MS = 30 * 60 * 1000
// 监督后端统一保留原有 30 秒清理窗口，覆盖旧 off 生产用户迁入 managed 的情况。
const BACKEND_SHUTDOWN_SECONDS = 30
// Runtime cleanupProcess 的首次清树、失败后复核、清理后端事务各有独立的 30 秒预算。
const RUNTIME_CLEANUP_SECONDS = 3 * 30
// 另留 5 秒接收终态。只延长宿主等待，不延后 Runtime 强制终止后端的时点。
const runtimeShutdownTimeoutMs = (seconds = BACKEND_SHUTDOWN_SECONDS) =>
  (seconds + RUNTIME_CLEANUP_SECONDS + 5) * 1000
// 启动阶段每路输出只保留最近这么多行：后端每行 DEBUG 日志都会以 log 事件到达，
// 失败界面也只需要尾部；无上限累积会在长驻监督期间把内存吃光。
const RUNTIME_STARTUP_LOG_LINE_LIMIT = 200
const RUNTIME_STARTUP_LOG_CHAR_LIMIT = 64 * 1024

/** 按行数与字符数保留日志尾部，单条超限时复制截断后的内容。 */
function pushBoundedLine(lines: string[], message: string, limit: number): void {
  const bounded =
    message.length > RUNTIME_STARTUP_LOG_CHAR_LIMIT
      ? Buffer.from(message.slice(-RUNTIME_STARTUP_LOG_CHAR_LIMIT), 'utf8').toString('utf8')
      : message
  for (const line of bounded.split(/\r?\n/).slice(-limit)) {
    lines.push(line)
    let size = lines.reduce((total, item) => total + item.length + 1, -1)
    while (lines.length > limit || (size > RUNTIME_STARTUP_LOG_CHAR_LIMIT && lines.length > 1)) {
      size -= lines.shift()!.length + 1
    }
  }
}

// ==================== 类型定义 ====================

export interface BackendStatus {
  currentCommit?: string
  isRunning: boolean
  pid?: number
  startTime?: Date
  error?: string
  /**
   * 本次生命周期是否走 Runtime 监督链路。渲染进程据此决定关闭方式：Runtime 链路下
   * 后端只能由 Electron 经 Runtime stdin shutdown 停止，渲染进程不得自己 POST /close。
   */
  runtimeSupervised: boolean
}

export interface BackendStartOptions {
  expectedCommit?: string
  timeout?: number // 启动超时时间（毫秒）
  onProgress?: (message: string) => void
  /** 启动交接使用的业务原因。 */
  startReason?: 'normal' | 'restart' | 'update_restart'
  /** 定时任务恢复基准时间。 */
  timedResumeFrom?: string
}

export interface BackendStartResult {
  success: boolean
  businessFailure?: StartupHealth['businessFailure']
  error?: string
  logs?: string
  /** Runtime 链路的结构化结果码，供界面决定重试或修复。 */
  code?: string
  retryable?: boolean
  remediation?: RuntimeRemediation[]
  /** 调用侧失败保留命令与真实退出证据，供桌面启动编排决定是否恢复。 */
  runtimeFailure?: StartupFailureContext
}

/** 渲染进程实际使用的后端地址。 */
interface BackendApiEndpoints {
  local: string
  websocket: string
}

/** 由 Runtime 下发的 baseUrl 派生 WebSocket 根地址，不自行假定端口。 */
function deriveWebsocketEndpoint(baseUrl: string): string {
  const url = new URL(baseUrl)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString().replace(/\/$/, '')
}

export interface BackendStopResult {
  success: boolean
  termination?: 'forced' | 'failed' | 'unknown'
  processExited?: boolean
  error?: string
}

interface RuntimeBackendUpdateCheck {
  updateAvailable: boolean
  precheckError?: string
  /** 目标提交改变了 SDK，只能整包升级。 */
  requiresFullUpgrade?: boolean
  /** 候选已备好；包版本有变化，下次启动换入前需用户确认方案。 */
  confirmAtStartup?: boolean
  /** 热更求解无解或查询未完成时的结构化冲突明细。 */
  conflictReport?: PluginConflictReport
  staged?: boolean
  currentCommit?: string
  remoteCommit?: string
  commitMessage?: string
  error?: string
}

function hasRuntimeControlId(details: Record<string, unknown>): boolean {
  return 'controlCommandId' in details || 'commandId' in details
}

interface ManagedBackendObservation {
  operationId?: string
  pid?: number
  restartingFromPid?: number
  observedLaunch: boolean
}

export type BackendStatusCallback = (status: BackendStatus) => void

// ==================== 后端服务管理类 ====================

export class BackendService {
  private startTime: Date | null = null
  private statusCallback: BackendStatusCallback | null = null
  // 进程变更统一进入同一串行队列；同类重复调用共享在途 Promise。
  // restart 在一个队列单元内直接调用内部 stop/start，避免公共方法二次入队造成自锁。
  private operationTail: Promise<void> = Promise.resolve()
  private startFlight: Promise<BackendStartResult> | null = null
  private uncleanStop?: BackendStopResult
  private stopFlight: Promise<BackendStopResult> | null = null
  private restartFlight: Promise<BackendStartResult> | null = null
  private stopRequested = false
  private applicationExitFlight: {
    reason: ApplicationExitReason
    automatic?: OwnedAutomaticApplicationExit
    sessionPolicy: DesktopSessionQuitPolicy
    allowUncleanExit: boolean
    operation: Promise<BackendStopResult>
  } | null = null
  private applicationExitStopped = false
  private backendWasReady = false
  private preparedBackendStopped = false
  // 本次监督进程的句柄与就绪地址。
  private runtimeHandle: RuntimeSuperviseHandle | null = null
  private runtimeGeneration: symbol | null = null
  private latestSuperviseAttempt?: symbol
  private superviseLogSequence = 0
  private previewOwnerExited?: () => void
  waitForBackupOnQuit?: () => Promise<boolean>
  private reapedBackendAttempt?: symbol
  private localWindowExit = false
  private automaticExitCancellation?: AbortController
  private automaticExitObserver?: (request: OwnedAutomaticApplicationExit) => Promise<boolean>
  private managedBackend?: ManagedBackendObservation
  private activationPending: false | 'normal' | 'handoff' = false
  // 后端明确报告业务初始化失败时保留首条结果，避免重复重试时再去等放行确认超时把真因盖住。
  private lastBusinessFailure: BackendStartResult | null = null
  private runtimeCommit?: string
  private runtimeBaseUrl: string | null = null
  private startingRuntimeHandle: RuntimeSuperviseHandle | null = null
  private startingRuntimeStop: Promise<BackendStopResult> | null = null
  private startupReadinessAbort: AbortController | null = null
  private startupHealthAbort: AbortController | null = null
  private runtimeStopping = false
  private runtimeUpdateAbort: AbortController | null = null
  private runtimeUpdateFlight: Promise<RuntimeBackendUpdateCheck> | null = null
  private runtimeUpdateReady: RuntimeBackendUpdateCheck | null = null
  private runtimeUpdateRejected: RuntimeBackendUpdateCheck | null = null
  private readonly runtimeClients = new Set<RuntimeClient>()
  private readonly runtimeLifecycle: RuntimeLifecycleLog

  private analyticsRuntimeMode: AnalyticsRuntimeMode = 'unknown'
  constructor(private readonly appRoot: string) {
    this.runtimeLifecycle = new RuntimeLifecycleLog(appRoot)
  }

  private get applicationClosing(): boolean {
    return (
      this.localWindowExit || this.applicationExitStopped || this.applicationExitFlight !== null
    )
  }

  private get backendExitConfirmed(): boolean {
    return (
      this.reapedBackendAttempt !== undefined &&
      this.reapedBackendAttempt === this.latestSuperviseAttempt
    )
  }

  /** 默认须已确认后端退出。监督器丢失时，仅供用户确认后关闭本地窗口。 */
  localWindowExitProof(allowUnknown = false): symbol | undefined {
    if (
      (isDevelopmentEnvironment() && !this.backendExitConfirmed) ||
      getBackendOwnership() !== 'owned' ||
      this.applicationClosing ||
      this.preparedBackendStopped ||
      this.runtimeHandle ||
      this.startingRuntimeHandle ||
      this.startFlight ||
      this.restartFlight ||
      this.stopFlight ||
      this.runtimeUpdateFlight ||
      [...this.runtimeClients].some(client => client.hasActiveSessions) ||
      (!this.backendExitConfirmed && !(allowUnknown && this.uncleanStop?.processExited))
    )
      return undefined
    return this.latestSuperviseAttempt
  }

  reserveLocalWindowExit(proof: symbol): boolean {
    if (this.localWindowExitProof(true) !== proof) return false
    this.localWindowExit = true
    this.runtimeStopping = true
    return true
  }

  /** 安装器尚未交接就失败，才允许本应用重新拉起旧后端。 */
  resumeAfterApplicationExit(): void {
    if (this.applicationExitFlight || !this.applicationExitStopped) return
    this.applicationExitStopped = false
    this.runtimeStopping = false
  }

  private enqueueOperation<T>(operation: () => Promise<T>): Promise<T> {
    const result = this.operationTail.then(operation, operation)
    this.operationTail = result.then(
      () => undefined,
      () => undefined
    )
    return result
  }

  /**
   * 启动后端服务
   * 注意：只负责启动后端进程，不处理WebSocket连接
   * WebSocket连接应该由前端的useWebSocket模块处理
   */
  startBackend(options?: BackendStartOptions): Promise<BackendStartResult> {
    if (this.startFlight) return this.startFlight
    const operation = this.enqueueOperation(() => this.startBackendInternal(options))
    this.startFlight = operation
    void operation.then(
      () => {
        if (this.startFlight === operation) this.startFlight = null
      },
      () => {
        if (this.startFlight === operation) this.startFlight = null
      }
    )
    return operation
  }

  private async shutdownForHandoff(
    handle: RuntimeSuperviseHandle,
    {
      rejectForced = true,
      shutdownTimeoutSeconds,
    }: { rejectForced?: boolean; shutdownTimeoutSeconds?: number } = {}
  ) {
    if (!handle.capabilities.includes('stdin.shutdown')) throw new Error('Runtime 不支持受控关闭')
    const started = performance.now()
    this.runtimeLifecycle.record('shutdown_requested', { runtimePid: handle.pid, rejectForced })
    let stopped: RuntimeRunResult
    try {
      const seconds = handle.capabilities.includes('stdin.shutdown.timeout')
        ? shutdownTimeoutSeconds
        : undefined
      stopped = await handle.shutdown({
        timeoutMs: runtimeShutdownTimeoutMs(seconds),
        shutdownTimeoutSeconds: seconds,
      })
    } catch (error) {
      if (this.hasRuntimeProcessExited(error)) {
        this.clearRuntimeState(handle)
        this.uncleanStop = {
          success: false,
          processExited: true,
          termination: 'unknown',
          error: '未能确认后端正常退出和数据落盘',
        }
      }
      throw error
    }
    const forced = stopped.warnings.find(warning => warning.code === 'BACKEND_FORCE_TERMINATED')
    const confirmedResult =
      stopped.success && stopped.exitCode === 0 && !stopped.protocolErrors.length
    this.runtimeLifecycle.record('shutdown_result', {
      runtimePid: handle.pid,
      confirmedResult,
      exitCode: stopped.exitCode,
      protocolErrors: stopped.protocolErrors.length,
      forced: Boolean(forced),
      elapsedMs: Math.round(performance.now() - started),
    })
    this.clearRuntimeState(handle)
    if (!confirmedResult || (rejectForced && forced)) {
      const error = forced?.message || stopped.result.message || 'Runtime 未确认后端正常退出'
      this.uncleanStop = {
        success: false,
        processExited: true,
        termination: forced ? 'forced' : 'failed',
        error,
      }
      throw new OperationFailure(
        forced?.code ?? stopped.code,
        'backend.shutdown',
        forced ? false : stopped.result.retryable,
        error
      )
    }
    this.uncleanStop = undefined
    return { success: true }
  }

  /** T08 primitives for the caller that owns the operation record. */
  requestHandoffControl(
    endpoint:
      | 'change-drain'
      | 'change-drain/begin'
      | 'change-drain/abort'
      | 'change-drain/prepare-update-exit'
      | 'change-drain/lifecycle'
      | 'change-drain/backup',
    body?: object,
    signal?: AbortSignal
  ) {
    if (!this.runtimeHandle || !this.runtimeBaseUrl) throw new Error('无法确认受监督后端的地址')
    const url = new URL('/api/core/' + endpoint, this.runtimeBaseUrl)
    if (url.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))
      throw new Error('受控后端地址不是本机')
    // 分身可能逐个注销；只延长撤销回执预算，不把超过普通请求的 30 秒误报成取消失败。
    const longRunning = endpoint === 'change-drain/backup' || endpoint === 'change-drain/lifecycle'
    const timeout = AbortSignal.timeout(
      longRunning ? 30 * 60_000 : endpoint === 'change-drain/abort' ? 5 * 60_000 : 30_000
    )
    return handoffFetch(
      url,
      {
        method: endpoint === 'change-drain' ? 'GET' : 'POST',
        redirect: 'error',
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
        headers: {
          'Content-Type': 'application/json',
          'X-Mas-Desktop-Session': desktopSessionControlToken,
        },
        body: JSON.stringify(body),
      },
      longRunning
    )
  }

  stopForHandoff() {
    return this.enqueueOperation(async () => {
      const handle = this.runtimeHandle
      const endpoint = this.runtimeBaseUrl
      if (!handle) throw new Error('缺少后端监督句柄')
      if (!endpoint) throw new Error('无法核验当前后端地址，请重试')
      // 交接失败只停止当前候选后端，预检成功不代表整台应用已经退出。
      return this.shutdownPreparedRuntime(handle, endpoint, 'normal')
    })
  }

  get upgradeBackendPid() {
    const pid = this.managedBackend?.pid
    if (
      !this.runtimeHandle?.capabilities.includes('stdin.shutdown') ||
      !pid ||
      this.managedBackend?.operationId !== this.runtimeHandle.hello.operationId
    )
      throw new Error('无法确认受监督的后端进程，不能交接升级')
    return pid
  }

  /** 在同一个串行单元内锁存更新退出原因，并等待原监督句柄的成功终态。 */
  stopForUpgrade(pid: number, leaseId: string, options?: { shutdownTimeoutSeconds: number }) {
    return this.enqueueOperation(async () => {
      const handle = this.runtimeHandle
      if (!handle || this.upgradeBackendPid !== pid || this.stopRequested)
        throw new Error('升级期间后端已变化，请重新检查')
      const response = await this.requestHandoffControl('change-drain/prepare-update-exit', {
        leaseId,
      })
      const result = await response.json().catch(() => undefined)
      if (response.status === 409)
        throw new OperationFailure(
          'CLOSE_REFUSED',
          'close',
          true,
          '后端拒绝更新退出，请重新预检',
          ['change_in_progress', 'change_not_drained'].includes(result?.detail?.reason)
        )
      if (
        !response.ok ||
        result?.code !== 200 ||
        result.status !== 'success' ||
        this.runtimeHandle !== handle ||
        this.upgradeBackendPid !== pid
      )
        throw new Error('未能确认本轮后端接受更新退出，未运行安装程序')
      await this.shutdownForHandoff(handle, options)
      this.preparedBackendStopped = true
      this.uncleanStop = undefined
    })
  }

  startForHandoff(
    env: NodeJS.ProcessEnv,
    useManagedSource: boolean,
    options?: BackendStartOptions
  ) {
    return this.enqueueOperation(async () => {
      const config = resolveRuntimeLaunchConfig(this.appRoot)
      const launch = useManagedSource
        ? { ...config, mode: 'managed' as const, repo: undefined, reuseManagedEnvironment: false }
        : config
      return this.observeBackendStart(() => this.startBackendViaRuntime(launch, options, env))
    })
  }

  activateAfterHandoff() {
    return this.enqueueOperation(async () => {
      if (this.activationPending !== 'handoff' || !this.runtimeHandle)
        throw new Error('没有等待结算放行的后端')
      const handle = this.runtimeHandle
      try {
        await this.confirmAutomaticWork(handle, 'activate')
      } catch (error) {
        if (
          this.runtimeHandle !== handle ||
          this.runtimeStopping ||
          !handle.capabilities.includes('stdin.status')
        )
          throw error
        // 只重查原监督实例。确认仍在等待时，status 路径才会再发送一次放行。
        await this.confirmAutomaticWork(handle, 'status')
      }
      this.activationPending = false
      scheduledWakeupBackendReady()
    })
  }

  private async startBackendInternal(options?: BackendStartOptions): Promise<BackendStartResult> {
    if (this.applicationExitFlight) return { success: false, error: '正在关闭后端，取消启动' }
    if (this.runtimeHandle) {
      if (this.activationPending === 'handoff') {
        return this.activationUnconfirmed('受管操作等待结算确认，暂不可放行自动业务')
      }
      if (this.activationPending === 'normal') {
        if (this.lastBusinessFailure) return this.lastBusinessFailure
        try {
          await this.confirmAutomaticWork(this.runtimeHandle, 'status')
          this.activationPending = false
          this.lastBusinessFailure = null
          scheduledWakeupBackendReady()
          return { success: true }
        } catch (error) {
          return this.activationUnconfirmed(error instanceof Error ? error.message : String(error))
        }
      }
      logger.info('Runtime 已在监督后端，跳过重复启动')
      return { success: true }
    }
    if (
      this.startingRuntimeHandle ||
      [...this.runtimeClients].some(client => client.hasActiveSessions)
    ) {
      return {
        success: false,
        code: 'RUNTIME_EXITED_UNEXPECTEDLY',
        retryable: false,
        remediation: ['open-log'],
        error: '无法确认上一次 Runtime 进程已退出，请先停止后端后重试。',
      }
    }
    return this.observeBackendStart(() => this.startBackendProcess(options))
  }

  private observeBackendStart(start: () => Promise<BackendStartResult>) {
    const startedAt = performance.now()
    refreshAnalyticsPreference()
    const context = analyticsService.getContext()
    this.analyticsRuntimeMode = 'unknown'
    const record = (success: boolean) => {
      refreshAnalyticsPreference()
      analyticsService.recordMainEvent(context, {
        name: 'backend_start_finished',
        props: {
          outcome: success ? 'success' : 'failure',
          runtime_mode: this.analyticsRuntimeMode,
          duration_bucket: analyticsDuration(performance.now() - startedAt),
        },
      })
    }

    return observeMainOperation(
      'AUTO-MAS backend startup',
      'auto_mas.backend.start',
      { component: 'electron-main' },
      async () => {
        let result: BackendStartResult
        try {
          result = await start()
        } catch (error) {
          record(false)
          throw error
        }
        record(result.success)
        const attributes = {
          component: 'electron-main',
          outcome: result.success ? 'success' : 'failure',
        }

        recordMainCount('auto_mas.backend.starts', attributes)
        recordMainDuration(
          'auto_mas.backend.startup.duration',
          performance.now() - startedAt,
          attributes
        )
        logger.info(
          `[启动计时] 桌面/Runtime 与后端启动${result.success ? '完成' : '失败'}，阶段 ${(performance.now() - startedAt).toFixed(1)} ms`
        )
        return result
      }
    )
  }
  private async startBackendProcess(options?: BackendStartOptions): Promise<BackendStartResult> {
    const launchConfig = resolveRuntimeLaunchConfig(this.appRoot)
    this.analyticsRuntimeMode = launchConfig.mode
    return this.startBackendViaRuntime(launchConfig, options)
  }

  // ==================== Runtime 监督链路 ====================

  /**
   * 经 `auto-mas-runtime.exe backend supervise` 启动后端。
   *
   * Runtime 负责后端身份与进程生命周期：
   * 1. 不注入 `AUTO_MAS_DEV` / `AUTO_MAS_HTTP_PORT`：受监督后端的端口与身份由 Runtime 注入的
   *    `AUTO_MAS_SUPERVISED` 一组变量决定，这里再注入只会互相打架。`AUTO_MAS_ENV`
   *    与遥测开关由 `createRuntimeClient` 按应用环境统一注入（见 runtimeEnv.ts），
   *    不改变监督器的端口与退出契约；
   * 2. 就绪以 `state:running` 事件为准，而不是解析 stdout 里的 `Uvicorn running`；
   * 3. 后端地址取事件里的 `details.baseUrl`，不按 `resolveHttpPort()` 自行拼装。
   *
   * `development` 模式在 supervise 之前先跑一次 `environment ensure`：`backend supervise` 本身
   * 不下载 uv，Runtime 根目录没种过 uv 时会直接以 `UV_EXEC_FAILED` 失败。managed 每次启动
   * 先 bootstrap，消费已暂存的同分支更新，并在新进程启动前同步依赖。
   */
  private async startBackendViaRuntime(
    config: RuntimeLaunchConfig,
    options?: BackendStartOptions,
    operationEnv?: NodeJS.ProcessEnv
  ): Promise<BackendStartResult> {
    if (this.stopFlight || this.stopRequested || this.applicationClosing) {
      return { success: false, error: '正在关闭后端，取消启动' }
    }
    if (config.mode !== 'development') {
      // 覆盖安装没确认结束时，任何 managed 启动（含带 operationEnv 的交接启动）都不准备环境、
      // 不起 Runtime。完整初始化入口另有同一检查。
      const blocked = await installBlockMessage()
      // 检查期间尚无 Runtime 客户端可取消。退出请求优先于晚到的检查结果。
      if (this.stopFlight || this.stopRequested || this.applicationClosing) {
        return { success: false, error: '正在关闭后端，取消启动' }
      }
      if (blocked) {
        logger.warn(`覆盖安装未确认结束，取消启动后端：${blocked}`)
        return { success: false, error: blocked, retryable: false }
      }
    }

    this.runtimeStopping = false

    const runtimePath = config.runtimePath
    if (!runtimePath) {
      // 缺失时显式失败，不能启动安装根目录残留的旧后端。
      const definition = RUNTIME_CLIENT_ERROR_DEFINITIONS.RUNTIME_NOT_FOUND
      let message = `找不到 Runtime 可执行文件，无法以 ${config.mode} 模式启动后端`
      if (!isDevelopmentEnvironment()) {
        message += '，请重新安装完整程序。'
      } else if (config.mode === 'development' && !config.reuseManagedEnvironment) {
        message +=
          '，请设置 AUTO_MAS_RUNTIME_EXE 指向 Runtime，并先运行 uv sync --locked 准备 .venv'
      }
      logger.error(message)
      return {
        success: false,
        error: message,
        code: definition.code,
        retryable: definition.retryable,
        remediation: [...definition.remediation],
      }
    }

    const port = resolveHttpPort()
    if (port < 1024) {
      return {
        success: false,
        error:
          'Runtime 要求 AUTO_MAS_HTTP_PORT 为 1024–65535；' +
          '请改用此范围内的端口，低端口调试请独立运行后端与 yarn web。',
        code: 'INVALID_ARGUMENT',
        retryable: true,
        remediation: ['retry', 'open-log'],
      }
    }

    logger.info(
      `经 Runtime 启动后端 - 模式: ${config.mode}, Runtime: ${runtimePath}, ` +
        `Runtime 根目录: ${config.appRoot}${config.repo ? `, 源码目录: ${config.repo}` : ''}`
    )

    // 遥测开关（AUTO_MAS_TELEMETRY）与应用环境（AUTO_MAS_ENV）由 createRuntimeClient 统一注入，
    // 见 runtimeEnv.ts；配置从用户数据根 dataRoot 读，development 模式下它不是 --app-root。
    const wakeup = captureScheduledWakeupContext()
    const client = createRuntimeClient({
      runtimePath,
      appRoot: config.appRoot,
      dataRoot: config.dataRoot,
      env: {
        // 启动原因与补跑基准走环境变量而不是 supervise 参数：旧版 Runtime 不认新参数会直接
        // 解析失败，环境变量则原样继承给后端；新版 Runtime 读取后只在首次启动注入。
        AUTO_MAS_START_REASON: options?.startReason,
        // 补跑基准只来自更新前封口记下的游标；系统休眠恢复时刻另走 AUTO_MAS_SYSTEM_RESUME。
        AUTO_MAS_TIMED_RESUME_FROM: options?.timedResumeFrom,
        ...operationEnv,
        AUTO_MAS_RUNTIME_DEFER_BUSINESS_START: '1',
        AUTO_MAS_UPGRADE_BACKUP_TOKEN: upgradeBackupToken,
        AUTO_MAS_DESKTOP_VERSION: resolveUpgradeBackupVersion(config.mode),
        ...getFluxdownInstallEnvironment(),
        AUTO_MAS_DESKTOP_CONTROL_TOKEN: desktopSessionControlToken,
        AUTO_MAS_DESKTOP_PARENT_CHILD_SESSION: getDesktopSessionChildId()?.toString(),
        AUTO_MAS_SCHEDULED_WAKEUP: wakeup.scheduledWakeup ? '1' : undefined,
        // resume 先于第二实例事件，是否有待运行定时由后端配置判定。
        AUTO_MAS_SYSTEM_RESUME: wakeup.resumedAt,
      },
    })

    if (
      config.mode !== 'development' &&
      (operationEnv?.AUTO_MAS_START_REASON === 'update_restart' ||
        options?.startReason === 'update_restart' ||
        operationEnv?.AUTO_MAS_TIMED_RESUME_FROM ||
        options?.timedResumeFrom)
    ) {
      // 自更新、离线复用或路径覆盖时，只认实际执行的 Runtime。
      const version = await readInstalledRuntimeVersion(runtimePath, config.appRoot)
      if (!version || compareVersions(version, 'v0.1.32') < 0) {
        return {
          success: false,
          error: '当前 Runtime 无法安全接管更新，请安装与此版本配套的完整安装包后重试',
          retryable: false,
        }
      }
    }

    if (config.mode === 'development') {
      if (!operationEnv && !config.reuseManagedEnvironment) {
        const failure = await this.ensureDevelopmentRuntimeEnvironment(client, config)
        if (failure) return failure
      }
    } else if (!operationEnv) {
      const stdoutLines: string[] = []
      const stderrLines: string[] = []
      const otherLines: string[] = []
      const captureLog = (event: RuntimeLogEvent) => {
        const lines =
          event.stream === 'stdout'
            ? stdoutLines
            : event.stream === 'stderr'
              ? stderrLines
              : otherLines
        pushBoundedLine(lines, event.message, RUNTIME_STARTUP_LOG_LINE_LIMIT)
      }
      try {
        const current = await this.runRuntimePreparation(client, ['workspace', 'check'], captureLog)
        if (!current.success)
          return this.buildRuntimeStartFailure(current, stdoutLines, stderrLines, otherLines)
        stdoutLines.length = 0
        stderrLines.length = 0
        otherLines.length = 0
        const details = current.result.details
        const currentVersion =
          details.healthy === true && typeof details.version === 'string'
            ? details.version
            : undefined
        const version = resolveRuntimeTargetVersion(currentVersion)
        const prepared = await this.runRuntimePreparation(
          client,
          ['bootstrap', '--version', version, '--if-needed'],
          captureLog
        )
        if (!prepared.success)
          return this.buildRuntimeStartFailure(prepared, stdoutLines, stderrLines, otherLines)
        this.runtimeUpdateReady = null
        // 日常启动不检查、不更新 Runtime：版本对齐只发生在完整初始化链路（第 0 步）里，
        // 这条路只把现有 exe 拿来监督后端。exe 被杀软还原、上次替换半途而废等情形由定位
        // exe 的 `resolveRuntimeExecutable()` / `recoverRuntimeBackup()` 在本函数开头处理。
      } catch (error) {
        return this.buildRuntimeStartFailure(error, stdoutLines, stderrLines, otherLines)
      }
    }
    if (this.runtimeStopping) {
      return { success: false, error: '正在关闭后端，取消启动' }
    }

    // 后端 stdout / stderr 由 Runtime 逐行包装成 log 事件转发，这里按流分开累积，
    // 失败时组装成现有失败界面直接展示的整块文本。
    const stdoutLines: string[] = []
    const stderrLines: string[] = []
    let resolveReady: (baseUrl: string, deferred: boolean) => void = () => undefined
    let readyReported = false
    const ready = new Promise<{ baseUrl: string; deferred: boolean }>(resolve => {
      resolveReady = (baseUrl, deferred) => resolve({ baseUrl, deferred })
    })
    const child: ManagedBackendObservation = { observedLaunch: false }
    const diagnosticAttempt = ++this.superviseLogSequence

    let handle: RuntimeSuperviseHandle
    const superviseStartedAt = performance.now()
    const generation = Symbol()
    const previousProof =
      this.latestSuperviseAttempt === this.reapedBackendAttempt
        ? this.reapedBackendAttempt
        : undefined
    this.latestSuperviseAttempt = generation
    this.reapedBackendAttempt = undefined
    this.uncleanStop = undefined
    try {
      // 握手前尚无 supervise 句柄，退出仍须回收到这个客户端持有的进程。
      this.runtimeClients.add(client)
      handle = await client.supervise({
        mode: config.mode,
        repo: config.repo,
        reuseManagedEnvironment:
          config.mode === 'development' && operationEnv ? true : config.reuseManagedEnvironment,
        // 端口按应用环境隔离，不随 Runtime 托管模式改变；端点仍采纳 running 事件。
        port,
        shutdownTimeoutSeconds: BACKEND_SHUTDOWN_SECONDS,
        onLog: event => {
          const lines = event.stream === 'stderr' ? stderrLines : stdoutLines
          pushBoundedLine(lines, event.message, RUNTIME_STARTUP_LOG_LINE_LIMIT)
        },
        onState: event => {
          const running = event.stage === 'backend.run' && event.status === 'running'
          const restarting = event.stage === 'backend.restart' && event.status === 'restarting'
          const starting = event.stage === 'backend.spawn' && event.status === 'starting_backend'
          // 状态命令的回复是快照，不能把已退场的旧 PID 写回正在重拉的子进程。
          if (!hasRuntimeControlId(event.details)) {
            if (restarting || starting || running) {
              const { pid } = event.details
              // 首帧可能在 supervise 握手返回前到达；收口时再与该句柄的 hello 核对。
              if (!child.observedLaunch) child.operationId = event.operationId
              else if (child.operationId !== event.operationId) child.operationId = undefined
              child.observedLaunch = true
              child.restartingFromPid =
                restarting && Object.keys(event.details).length === 0 ? child.pid : undefined
              if (
                child.restartingFromPid !== undefined &&
                this.runtimeGeneration === generation &&
                this.runtimeHandle?.hello.operationId === event.operationId &&
                this.runtimeHandle.hello.runtimeVersion &&
                compareVersions(this.runtimeHandle.hello.runtimeVersion, 'v0.1.31') >= 0
              ) {
                // Runtime >= 0.1.31 emits spontaneous restarting only after reaping its old child.
                this.previewOwnerExited?.()
              }
              child.pid =
                running && typeof pid === 'number' && Number.isSafeInteger(pid) && pid > 0
                  ? pid
                  : undefined
              this.runtimeLifecycle.record('backend_state', {
                attempt: diagnosticAttempt,
                state: restarting ? 'restarting' : starting ? 'starting' : 'running',
                managedRootPid: child.pid,
                previousManagedRootPid: child.restartingFromPid,
                activationPending: running && event.details.startupActivation === 'pending',
              })
            }
          } else if (
            child.restartingFromPid !== undefined &&
            event.operationId === child.operationId &&
            (restarting || running) &&
            'pid' in event.details
          ) {
            // 重启中的快照只在新进程已创建后才带 PID；它不能证明旧进程之外无新进程。
            child.restartingFromPid = undefined
          }
          // 就绪地址只采纳第一次合法 running；同一监督器后续报告的 PID 仍用于退出核验。
          if (!running || readyReported) return
          const baseUrl = readRuntimeBaseUrl(event.details)
          if (!baseUrl) {
            logger.warn('Runtime 报告 backend.run running 但未携带 baseUrl，忽略该事件')
            return
          }
          readyReported = true
          logger.info(
            `[启动计时] 桌面/Runtime 报告后端就绪，阶段 ${(performance.now() - superviseStartedAt).toFixed(1)} ms`
          )
          resolveReady(baseUrl, event.details.startupActivation === 'pending')
        },
      })
      this.runtimeLifecycle.record('supervise_connected', {
        attempt: diagnosticAttempt,
        runtimePid: handle.pid,
        elapsedMs: Math.round(performance.now() - superviseStartedAt),
      })
      logger.info(
        `[启动计时] 桌面/Runtime 监督握手，阶段 ${(performance.now() - superviseStartedAt).toFixed(1)} ms`
      )
    } catch (error) {
      this.runtimeLifecycle.record('supervise_failed', {
        attempt: diagnosticAttempt,
        sawBackendLaunch: child.observedLaunch,
        elapsedMs: Math.round(performance.now() - superviseStartedAt),
      })
      // RUNTIME_NOT_FOUND 来自本地可执行文件不存在或 spawn 的 ENOENT；
      // 其他握手错误不证明没有启动后端。
      if (
        !child.observedLaunch &&
        !client.hasActiveSessions &&
        isRuntimeClientError(error) &&
        error.code === 'RUNTIME_NOT_FOUND'
      )
        this.restoreEarlierLocalExitProof(generation, previousProof)
      return this.buildRuntimeStartFailure(error, stdoutLines, stderrLines)
    } finally {
      if (!client.hasActiveSessions) this.runtimeClients.delete(client)
    }
    this.observeManagedBackendExit(
      handle,
      generation,
      child,
      config.mode === 'managed',
      previousProof
    )

    // supervise 独立于一次性准备命令：即使仍在等待就绪，也只能通过 shutdown 请求收尾。
    const releaseStartup = () => {
      if (this.startingRuntimeHandle === handle) this.startingRuntimeHandle = null
    }
    const cancelledStartup = (stopped: BackendStopResult) =>
      this.buildRuntimeStartFailure(
        stopped.error ?? '正在关闭后端，取消启动',
        stdoutLines,
        stderrLines
      )
    this.startingRuntimeHandle = handle
    void handle.closed.then(releaseStartup)
    if (this.runtimeStopping) {
      this.startingRuntimeStop ??= this.stopBackendViaRuntime(handle)
      return cancelledStartup(await this.startingRuntimeStop)
    }

    const timeoutMs = options?.timeout || RUNTIME_READY_TIMEOUT_MS
    let timer: NodeJS.Timeout | undefined
    const timedOut = new Promise<'timeout'>(resolve => {
      timer = setTimeout(() => resolve('timeout'), timeoutMs)
      timer.unref?.()
    })
    const ended = handle.completion.then(
      result => ({ result }),
      (error: unknown) => ({ error })
    )

    const readiness = new AbortController()
    this.startupReadinessAbort = readiness
    const cancelled = new Promise<'cancelled'>(resolve => {
      readiness.signal.addEventListener('abort', () => resolve('cancelled'), { once: true })
    })
    let outcome:
      | 'timeout'
      | 'cancelled'
      | { baseUrl: string; deferred: boolean }
      | { result: RuntimeRunResult }
      | { error: unknown }
    try {
      outcome = await Promise.race([ready, ended, timedOut, cancelled])
    } finally {
      if (timer) clearTimeout(timer)
      if (this.startupReadinessAbort === readiness) this.startupReadinessAbort = null
    }
    if (outcome === 'cancelled') {
      this.startingRuntimeStop ??= this.stopBackendViaRuntime(handle)
      return cancelledStartup(await this.startingRuntimeStop)
    }

    if (outcome !== 'timeout' && 'baseUrl' in outcome) {
      const development = isDevelopmentEnvironment()
      const healthCheck = new AbortController()
      this.startupHealthAbort = healthCheck
      void handle.closed.then(() => healthCheck.abort())
      if (this.runtimeStopping) healthCheck.abort()
      let businessFailure: StartupHealth | undefined
      // 版本只提示不拦截：仅开发环境在业务就绪后核对，打包链路仍走下面的硬校验。
      const warnVersion = development
        ? (ready: StartupHealth) => this.warnDevelopmentBackendVersion(ready)
        : undefined
      let health: StartupHealth | undefined
      try {
        // 发行链路确认后端版本（issue #30）。源码开发、显式复用环境，以及安装版接开发者
        // 后端仓库都按开发环境处理：后端自报版本随提交变化，不能拿发行通道的期望值拦截启动。
        if (!development && !config.reuseManagedEnvironment) {
          health = await readStartupHealth(outcome.baseUrl, healthCheck.signal)
          this.assertBackendVersionMatches(health.version)
          if (options?.expectedCommit && health.commit !== options.expectedCommit)
            throw new Error('实际启动的后端提交与本次接管目标不一致')
        }
        if (outcome.deferred) {
          businessFailure = await this.waitForStartupBusiness(
            outcome.baseUrl,
            health,
            healthCheck.signal,
            options,
            warnVersion
          )
        }
        healthCheck.signal.throwIfAborted()
      } catch (error) {
        if (healthCheck.signal.aborted) {
          // 用户取消时共享有时限的关闭结果。只有进程主动退出时才直接取 Runtime 终态。
          if (this.startingRuntimeStop) return cancelledStartup(await this.startingRuntimeStop)
          const stopped = await ended
          return this.buildRuntimeStartFailure(
            'result' in stopped ? stopped.result : stopped.error,
            stdoutLines,
            stderrLines
          )
        }
        if (error instanceof StartupHealthTimeout) {
          const lastFailure = error.cause
          const detail =
            lastFailure instanceof Error ? (lastFailure.cause ?? lastFailure) : lastFailure
          logger.warn(`后端健康检查最后一次请求失败: ${String(detail)}`)
        }
        const stopped = operationEnv
          ? await this.shutdownForHandoff(handle, { rejectForced: false })
          : await this.stopBackendViaRuntime(handle)
        const failure = this.buildRuntimeStartFailure(error, stdoutLines, stderrLines)
        if (error instanceof StartupHealthTimeout) {
          return {
            ...failure,
            code: 'BACKEND_HEALTH_TIMEOUT',
            retryable: stopped.success,
            remediation: stopped.success ? ['retry', 'open-log'] : ['open-log'],
          }
        }
        return failure
      } finally {
        this.startupHealthAbort = null
      }
      releaseStartup()
      if (operationEnv && (!outcome.deferred || businessFailure)) {
        await this.shutdownForHandoff(handle, { rejectForced: false })
        return {
          ...this.buildRuntimeStartFailure(
            businessFailure?.backgroundError ??
              businessFailure?.businessFailure?.message ??
              (businessFailure ? '插件或业务初始化失败' : '后端未确认自动业务延迟放行'),
            stdoutLines,
            stderrLines
          ),
          businessFailure: businessFailure?.businessFailure,
        }
      }
      this.adoptRuntimeHandle(handle, generation, outcome.baseUrl, child)
      this.runtimeCommit = options?.expectedCommit ?? health?.commit
      if (outcome.deferred) {
        this.activationPending = operationEnv ? 'handoff' : 'normal'
        if (operationEnv) {
          // 受管操作需先落盘 completed/ready 或 completed/rolled_back 结算，再放行自动业务。
          logger.info(`受管操作后端业务就绪，等待结算后放行自动业务，Runtime PID: ${handle.pid}`)
          return { success: true }
        }
        try {
          // 后端明确报告业务初始化失败时保留监督句柄和原有诊断入口，并记住首条失败原因。
          if (businessFailure) {
            const message =
              businessFailure.backgroundError ||
              businessFailure.businessFailure?.message ||
              '插件或业务初始化失败'
            logger.error(`无法确认自动业务放行：${message}`)
            const failure = this.activationUnconfirmed(
              message,
              this.formatRuntimeStartupLogs(stdoutLines, stderrLines),
              businessFailure.businessFailure
            )
            this.lastBusinessFailure = failure
            return failure
          }
          await this.confirmAutomaticWork(handle, 'activate')
          this.activationPending = false
          this.lastBusinessFailure = null
        } catch (error) {
          const message = error instanceof Error ? error.message : String(error)
          logger.error(`无法确认自动业务放行：${message}`)
          return this.activationUnconfirmed(
            message,
            this.formatRuntimeStartupLogs(stdoutLines, stderrLines)
          )
        }
      }
      logger.info(`后端服务启动成功，Runtime PID: ${handle.pid}，后端地址: ${outcome.baseUrl}`)
      scheduledWakeupBackendReady()
      return { success: true }
    }

    if (outcome === 'timeout') {
      logger.error(`等待 Runtime 报告后端就绪超过 ${timeoutMs}ms，请求关闭 Runtime`)
      try {
        const settled = await handle.shutdown({ timeoutMs: runtimeShutdownTimeoutMs() })
        return this.buildRuntimeStartFailure(settled, stdoutLines, stderrLines)
      } catch (error) {
        return this.buildRuntimeStartFailure(error, stdoutLines, stderrLines)
      }
    }

    // 就绪前拿到终态或调用侧异常：后端没起来，按失败展示。
    const reason = 'result' in outcome ? outcome.result : outcome.error
    return this.buildRuntimeStartFailure(reason, stdoutLines, stderrLines)
  }

  private async waitForStartupBusiness(
    baseUrl: string,
    health: StartupHealth | undefined,
    signal: AbortSignal,
    options?: BackendStartOptions,
    onReady?: (health: StartupHealth) => void
  ): Promise<StartupHealth | undefined> {
    const deadline = Date.now() + BUSINESS_READY_TIMEOUT_MS
    let previousMessage: string | null = null
    while (Date.now() < deadline) {
      health ??= await readStartupHealth(baseUrl, signal, deadline)
      const status = health.businessStatus ?? health.backgroundStatus
      if (status === 'failed' || status === 'cancelled') return health
      if (status === 'ready') {
        onReady?.(health)
        return
      }
      if (status !== 'starting' && status !== 'running') throw new Error('业务初始化状态无效')
      if (health.businessMessage && health.businessMessage !== previousMessage) {
        logger.info(health.businessMessage)
        options?.onProgress?.(health.businessMessage)
        previousMessage = health.businessMessage
      }
      health = undefined
      await waitForHealthPoll(HEALTH_POLL_INTERVAL_MS, signal)
    }
    throw new Error('等待插件与业务初始化超时')
  }

  /** 确认同一实例；人工重试先查询，pending 时才重发幂等放行。 */
  private async confirmAutomaticWork(
    handle: RuntimeSuperviseHandle,
    command: 'activate' | 'status'
  ): Promise<void> {
    if (this.runtimeStopping) throw new Error('后端正在关闭')
    if (!handle.capabilities.includes('stdin.activate'))
      throw new Error('Runtime 不支持自动业务放行')
    let confirmed: (state: 'pending' | 'active') => void = () => undefined
    const activated = new Promise<'pending' | 'active'>(resolve => {
      confirmed = resolve
    })
    const unsubscribe = handle.onEvent(event => {
      if (event.type === 'state' && event.stage === 'backend.run' && event.status === 'running') {
        const activation = event.details.startupActivation
        if (activation === 'active' || (command === 'status' && activation === 'pending'))
          confirmed(activation)
      }
    })
    let timer: NodeJS.Timeout | undefined
    let queryTimer: NodeJS.Timeout | undefined
    let activation: 'pending' | 'active'
    let outcome = 'send_failed'
    const started = performance.now()
    this.runtimeLifecycle.record('activation_requested', { runtimePid: handle.pid, command })
    try {
      handle.sendControl(command)
      outcome = 'unconfirmed'
      if (command === 'activate')
        queryTimer = setTimeout(() => {
          if (!this.runtimeStopping) handle.status()
        }, 5_000)
      activation = await Promise.race([
        activated,
        handle.closed.then(() => {
          outcome = 'runtime_closed'
          throw new Error('Runtime 在业务放行确认前结束')
        }),
        new Promise<never>((_, reject) => {
          timer = setTimeout(
            () => {
              outcome = 'timeout'
              reject(new Error('自动业务放行确认超时'))
            },
            command === 'activate' ? 10_000 : 5_000
          )
        }),
      ])
      if (this.runtimeStopping || this.runtimeHandle !== handle) {
        outcome = 'owner_changed_or_stopping'
        throw new Error('后端正在关闭')
      }
      outcome = activation
    } finally {
      unsubscribe()
      if (timer) clearTimeout(timer)
      if (queryTimer) clearTimeout(queryTimer)
      this.runtimeLifecycle.record('activation_result', {
        runtimePid: handle.pid,
        command,
        outcome,
        elapsedMs: Math.round(performance.now() - started),
      })
    }
    if (activation === 'pending') await this.confirmAutomaticWork(handle, 'activate')
  }

  private activationUnconfirmed(
    error: string,
    logs?: string,
    businessFailure?: StartupHealth['businessFailure']
  ): BackendStartResult {
    return {
      success: false,
      code: 'BACKEND_ACTIVATION_UNKNOWN',
      retryable: false,
      remediation: ['open-log'],
      error,
      logs,
      ...(businessFailure ? { businessFailure } : {}),
      runtimeFailure: { command: 'backend supervise', activationRequested: true },
    }
  }

  /**
   * `development` 模式 supervise 之前的准备：创建仓外的 Runtime 根目录并种好 uv。
   *
   * Runtime 要求 `--app-root` 已存在，且 `backend supervise` 不下载 uv，所以先跑一次
   * `environment ensure`（幂等：uv 已在时只做校验，很快返回；首次会下载，实测约一分钟）。
   * 进度只记日志——development 模式在初始化界面上没有对应的段。失败时按与 supervise 失败
   * 同形的结果返回，界面据 `code` / `remediation` 决定重试或修复。
   *
   * 成功返回 null，失败返回可直接交给界面的启动失败结果。
   */
  private async ensureDevelopmentRuntimeEnvironment(
    client: RuntimeClient,
    config: RuntimeLaunchConfig
  ): Promise<BackendStartResult | null> {
    try {
      fs.mkdirSync(config.appRoot, { recursive: true })
    } catch (error) {
      const message = `无法创建 Runtime 根目录 ${config.appRoot}: ${
        error instanceof Error ? error.message : String(error)
      }`
      logger.error(message)
      return { success: false, error: message }
    }

    logger.info('development 模式：supervise 之前先经 environment ensure 准备 uv')
    const stdoutLines: string[] = []
    const stderrLines: string[] = []
    let outcome: RuntimeRunResult
    try {
      outcome = await this.runRuntimePreparation(client, ['environment', 'ensure'], event => {
        const lines = event.stream === 'stderr' ? stderrLines : stdoutLines
        pushBoundedLine(lines, event.message, RUNTIME_STARTUP_LOG_LINE_LIMIT)
      })
    } catch (error) {
      return this.buildRuntimeStartFailure(error, stdoutLines, stderrLines)
    }

    if (!outcome.success) {
      return this.buildRuntimeStartFailure(outcome, stdoutLines, stderrLines)
    }

    logger.info(`uv 已就绪，开始 supervise（environment ensure 用时 ${outcome.durationMs}ms）`)
    return null
  }

  setPreviewOwnerExitObserver(observer: () => void): void {
    this.previewOwnerExited = observer
  }

  setAutomaticExitObserver(
    observer: (request: OwnedAutomaticApplicationExit) => Promise<boolean>
  ): void {
    this.automaticExitObserver = observer
    if (this.runtimeHandle && this.runtimeGeneration && this.runtimeBaseUrl) {
      this.watchAutomaticExit(this.runtimeHandle, this.runtimeGeneration, this.runtimeBaseUrl)
    }
  }

  /** 只查询当前托管后端，每个代际只有一条主进程轮询，不依赖渲染页面。 */
  private watchAutomaticExit(
    handle: RuntimeSuperviseHandle,
    generation: symbol,
    endpoint: string
  ): void {
    this.automaticExitCancellation?.abort()
    if (!this.automaticExitObserver || getBackendOwnership() !== 'owned') return
    const cancellation = new AbortController()
    this.automaticExitCancellation = cancellation
    let timer: NodeJS.Timeout | undefined
    let handled: AutomaticApplicationExit | null = null
    const current = () =>
      !cancellation.signal.aborted &&
      getBackendOwnership() === 'owned' &&
      this.runtimeHandle === handle &&
      this.runtimeGeneration === generation &&
      !this.applicationExitStopped
    const schedule = (): void => {
      if (!current()) return
      timer = setTimeout(() => {
        void poll()
      }, 3500)
      timer.unref?.()
    }
    const poll = async (): Promise<void> => {
      if (!current()) return
      try {
        const receipt = await readPendingApplicationExit(endpoint, cancellation.signal)
        if (
          current() &&
          receipt &&
          (!handled ||
            receipt.instanceId !== handled.instanceId ||
            receipt.preparationId !== handled.preparationId ||
            receipt.reason !== handled.reason)
        ) {
          if (await this.automaticExitObserver?.({ receipt, generation })) handled = receipt
        }
      } catch {
        // 临时不可达、旧协议或响应不完整都不是退出信号。
      } finally {
        schedule()
      }
    }
    cancellation.signal.addEventListener(
      'abort',
      () => {
        if (timer) clearTimeout(timer)
      },
      { once: true }
    )
    schedule()
  }

  /** 记下监督句柄与后端地址，并在 Runtime 结束时清理状态。 */
  private adoptRuntimeHandle(
    handle: RuntimeSuperviseHandle,
    generation: symbol,
    baseUrl: string,
    child: ManagedBackendObservation
  ): void {
    this.uncleanStop = undefined
    this.managedBackend = child
    this.runtimeHandle = handle
    this.runtimeGeneration = generation
    this.runtimeBaseUrl = baseUrl
    this.backendWasReady = true
    this.preparedBackendStopped = false
    this.startTime = new Date()
    this.notifyStatusChange()

    const onFinished = (): void => {
      if (this.runtimeHandle !== handle) return
      this.runtimeLifecycle.record('supervisor_closed', { runtimePid: handle.pid })
      if (!this.stopRequested && !this.runtimeStopping) {
        this.uncleanStop = {
          success: false,
          termination: 'unknown',
          processExited: true,
          error: '监督进程意外退出，未确认数据落盘',
        }
      }
      logger.info('Runtime 监督进程已结束，清理后端运行状态')
      this.clearRuntimeState(handle)
    }
    void handle.closed.then(onFinished)
    this.watchAutomaticExit(handle, generation, baseUrl)
  }

  private restoreEarlierLocalExitProof(generation: symbol, previous?: symbol): void {
    if (!previous || this.latestSuperviseAttempt !== generation) return
    this.latestSuperviseAttempt = previous
    this.reapedBackendAttempt = previous
  }

  private observeManagedBackendExit(
    handle: RuntimeSuperviseHandle,
    generation: symbol,
    child: Readonly<ManagedBackendObservation>,
    managed: boolean,
    previous?: symbol
  ): void {
    void handle.completion
      .then(async outcome => {
        if (
          outcome.protocolErrors.length ||
          typeof outcome.exitCode !== 'number' ||
          outcome.signal !== null
        )
          return
        await handle.closed
        const { operationId } = handle.hello
        if (
          this.latestSuperviseAttempt !== generation ||
          !operationId ||
          outcome.result.operationId !== operationId ||
          (child.observedLaunch && child.operationId !== operationId)
        )
          return
        // 强杀告警描述退出方式，stopped 终态确认进程树已清空。两者都不能替代变更交接。
        if (outcome.success) {
          if (
            outcome.exitCode === 0 &&
            outcome.result.status === 'stopped' &&
            outcome.warnings.some(warning => warning.code === 'BACKEND_FORCE_TERMINATED')
          ) {
            this.reapedBackendAttempt = generation
            this.previewOwnerExited?.()
          }
          return
        }
        if (
          !outcome.hello.runtimeVersion ||
          compareVersions(outcome.hello.runtimeVersion, 'v0.1.31') < 0
        )
          return
        const details = outcome.result.details
        const { exitCode, pid, field, reason } = details
        const runningChildExited =
          outcome.code === 'BACKEND_EXITED_UNEXPECTEDLY' &&
          outcome.result.stage === 'backend.run' &&
          child.pid !== undefined &&
          pid === child.pid
        // v0.1.31 在回收旧进程之后才报告 restarting。读取受管环境失败发生在
        // StartManaged 前，此时结果的 pid/exitCode 仍来自旧进程，而非新尝试。
        const restartAbortedBeforeSpawn =
          outcome.code === 'BACKEND_RESTART_FAILED' &&
          outcome.exitCode === RUNTIME_EXIT_CODES.backendFailure &&
          outcome.signal === null &&
          outcome.result.stage === 'backend.restart' &&
          outcome.result.status === 'backend_failed' &&
          !hasRuntimeControlId(details) &&
          field === 'environment' &&
          reason === 'read_failed' &&
          child.restartingFromPid !== undefined &&
          pid === child.restartingFromPid &&
          details.previousPid === undefined &&
          details.previousExitCode === undefined &&
          details.previousLogPath === undefined
        if (
          (runningChildExited || restartAbortedBeforeSpawn) &&
          typeof exitCode === 'number' &&
          Number.isSafeInteger(exitCode)
        ) {
          // 只认本代最新子进程，下一次启动时清除。
          this.previewOwnerExited?.()
          if (!managed) return
          this.reapedBackendAttempt = generation
          this.runtimeLifecycle.record('backend_exit_verified', {
            runtimePid: handle.pid,
            managedRootPid: runningChildExited ? child.pid : child.restartingFromPid,
            outcome: runningChildExited ? 'child_exited' : 'restart_failed_before_spawn',
            managedRootExitCode: exitCode,
            runtimeExitCode: outcome.exitCode,
          })
        } else if (
          managed &&
          !child.observedLaunch &&
          pid === undefined &&
          outcome.result.stage === 'backend.spawn' &&
          ((outcome.code === 'UNSUPPORTED_MODE' && reason === 'deferred_start_unsupported') ||
            (outcome.code === 'ENVIRONMENT_BROKEN' &&
              field === 'environment' &&
              reason === 'read_failed'))
        ) {
          // v0.1.31 的能力检查和受管环境状态读取发生在 StartManaged 之前。
          // 通用 BACKEND_SPAWN_FAILED 也可能在进程已创建后出现，不能用它恢复旧凭证。
          this.restoreEarlierLocalExitProof(generation, previous)
        }
      })
      .catch(() => {})
  }

  private clearRuntimeState(handle: RuntimeSuperviseHandle): void {
    if (this.runtimeHandle !== handle) return
    this.automaticExitCancellation?.abort()
    this.automaticExitCancellation = undefined
    this.runtimeHandle = null
    this.runtimeGeneration = null
    this.managedBackend = undefined
    this.activationPending = false
    this.lastBusinessFailure = null
    this.runtimeBaseUrl = null
    this.runtimeCommit = undefined
    this.startTime = null
    this.notifyStatusChange()
  }

  /**
   * 把 Runtime 的失败终态或调用侧异常转成启动失败结果。
   *
   * `logs` 保持 `[stdout]…\n\n[stderr]…` 的整块格式，现有失败界面不需要改动；`code` /
   * `retryable` / `remediation` 供界面判断可用操作，界面不解析日志或中文文案。
   */
  private buildRuntimeStartFailure(
    reason: RuntimeRunResult | unknown,
    stdoutLines: string[],
    stderrLines: string[],
    otherLines: string[] = []
  ): BackendStartResult {
    if (isRuntimeClientError(reason)) {
      const logs = this.formatRuntimeStartupLogs(
        stdoutLines,
        stderrLines,
        reason.details.stderr,
        otherLines
      )
      logger.error(`Runtime 调用失败: ${reason.code} ${reason.message}`)
      // details 里带着每次尝试的来源与失败种类（git 克隆会先试 cnb 再试 github）。
      // 只打 code + message 的话，日志里看不出是哪个源为什么挂——例如 cnb 秒答但缺
      // 目标分支、github 连接超时，最终只显示后者，真根因被盖住。stderr 已并进 logs，
      // 这里排掉避免重复整块输出。
      const diagnostics = Object.fromEntries(
        Object.entries(reason.details).filter(([key]) => key !== 'stderr')
      )
      if (Object.keys(diagnostics).length > 0) {
        let rendered: string
        try {
          rendered = JSON.stringify(diagnostics)
        } catch {
          rendered = String(diagnostics)
        }
        logger.error(`Runtime 失败详情: ${rendered}`)
      }
      return {
        success: false,
        error: reason.message,
        logs,
        code: reason.code,
        retryable: reason.retryable,
        remediation: [...reason.remediation],
        runtimeFailure: {
          command: reason.details.command,
          processExited: reason.details.processExited,
        },
      }
    }

    if (this.isRuntimeRunResult(reason)) {
      const logs = this.formatRuntimeStartupLogs(
        stdoutLines,
        stderrLines,
        reason.stderr,
        otherLines
      )
      const message = formatRuntimeStartErrorMessage(
        reason.code,
        reason.result.details,
        reason.result.message || `后端在就绪前结束（${reason.code}）`
      )
      logger.error(`后端服务启动失败: ${reason.code} ${message}`)
      return {
        success: false,
        error: message,
        logs,
        code: reason.code,
        retryable: reason.result.retryable,
        remediation: [...reason.result.remediation],
        runtimeFailure: runtimeFailureContext(reason),
      }
    }

    const message = reason instanceof Error ? reason.message : String(reason)
    logger.error(`后端服务启动失败: ${message}`)
    return {
      success: false,
      error: message,
      logs: this.formatRuntimeStartupLogs(stdoutLines, stderrLines, undefined, otherLines),
    }
  }

  private isRuntimeRunResult(value: unknown): value is RuntimeRunResult {
    return typeof value === 'object' && value !== null && 'result' in value && 'code' in value
  }

  /** Runtime 自身的 stderr 诊断并入 `[stderr]` 块，避免后端没起来时失败界面一片空白。 */
  private formatRuntimeStartupLogs(
    stdoutLines: string[],
    stderrLines: string[],
    runtimeStderr?: string,
    otherLines: string[] = []
  ): string | undefined {
    const boundedStdout: string[] = []
    const boundedStderr: string[] = []
    for (const line of stdoutLines)
      pushBoundedLine(boundedStdout, line, RUNTIME_STARTUP_LOG_LINE_LIMIT)
    for (const line of stderrLines)
      pushBoundedLine(boundedStderr, line, RUNTIME_STARTUP_LOG_LINE_LIMIT)
    const diagnostics = runtimeStderr?.slice(-RUNTIME_STARTUP_LOG_CHAR_LIMIT).trimEnd()
    if (diagnostics) {
      for (const line of diagnostics.split(/\r?\n/)) {
        pushBoundedLine(boundedStderr, line, RUNTIME_STARTUP_LOG_LINE_LIMIT)
      }
    }
    const formatted = formatStartupLogs(boundedStdout, boundedStderr)
    const other = otherLines.join('\n').trimEnd()
    return (
      [formatted, other ? `[other]\n${other}` : undefined].filter(Boolean).join('\n\n') || undefined
    )
  }

  /**
   * 经 Runtime 停止后端：只向 stdin 发 shutdown，不再 taskkill python。
   *
   * 关闭超时由 `handle.shutdown` 兜底 kill Runtime 进程本身，后端进程树由 Runtime 的
   * Job Object 收走，这里不触碰 processManager 的全局清理。
   */
  private async stopBackendViaRuntime(
    handle: RuntimeSuperviseHandle | null = this.runtimeHandle
  ): Promise<BackendStopResult> {
    if (!handle) {
      if (this.uncleanStop) return this.uncleanStop
      logger.info('Runtime 链路未持有监督句柄，无需停止后端')
      return { success: true }
    }

    logger.info(`向 Runtime 发送 shutdown，Runtime PID: ${handle.pid}`)
    try {
      const outcome = await handle.shutdown({ timeoutMs: runtimeShutdownTimeoutMs() })
      this.clearRuntimeState(handle)
      const forced = outcome.warnings.some(w => w.code === 'BACKEND_FORCE_TERMINATED')
      if (forced || !outcome.success || outcome.exitCode !== 0 || outcome.protocolErrors.length) {
        const error = forced ? '后端被强制停止，未确认数据落盘' : '后端关闭失败，未确认数据落盘'
        logger.warn(error)
        return (this.uncleanStop = {
          success: false,
          processExited: true,
          termination: forced ? 'forced' : 'failed',
          error,
        })
      }
      this.uncleanStop = undefined
      logger.info('Runtime 已确认后端关闭')
      return { success: true }
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      if (this.hasRuntimeProcessExited(error)) {
        this.clearRuntimeState(handle)
        logger.warn('Runtime 已退出，未收到正常关闭终态')
        return (this.uncleanStop = {
          success: false,
          processExited: true,
          termination: 'unknown',
          error: '未能确认后端正常退出和数据落盘',
        })
      }
      logger.error(`Runtime 关闭后端失败: ${errorMsg}`)
      return { success: false, error: errorMsg }
    }
  }

  /**
   * 判断关闭失败是否只是「Runtime 进程已退出但没给终态」。
   *
   * 客户端在收到 close 时才以 RUNTIME_EXITED_UNEXPECTEDLY 收尾，退出码与信号至少有一个
   * 非空；两者都为空说明是进程不响应结束信号后的兜底收敛，进程可能还活着，不能算已停止。
   */
  private hasRuntimeProcessExited(error: unknown): boolean {
    if (!isRuntimeClientError(error) || error.code !== 'RUNTIME_EXITED_UNEXPECTEDLY') {
      return false
    }
    const { exitCode, signal } = error.details
    return (
      (exitCode !== null && exitCode !== undefined) || (signal !== null && signal !== undefined)
    )
  }

  /** Runtime 就绪后下发的后端地址；尚未就绪时返回 null。 */
  getRuntimeApiEndpoints(): BackendApiEndpoints | null {
    if (!this.runtimeBaseUrl) return null
    return {
      local: this.runtimeBaseUrl,
      websocket: deriveWebsocketEndpoint(this.runtimeBaseUrl),
    }
  }

  /** 用户退出可接受已确认的异常停止，安装器交接仍须正常收尾。 */
  stopBackendForApplicationExit(
    reason: ApplicationExitReason,
    automatic?: OwnedAutomaticApplicationExit,
    sessionPolicy: DesktopSessionQuitPolicy = 'default',
    allowUncleanExit = false
  ): Promise<BackendStopResult> {
    if (getBackendOwnership() !== 'owned')
      return Promise.resolve({ success: false, error: '当前仅连接外部后端。' })
    if (
      automatic &&
      (automatic.generation !== this.runtimeGeneration || automatic.receipt.reason !== reason)
    )
      return Promise.resolve({ success: false, error: '自动退出的后端已经变化' })
    const pending = this.applicationExitFlight
    if (pending)
      return pending.reason === reason &&
        pending.automatic === automatic &&
        pending.sessionPolicy === sessionPolicy &&
        pending.allowUncleanExit === allowUncleanExit
        ? pending.operation
        : Promise.resolve({ success: false, error: '正在处理另一项退出请求' })
    if (this.stopFlight)
      return Promise.resolve({ success: false, error: '后端正在执行另一项关闭，请重试' })

    // 在排队前封住后台检查/暂存与未就绪 Runtime；它们不能用旧代际凭证通过退出。
    const previousStopping = this.runtimeStopping
    if (this.startingRuntimeHandle)
      this.startingRuntimeStop ??= this.stopBackendViaRuntime(this.startingRuntimeHandle)
    const cancelled = this.cancelRuntimePreparations().then(
      () => null,
      error => new Error(`无法确认 Runtime 准备命令已结束: ${String(error)}`)
    )
    const operation = this.enqueueOperation(async () => {
      const preparationError = await cancelled
      if (preparationError) return { success: false, error: preparationError.message }
      const startupStop = await this.startingRuntimeStop
      if (this.startingRuntimeHandle)
        return { success: false, error: '无法确认新启动的 Runtime 已退出，请重试' }

      const handle = this.runtimeHandle
      const endpoint = this.runtimeBaseUrl
      if (automatic && (!handle || automatic.generation !== this.runtimeGeneration))
        return { success: false, error: '自动退出的后端已经变化' }
      const finishStop = (result: BackendStopResult): BackendStopResult => {
        if (result.success || !allowUncleanExit || automatic || !this.backendExitConfirmed)
          return result
        logger.warn('后端已异常停止，继续完成应用退出', reason, result.termination)
        return { success: true, processExited: true, termination: result.termination }
      }
      if (startupStop && !startupStop.success) return finishStop(startupStop)
      if (!handle) {
        if (this.uncleanStop) return finishStop(this.uncleanStop)
        return !this.backendWasReady || this.preparedBackendStopped
          ? { success: true }
          : finishStop({ success: false, error: '无法确认此前后端已停止' })
      }
      if (!endpoint) return { success: false, error: '无法核验当前后端地址，请重试' }
      return finishStop(
        await this.stopPreparedRuntime(handle, endpoint, reason, automatic?.receipt, sessionPolicy)
      )
    })
    this.applicationExitFlight = { reason, automatic, sessionPolicy, allowUncleanExit, operation }
    const finish = (success: boolean) => {
      if (this.applicationExitFlight?.operation !== operation) return
      this.applicationExitFlight = null
      this.startingRuntimeStop = null
      if (success) this.applicationExitStopped = true
      else this.runtimeStopping = previousStopping
    }
    void operation.then(
      result => finish(result.success),
      () => finish(false)
    )
    return operation
  }

  /** 普通重启/更新同样会退出这个活跃后端，不得跳过分身预检。 */
  private async stopPreparedRuntime(
    handle: RuntimeSuperviseHandle,
    endpoint: string,
    reason: ApplicationExitReason,
    automatic?: AutomaticApplicationExit,
    sessionPolicy: DesktopSessionQuitPolicy = 'default'
  ): Promise<BackendStopResult> {
    try {
      return await this.shutdownPreparedRuntime(
        handle,
        endpoint,
        reason,
        automatic,
        sessionPolicy,
        reason === 'normal' ? this.waitForBackupOnQuit : undefined
      )
    } catch (error) {
      return (
        this.uncleanStop ?? {
          success: false,
          error: error instanceof Error ? error.message : String(error),
        }
      )
    }
  }

  private async shutdownPreparedRuntime(
    handle: RuntimeSuperviseHandle,
    endpoint: string,
    reason: ApplicationExitReason,
    automatic?: AutomaticApplicationExit,
    sessionPolicy: DesktopSessionQuitPolicy = 'default',
    waitForBackup?: () => Promise<boolean>
  ) {
    if (!handle.capabilities.includes('stdin.shutdown')) throw new Error('Runtime 不支持受控关闭')
    let receipt: ApplicationExitReceipt | undefined
    const started = performance.now()
    let phase = automatic ? 'claim' : 'prepare'
    this.runtimeLifecycle.record('exit_preflight_requested', {
      runtimePid: handle.pid,
      reason,
      phase,
    })
    try {
      if (automatic) {
        if (!(await claimApplicationExit(endpoint, automatic)))
          throw new Error('自动退出交接已经失效')
        receipt = { instanceId: automatic.instanceId, preparationId: automatic.preparationId }
      } else {
        receipt = await prepareApplicationExit(
          endpoint,
          reason,
          sessionPolicy,
          async () =>
            this.runtimeHandle === handle &&
            !!(await waitForBackup?.()) &&
            this.runtimeHandle === handle
        )
      }
      this.runtimeLifecycle.record('exit_preflight_confirmed', {
        runtimePid: handle.pid,
        reason,
        phase,
      })
      phase = 'verify_owner'
      if (this.runtimeHandle !== handle) throw new Error('退出预检期间后端已变化')
      phase = 'shutdown'
      const stopped = await this.shutdownForHandoff(handle)
      this.preparedBackendStopped = true
      this.runtimeLifecycle.record('prepared_exit_stopped', {
        runtimePid: handle.pid,
        reason,
        elapsedMs: Math.round(performance.now() - started),
      })
      return stopped
    } catch (error) {
      this.runtimeLifecycle.record('prepared_exit_failed', {
        runtimePid: handle.pid,
        reason,
        phase,
        elapsedMs: Math.round(performance.now() - started),
      })
      if (receipt && this.runtimeHandle === handle) {
        try {
          await abortApplicationExit(endpoint, reason, receipt)
          this.runtimeLifecycle.record('exit_preflight_aborted', { runtimePid: handle.pid, reason })
        } catch {
          logger.warn('未确认撤销本次后端退出预检')
        }
      }
      throw error
    }
  }

  /**
   * 停止后端服务
   * 通过 Runtime shutdown 关闭后端
   */
  stopBackend(): Promise<BackendStopResult> {
    if (getBackendOwnership() !== 'owned')
      return Promise.resolve({ success: false, error: '当前仅连接外部后端。' })
    if (this.applicationClosing)
      return Promise.resolve({ success: false, error: '正在处理应用退出' })
    this.stopRequested = true
    if (this.stopFlight) return this.stopFlight
    // 先登记有时限的 shutdown，再打断启动等待。启动取消和队列收尾共享同一个结果。
    if (this.startingRuntimeHandle)
      this.startingRuntimeStop ??= this.stopBackendViaRuntime(this.startingRuntimeHandle)
    const cancelled = this.cancelRuntimePreparations()
    const operation = this.enqueueOperation(async () => {
      await cancelled
      const result = await this.startingRuntimeStop
      if (result && !result.success) return result
      return this.stopBackendInternal()
    })
    this.stopFlight = operation
    const finish = () => {
      this.stopFlight = null
      this.stopRequested = false
      this.startingRuntimeStop = null
    }
    void operation.then(finish, finish)
    return operation
  }
  private async stopBackendInternal(): Promise<BackendStopResult> {
    await this.cancelRuntimePreparations()
    if (this.startingRuntimeHandle) {
      const result = await this.stopBackendViaRuntime(this.startingRuntimeHandle)
      if (!result.success) return result
    }
    const handle = this.runtimeHandle
    const endpoint = this.runtimeBaseUrl
    if (handle && endpoint) return this.stopPreparedRuntime(handle, endpoint, 'normal')
    return this.stopBackendViaRuntime()
  }

  /**
   * 重启后端服务
   */
  restartBackend(
    options?: BackendStartOptions,
    reason: 'manual' | 'recovery' | 'update' = 'manual'
  ): Promise<BackendStartResult> {
    if (getBackendOwnership() !== 'owned')
      return Promise.resolve({ success: false, error: '当前仅连接外部后端。' })
    if (this.restartFlight) return this.restartFlight
    const telemetry = beginMainFeature('backend_restart_finished')
    const operation = this.enqueueOperation(async () => {
      if (this.stopRequested || this.applicationClosing) {
        return { success: false, error: '强制停止已请求，取消后端重启' }
      }
      logger.info('重启后端服务')
      const stopResult = await this.stopBackendInternal()
      if (!stopResult.success) return stopResult
      if (this.stopRequested || this.applicationClosing) {
        return { success: false, error: '强制停止已请求，取消后端重启' }
      }
      return this.startBackendInternal(options)
    })
    this.restartFlight = operation
    void operation.then(
      result =>
        telemetry.finish({ reason_kind: reason, outcome: result.success ? 'success' : 'failure' }),
      () => telemetry.finish({ reason_kind: reason, outcome: 'unknown' })
    )
    void operation.then(
      () => {
        if (this.restartFlight === operation) this.restartFlight = null
      },
      () => {
        if (this.restartFlight === operation) this.restartFlight = null
      }
    )
    return operation
  }

  /**
   * 前后端版本一致性闸门（issue #30）：启动服务必须保证前后端版本匹配，
   * 不匹配或无法确认版本都要显式报错，绝不静默复用旧版本后端。
   */
  private assertBackendVersionMatches(actual: string | undefined): void {
    if (typeof actual !== 'string' || !actual.trim())
      throw new Error('后端健康检查未返回版本，无法确认后端版本')
    const expected = resolveRuntimeTargetVersion()
    if (toRuntimeVersion(actual) === expected) return
    throw new Error(
      `后端版本不匹配：期望 ${expected}，实际 ${actual}；请更新后端或关闭旧后端后重试`
    )
  }

  /**
   * 源码开发允许前后端检出不同提交，版本标识差异只提示、不阻断启动。
   * 打包链路仍由 assertBackendVersionMatches 硬校验；安装版接开发者后端仓库按开发环境处理。
   */
  private warnDevelopmentBackendVersion(health: StartupHealth): void {
    // 纯空白与缺失同样按「未上报」处理，告警里不打出空白（保持 #2379 之前的判定）。
    const actual = typeof health.version === 'string' ? health.version.trim() : ''
    const expected = toRuntimeVersion(app.getVersion())
    // 缺失版本归一为 'v'，与任何真实版本都不等，同样落到下面的提示。
    if (toRuntimeVersion(actual) === expected) return
    logger.warn(
      `开发环境：后端版本 ${actual || '（未上报）'} 与前端版本 ${expected} 不同，请核对两端的源码提交。`
    )
  }
  getStatus(): BackendStatus {
    return {
      isRunning: this.runtimeHandle !== null,
      currentCommit: this.runtimeCommit,
      pid: this.runtimeHandle?.pid,
      startTime: this.startTime || undefined,
      runtimeSupervised: true,
    }
  }

  /** 恢复时对实际受管端点探活，不以监督句柄存在或 renderer 网络异常替代健康证据。 */
  async checkCurrentHealth(): Promise<boolean> {
    const handle = this.runtimeHandle
    const endpoint = this.runtimeBaseUrl
    if (!handle || !endpoint || this.runtimeStopping || this.activationPending) return false
    try {
      // 与外部后端的 backend-status 探活使用同一三秒预算，复用现有健康重试机制。
      const signal = AbortSignal.timeout(3000)
      const health = await readStartupHealth(endpoint, signal, Date.now() + 3000)
      if (this.runtimeHandle !== handle || this.runtimeStopping || this.activationPending)
        return false
      if (
        !isDevelopmentEnvironment() &&
        !resolveRuntimeLaunchConfig(this.appRoot).reuseManagedEnvironment
      )
        this.assertBackendVersionMatches(health.version)
      return (
        health.ready === true &&
        (health.businessStatus ?? health.backgroundStatus) === 'ready' &&
        (!this.runtimeCommit || health.commit === this.runtimeCommit)
      )
    } catch {
      return false
    }
  }

  /** 检查 managed 受管仓库的同分支远端 Commit，并在后台准备可供下次启动启用的更新。 */
  checkRuntimeBackendUpdate(): Promise<RuntimeBackendUpdateCheck> {
    if (this.runtimeStopping || this.startFlight) return Promise.resolve({ updateAvailable: false })
    // 已准备好也继续查远端，以刷新旧后端身份；已备好的提交保留到下次启动换入，不重复下载。
    if (this.runtimeUpdateFlight) return this.runtimeUpdateFlight
    // 有任务运行时暂不检查；带上原因，避免前端把已备好的更新当作已作废。
    if ([...this.runtimeClients].some(client => client.hasActiveSessions))
      return Promise.resolve({
        updateAvailable: false,
        error: 'Runtime 正在执行任务，稍后再检查后端更新',
      })
    const cancellation = new AbortController()
    this.runtimeUpdateAbort = cancellation
    const operation = this.prepareRuntimeBackendUpdate(cancellation.signal)
      .then(result => {
        if (cancellation.signal.aborted) return { updateAvailable: false }
        if (result.staged) this.runtimeUpdateReady = result
        // 不可热更或已无待换入的提交时，作废此前的就绪结论；瞬时失败保留。
        else if (!result.error || result.precheckError) this.runtimeUpdateReady = null
        if (result.error) logger.debug(`后台后端更新未完成: ${result.error}`)
        return result
      })
      .finally(() => {
        if (this.runtimeUpdateAbort === cancellation) {
          this.runtimeUpdateAbort = null
          this.runtimeUpdateFlight = null
        }
      })
    this.runtimeUpdateFlight = operation
    return operation
  }

  private async prepareRuntimeBackendUpdate(
    signal: AbortSignal
  ): Promise<RuntimeBackendUpdateCheck> {
    const config = resolveRuntimeLaunchConfig(this.appRoot)
    if (config.mode !== 'managed' || !config.runtimePath || !this.runtimeBaseUrl)
      return { updateAvailable: false }
    try {
      const client = createRuntimeClient({
        runtimePath: config.runtimePath,
        appRoot: config.appRoot,
        dataRoot: config.dataRoot,
      })
      const outcome = await this.runRuntimePreparation(client, ['workspace', 'check', '--remote'])
      signal.throwIfAborted()
      if (!outcome.success) {
        return { updateAvailable: false, error: `${outcome.code}: ${outcome.result.message}` }
      }
      const details = outcome.result.details
      const updateAvailable = details.updateAvailable === true
      if (updateAvailable) {
        const version = typeof details.version === 'string' ? details.version : undefined
        if (!version) {
          return {
            updateAvailable: true,
            staged: false,
            currentCommit: typeof details.commit === 'string' ? details.commit : undefined,
            remoteCommit:
              typeof details.remoteCommit === 'string' ? details.remoteCommit : undefined,
            error: 'Runtime 远端检查未返回当前版本',
          }
        }
        const remoteCommit = typeof details.remoteCommit === 'string' ? details.remoteCommit : ''
        const currentCommit = typeof details.commit === 'string' ? details.commit : undefined
        // alpha 跟随 dev，SDK 契约变化频繁且合入到版本回写之间存在同号窗口，不做同 SDK 热更。
        if (details.branch === 'dev')
          return { updateAvailable: false, staged: false, currentCommit, remoteCommit }
        // 同一提交的 SDK 不会再变，只记住这一种拒绝，避免每轮检查重新下载。
        // 求解无解可能因用户调整插件或上游补包而解开，每次检查都重新求解。
        const rejected = this.runtimeUpdateRejected
        if (rejected?.remoteCommit === remoteCommit) return rejected
        // 下次启动由 Runtime 核对旧后端已退出：记录受监督的 Python 进程及其系统创建时间。
        const supervisedPid = () => {
          try {
            return this.upgradeBackendPid
          } catch {
            return undefined
          }
        }
        const pid = supervisedPid()
        const startedAt = pid ? await processStart(pid, client) : undefined
        // 读取创建时间期间后端可能已重启，PID 变了就不能作为交接依据。
        if (!pid || !startedAt || supervisedPid() !== pid)
          return {
            updateAvailable: true,
            staged: false,
            currentCommit,
            remoteCommit,
            error: '后端尚未就绪，暂不准备后端更新',
          }
        // 同 SDK 热更按远端检查的提交暂存并核对 SDK，交接记录由下次启动接管换入。
        // 退出时由本轮检查的取消信号中止准备。
        signal.throwIfAborted()
        this.runtimeClients.add(client)
        let hot: OnlineHotUpdateResult
        try {
          hot = await prepareOnlineHotUpdate(config, client, {
            baseUrl: this.runtimeBaseUrl,
            appVersion: app.getVersion(),
            releaseVersion: version,
            remoteCommit,
            oldBackend: { pid, startedAt },
            signal,
          })
        } finally {
          if (!client.hasActiveSessions) this.runtimeClients.delete(client)
        }
        if (hot.status === 'ready')
          return {
            updateAvailable: true,
            staged: true,
            currentCommit,
            // 远端已前进时，待换入的仍是先备好的提交。
            remoteCommit: hot.remoteCommit,
            confirmAtStartup: hot.confirmAtStartup || undefined,
            // 复用已落盘记录时没有新的暂存回执，沿用上次拿到的提交说明。
            commitMessage:
              hot.commitMessage ??
              (this.runtimeUpdateReady?.remoteCommit === hot.remoteCommit
                ? this.runtimeUpdateReady.commitMessage
                : undefined),
          }
        if (hot.status === 'skipped')
          // 该提交热更失败后已回退，等待远端出现新提交。
          return { updateAvailable: false, staged: false, currentCommit, remoteCommit }
        if (hot.status === 'busy')
          return {
            updateAvailable: true,
            staged: false,
            currentCommit,
            remoteCommit,
            error: hot.message,
          }
        const reason = hot.requiresFullUpgrade
          ? '此后端更新改变了插件 SDK，无法热更，请下载完整安装包升级'
          : hot.message
        const failure: RuntimeBackendUpdateCheck = {
          updateAvailable: true,
          staged: false,
          currentCommit,
          remoteCommit,
          precheckError: reason,
          requiresFullUpgrade: hot.requiresFullUpgrade || undefined,
          conflictReport: hot.conflictReport,
          error: reason,
        }
        if (hot.requiresFullUpgrade) this.runtimeUpdateRejected = failure
        return failure
      }
      return {
        updateAvailable,
        staged: false,
        currentCommit: typeof details.commit === 'string' ? details.commit : undefined,
        remoteCommit: typeof details.remoteCommit === 'string' ? details.remoteCommit : undefined,
      }
    } catch (error) {
      return {
        updateAvailable: false,
        error: error instanceof Error ? error.message : String(error),
      }
    }
  }

  /** 跟踪一次性准备命令，使退出时的取消覆盖握手和下载两个阶段。 */
  private async runRuntimePreparation(
    client: RuntimeClient,
    args: string[],
    onLog?: (event: RuntimeLogEvent) => void
  ): Promise<RuntimeRunResult> {
    if (this.runtimeStopping) throw new Error('应用正在关闭，取消后端准备')
    this.runtimeClients.add(client)
    try {
      return await client.run(args, {
        onLog,
        onProgress: event => logger.debug(`Runtime ${event.stage}: ${event.message}`),
      })
    } finally {
      if (!client.hasActiveSessions) this.runtimeClients.delete(client)
    }
  }

  private async cancelRuntimePreparations(): Promise<void> {
    this.runtimeStopping = true
    this.startupReadinessAbort?.abort()
    this.startupHealthAbort?.abort()
    this.runtimeUpdateAbort?.abort()
    this.runtimeUpdateAbort = null
    this.runtimeUpdateFlight = null
    const stopped = await Promise.allSettled(
      [...this.runtimeClients].map(async client => {
        await client.stop()
        if (client.hasActiveSessions) throw new Error('Runtime 命令仍在运行')
        this.runtimeClients.delete(client)
      })
    )
    const failure = stopped.find(result => result.status === 'rejected')
    if (failure) throw failure.reason
  }

  /**
   * 设置状态回调
   */
  setStatusCallback(callback: BackendStatusCallback): void {
    this.statusCallback = callback
  }

  private notifyStatusChange(): void {
    if (this.statusCallback) {
      this.statusCallback(this.getStatus())
    }
  }

  /**
   * 清理资源
   */
  async cleanup(): Promise<void> {
    logger.info('清理后端服务资源')

    // 停止后端服务
    await this.stopBackend()
  }
}
