/**
 * 初始化总流程服务
 * 协调 Runtime 准备与后端启动
 */

import { join } from 'node:path'
import { BackendService, BackendStartResult } from './backendService'
import { getBackendOwnership } from './instanceConfig'
import { RUNTIME_KILL_WAIT_MS, RUNTIME_STOP_TIMEOUT_MS, waitForSettle } from './runtime/shutdown'
import {
  RuntimeLaunchMode,
  RuntimeRemediation,
  createRuntimeClient,
  resolveRuntimeLaunchConfig,
  resolveRuntimeLaunchMode,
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
import type { PluginConflictReport } from './runtime/pluginConflictReport'
import { OperationFailure, samePath } from './operationHandoffService'
import {
  applyInstalledStartup,
  applyPreparedHotUpdate,
  cancelUnappliedFullUpgrade,
  canRetryStartup,
  checkInstalledEnvironment,
  checkStartupHandoff,
  resumePluginChange,
  readStartupRepair,
  recoverInterruptedInstallation,
  recoverInterruptedChange,
  resumeInterruptedCandidateSwap,
  settleStartupHandoff,
} from './startupRecovery'
import { readStartupManifest } from './startupCheckpoint'
import { readInstalledStartupSdk, readStartupInstallReceipt } from './startupInstalledPreset'
import { compareVersions } from './updateVersion'
import { installBlockMessage } from './installGuard'
import { localStartupAttempt, inStartupOperation } from './startupHardware/monitor'
const logger = getLogger('初始化服务')

// ==================== 类型定义 ====================

export interface InitializationProgress {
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
  startupBlocked?: boolean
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

interface DesktopStartupAttempt {
  attempt: number
  durationMs: number
  result: InitializationResult
}

export interface DesktopStartupPreferences {
  version: string
  initializedVersion?: string
  autoUpdate: boolean
  recoverMaterials?: () => Promise<void>
  versionState?: {
    read: () => string | undefined
    save: (version: string) => void
  }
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
  private handoffQuery?: AbortController
  private desktopVersion?: {
    version: string
    state: NonNullable<DesktopStartupPreferences['versionState']>
    recoverMaterials?: DesktopStartupPreferences['recoverMaterials']
  }

  /** 进程拥有启动任务；晚到的窗口读取快照并接回同一结果，包括失败。 */
  startDesktopStartup(
    preferences: DesktopStartupPreferences,
    onProgress?: InitializationProgressCallback
  ): Promise<InitializationResult> {
    if (!this.ownsBackend) return Promise.resolve({ success: true, completedStages: [] })
    if (this.desktopStartup) return this.desktopStartup
    if (preferences.versionState) {
      this.desktopVersion = {
        version: preferences.version,
        state: preferences.versionState,
        recoverMaterials: preferences.recoverMaterials,
      }
    }
    const runtimeMode = resolveRuntimeLaunchMode()
    const versionCheckpoint = runtimeMode === 'managed' ? this.desktopVersion : undefined
    const version = versionCheckpoint?.version ?? preferences.version
    let initializedVersion = preferences.initializedVersion
    let versionReadFailed = false
    if (versionCheckpoint) {
      try {
        initializedVersion = versionCheckpoint.state.read()
      } catch {
        initializedVersion = undefined
        versionReadFailed = true
      }
    }
    const fullInitialization =
      runtimeMode === 'managed' &&
      (preferences.autoUpdate ||
        !initializedVersion ||
        compareVersions(initializedVersion, version) !== 0)
    this.desktopState = {
      runtimeMode,
      flowKind: fullInitialization ? (initializedVersion ? 'update' : 'first-run') : 'startup',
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
    this.desktopStartup = Promise.resolve()
      .then(async () => {
        if (this.closing) return this.cancelledStartup()
        if (versionReadFailed)
          throw new OperationFailure(
            'STARTUP_VERSION_READ_FAILED',
            'startup.handoff',
            false,
            '无法读取上次成功初始化版本。'
          )
        if (initializedVersion && compareVersions(version, initializedVersion) < 0)
          throw new OperationFailure(
            'STARTUP_DOWNGRADE_BLOCKED',
            'startup.handoff',
            false,
            `当前版本 ${version} 低于上次成功启动的版本 ${initializedVersion}。请安装该版本或更高版本后重试。`
          )
        if (runtimeMode === 'managed') {
          // 降级阻断先于安装互斥。待接管候选交给下面的启动流程核验，旧 bootstrap 单独拦截。
          this.startupInstallBlock = await installBlockMessage()
          if (this.closing) return this.cancelledStartup()
          if (this.startupInstallBlock)
            throw new OperationFailure(
              'STARTUP_INSTALLATION_UNFINISHED',
              'startup.handoff',
              false,
              this.startupInstallBlock
            )
        }
        const startedAt = performance.now()
        let reuseInstalled = false
        const handoffResult = await this.checkManagedDesktopStartup(
          { version, initializedVersion },
          () => {
            reuseInstalled = true
          }
        )
        if (handoffResult) {
          state.attempts.push({
            attempt: 1,
            durationMs: performance.now() - startedAt,
            result: handoffResult,
          })
          if (!handoffResult.success) {
            if (handoffResult.code === 'STARTUP_INSTALLER_PRESET_INVALID')
              this.startupInstallBlock = handoffResult.error ?? null
            return handoffResult
          }
        }
        if (this.closing) return this.cancelledStartup()
        try {
          await (
            versionCheckpoint ? versionCheckpoint.recoverMaterials : preferences.recoverMaterials
          )?.()
          if (versionCheckpoint) versionCheckpoint.recoverMaterials = undefined
        } catch (error) {
          if (!handoffResult) throw error
          logger.warn('业务已就绪，更新材料留待下次清理', error)
        }
        if (handoffResult) return handoffResult
        let prepareEnvironment = fullInitialization && !reuseInstalled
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
            ? await this.initializeViaRuntime(attemptProgress, true, Boolean(versionCheckpoint), {
                version,
                initializedVersion,
              })
            : await this.startBackendStage(attemptProgress, 7, [], Boolean(versionCheckpoint))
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
            if (result.success && versionCheckpoint) {
              try {
                const savedVersion = versionCheckpoint.state.read()
                if (!savedVersion || compareVersions(savedVersion, versionCheckpoint.version) < 0)
                  versionCheckpoint.state.save(versionCheckpoint.version)
              } catch (error) {
                logger.error('无法保存成功初始化版本', error)
              }
            }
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
        failedStage:
          error instanceof OperationFailure || !fullInitialization ? 'backend' : 'python',
        startupBlocked: error instanceof OperationFailure,
        code: error instanceof OperationFailure ? error.code : undefined,
        retryable: error instanceof OperationFailure ? error.retryable : undefined,
        error: error instanceof Error ? error.message : String(error),
      }))
      .then(result => {
        state.state = result.success ? 'ready' : 'failed'
        return result
      })
    return this.desktopStartup
  }

  /** 同一前端进程内的手动重试也以已装前端及落盘版本为准。 */
  async checkManagedDesktopStartup(
    startupVersions?: Pick<DesktopStartupPreferences, 'version' | 'initializedVersion'>,
    reuseInstalled?: () => void
  ): Promise<InitializationResult | undefined> {
    if (!this.ownsBackend) return
    // 定位 Runtime 会尝试恢复 .old，降级与交接检查之前只解析模式。
    if (resolveRuntimeLaunchMode() !== 'managed') return
    const version = startupVersions?.version ?? this.desktopVersion?.version
    if (!version) return
    try {
      let initializedVersion: string | undefined
      try {
        initializedVersion = startupVersions
          ? startupVersions.initializedVersion
          : this.desktopVersion?.state.read()
      } catch (error) {
        logger.error('读取成功初始化版本失败', error)
        throw new OperationFailure(
          'STARTUP_VERSION_READ_FAILED',
          'startup.handoff',
          false,
          '无法读取上次成功初始化版本。'
        )
      }
      const handoff = await checkStartupHandoff(this.appRoot, version, initializedVersion, true)
      const failure = (report: PluginConflictReport): InitializationResult => ({
        success: false,
        completedStages: [],
        failedStage: 'backend',
        startupBlocked: true,
        code: report.code,
        retryable: report.retryable,
        runtimeFailure: { conflictReport: report },
      })
      if (handoff?.action === 'report') return failure(handoff.report)
      const installing = handoff?.action === 'install' || handoff?.action === 'resumeInstall'
      const preset =
        !handoff || installing
          ? await readStartupInstallReceipt(this.appRoot, version, initializedVersion)
          : undefined
      const receipt = handoff?.action === 'settleReceipt' ? handoff.receiptSha256 : undefined
      const checkInstalled =
        handoff?.action === 'checkInstalled' ||
        handoff?.action === 'settleReceipt' ||
        ((!handoff || handoff.action === 'settle') &&
          initializedVersion &&
          compareVersions(initializedVersion, version) === 0)
      const sdk = checkInstalled
        ? await readInstalledStartupSdk(this.appRoot, version, receipt)
        : undefined
      if ((installing && !preset) || ((handoff?.action === 'checkInstalled' || receipt) && !sdk))
        throw new OperationFailure(
          'STARTUP_INSTALLER_PRESET_INVALID',
          'startup.handoff',
          false,
          '无法核对安装收据和启动交接记录。'
        )
      // 分段修复与手动重启只做拦截检查，不能在一次 IPC 内另起换入流程。
      if (!startupVersions) {
        if (!handoff && !preset) return
        throw new OperationFailure(
          'STARTUP_HANDOFF_PENDING',
          'startup.handoff',
          true,
          '请重试桌面启动以完成待处理的更新交接。'
        )
      }
      if (!handoff && !sdk && !preset) return
      if (this.closing) return this.cancelledStartup()
      const config = resolveRuntimeLaunchConfig(this.appRoot)
      if (!config.runtimePath)
        throw new OperationFailure(
          'STARTUP_HANDOFF_CLEANUP_PENDING',
          'startup.handoff',
          true,
          '请用支持更新交接的 Runtime 重新启动，以处理上一次操作。'
        )
      if (
        preset &&
        !(await samePath(
          config.runtimePath,
          join(config.appRoot, 'resources', 'auto-mas-runtime.exe')
        ))
      )
        throw new OperationFailure(
          'STARTUP_INSTALLER_RUNTIME_MISMATCH',
          'startup.handoff',
          false,
          '首次启动或覆盖安装预检需要使用发行清单中登记的随包 Runtime。'
        )
      const { appRoot, dataRoot, runtimePath } = config
      const client = createRuntimeClient({ runtimePath, appRoot, dataRoot })
      const state = this.desktopVersion?.state
      if ((preset || receipt) && !state)
        throw new OperationFailure(
          'STARTUP_VERSION_READ_FAILED',
          'startup.handoff',
          false,
          '无法保存成功初始化版本，启动交接已暂停。'
        )
      const controller = new AbortController()
      const { signal } = controller
      this.handoffQuery = controller
      const stop = () => void client.stop().catch(error => logger.warn('停止交接检查失败', error))
      signal.addEventListener('abort', stop, { once: true })
      try {
        const backend = this.backendService
        const runInstalledCheck = async (checkpoint?: {
          operationId: string
          revision: string
        }): Promise<PluginConflictReport | 'reuse' | undefined> => {
          const targetSdk =
            sdk ??
            (initializedVersion && compareVersions(initializedVersion, version) === 0
              ? await readInstalledStartupSdk(this.appRoot, version)
              : undefined)
          if (!targetSdk) return 'reuse'
          const checked = await checkInstalledEnvironment(
            client,
            config,
            version,
            targetSdk,
            signal,
            checkpoint
          )
          if (!checked) {
            reuseInstalled?.()
            return 'reuse'
          }
          if (checked.code !== 'STARTUP_INSTALLED_YANKED') return checked
          const repair = await readStartupRepair(appRoot)
          if (
            !repair ||
            repair.operationId !== checked.operationId ||
            repair.report.code !== checked.code
          )
            return checked
          const applied = await resumePluginChange(client, config, repair, signal, backend)
          return applied === 'cancelled' ? checked : applied
        }
        let report: PluginConflictReport | undefined
        if (preset) {
          const save = () => state!.save(version)
          report =
            handoff?.action === 'resumeInstall'
              ? await resumeInterruptedCandidateSwap(
                  client,
                  config,
                  preset,
                  handoff.checkpoint,
                  signal,
                  backend,
                  save
                )
              : await applyInstalledStartup(
                  client,
                  config,
                  preset,
                  handoff?.checkpoint,
                  signal,
                  backend,
                  save
                )
        } else {
          if (handoff?.action === 'settle' || handoff?.action === 'settleReceipt')
            await settleStartupHandoff(
              client,
              appRoot,
              dataRoot,
              handoff.checkpoint,
              receipt ? () => state!.save(version) : undefined
            )
          switch (handoff?.action) {
            case 'cancelUpgrade': {
              await cancelUnappliedFullUpgrade(
                client,
                appRoot,
                dataRoot,
                handoff.checkpoint,
                version,
                initializedVersion
              )
              const next = await runInstalledCheck()
              if (next === 'reuse') return
              report = next
              break
            }
            case 'firstRunFailed':
            case 'restoreUpgrade':
              report = await recoverInterruptedInstallation(
                client,
                appRoot,
                dataRoot,
                handoff.checkpoint
              )
              break
            case 'resumeHot':
              report = await resumeInterruptedCandidateSwap(
                client,
                config,
                undefined,
                handoff.checkpoint,
                signal,
                backend
              )
              break
            case 'hot':
              report = await applyPreparedHotUpdate(
                client,
                config,
                handoff.checkpoint,
                signal,
                backend
              )
              break
            case 'restoreHot':
              report = await recoverInterruptedChange(
                client,
                config,
                handoff.checkpoint,
                signal,
                backend
              )
              break
            case 'plugins': {
              const applied = await resumePluginChange(
                client,
                config,
                handoff.checkpoint,
                signal,
                backend
              )
              if (applied === 'cancelled') {
                const next = await runInstalledCheck()
                if (next === 'reuse') return
                report = next
              } else report = applied
              break
            }
            default: {
              const next = await runInstalledCheck(
                handoff?.action === 'checkInstalled' ? handoff.checkpoint : undefined
              )
              if (next === 'reuse') return
              report = next
            }
          }
        }
        return report ? failure(report) : { success: true, completedStages: ['backend'] }
      } finally {
        signal.removeEventListener('abort', stop)
        this.handoffQuery = undefined
      }
    } catch (error) {
      if (this.closing) return this.cancelledStartup()
      if (!(error instanceof OperationFailure)) logger.error('启动交接检查失败', error)
      return {
        success: false,
        completedStages: [],
        failedStage: 'backend',
        startupBlocked: true,
        code: error instanceof OperationFailure ? error.code : 'STARTUP_HANDOFF_FAILED',
        retryable: error instanceof OperationFailure ? error.retryable : false,
        error:
          error instanceof OperationFailure ? error.message : '无法完成启动交接，请查看启动日志。',
      }
    }
  }

  getDesktopStartupSnapshot() {
    return this.desktopState ? structuredClone(this.desktopState) : null
  }

  waitForDesktopStartup(): Promise<InitializationResult> | null {
    return this.desktopStartup
  }

  /** 失败页沿用启动时的安装拒绝原因，放行前仍要检查当前安装标记。 */
  async runtimeUpdateBlockMessage(): Promise<string | null> {
    const blocked = this.startupInstallBlock ?? (await installBlockMessage())
    if (blocked || resolveRuntimeLaunchMode() !== 'managed') return blocked
    try {
      const { manifest } = (await readStartupManifest(this.appRoot)) ?? {}
      if (
        manifest &&
        (manifest.kind === 'first_run' || manifest.kind === 'full_upgrade') &&
        manifest.stage !== 'completed'
      )
        return '安装交接尚未完成，请完成交接后再更新 Runtime。'
      return null
    } catch {
      return '无法核实安装交接记录，请先检查安装。'
    }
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

  /** 手动准备、修复和更新共用占用边界，内部仍复用各服务的启停队列。 */
  async runEnvironmentOperation<T>(operation: () => Promise<T>): Promise<T> {
    this.assertBackendOwnership()
    this.resetDesktopStartup()
    const running = Promise.resolve().then(operation)
    this.environmentOperation = running
    try {
      return await running
    } finally {
      if (this.environmentOperation === running) this.environmentOperation = null
    }
  }

  private cancelledStartup(): InitializationResult {
    return {
      success: false,
      completedStages: [],
      startupBlocked: true,
      code: 'OPERATION_CANCELLED',
      error: '启动已取消',
    }
  }

  /** 取消覆盖 Runtime 对齐、bootstrap 和尚未就绪的 supervise。 */
  stopDesktopStartup(shutdown = false): Promise<void> {
    if (!this.ownsBackend) return Promise.resolve()
    this.shutdownRequested ||= shutdown
    if (this.stopFlight) return this.stopFlight
    this.closing = true
    this.handoffQuery?.abort()
    const deadline = Date.now() + RUNTIME_STOP_TIMEOUT_MS + RUNTIME_KILL_WAIT_MS
    this.stopFlight = (async () => {
      const [result] = await Promise.all([
        this.backendService.stopBackend(),
        this.runtimeService?.shutdown(),
      ])
      if (!result.success) throw new Error(result.error || '无法停止后端')
      const settled = await waitForSettle(
        Promise.allSettled([this.desktopStartup, this.environmentOperation]),
        Math.max(0, deadline - Date.now())
      )
      if (!settled) throw new Error('无法确认运行环境操作已结束，请重试退出。')
      this.desktopStartup = null
      this.desktopState = null
      this.runtimeService = null
      this.closing = this.shutdownRequested
    })().finally(() => {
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
    startBackend: boolean = true,
    requireBusinessReady = false,
    upgrade?: Pick<DesktopStartupPreferences, 'version' | 'initializedVersion'>
  ): Promise<InitializationResult> {
    // 覆盖升级时版本对不上会先走这里：在 Runtime 对齐、bootstrap 之前确认安装程序已结束，
    // 否则会在新旧文件混合的目录上同步源码和依赖。
    const blocked = await installBlockMessage(undefined, upgrade)
    if (this.closing) return this.cancelledStartup()
    if (blocked) {
      this.startupInstallBlock = blocked
      logger.warn(`覆盖安装未确认结束，取消初始化：${blocked}`)
      return {
        success: false,
        completedStages: [],
        failedStage: 'backend',
        startupBlocked: true,
        code: 'STARTUP_INSTALLATION_UNFINISHED',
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

    return this.startBackendStage(onProgress, totalStages, completedStages, requireBusinessReady)
  }

  /** Runtime 链路的后端段：仍由 backendService 起 `backend supervise`。 */
  private async startBackendStage(
    onProgress: InitializationProgressCallback | undefined,
    totalStages: number,
    completedStages: string[],
    requireBusinessReady = false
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
        requireBusinessReady,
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
        startupBlocked: backendResult.startupBlocked,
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
