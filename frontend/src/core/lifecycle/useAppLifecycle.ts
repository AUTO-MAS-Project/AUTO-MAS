// 应用生命周期协调器
// 职责：应用级常驻订阅（生命周期/电源）、经 Runtime 关闭后端、
// 异常断开后的后端自动重启与恢复失败兜底。
// 连接层（host/websocket）只负责连接与分发，后端进程管理与退出决策集中在这里。

import { translate as t } from '@/core/i18n'
import { pluginBatchHandoff } from '@/core/plugins/pluginHandoff'
import { h, ref, type Ref } from 'vue'
import { Button, Modal, notification } from 'ant-design-vue'
import { Service } from '@/api'
import { isRemoteWeb, managesBackendProcess } from '@/core/runtime/environment'
import { beginAnalyticsOperation } from '@/core/telemetry/analytics'
import type { AnalyticsEventProps } from '@/core/telemetry/analyticsTypes'
import type { FrontendCloseRequest } from '@/core/lifecycle/appLifecycle'
import { useAppClosing } from '@/core/lifecycle/useAppClosing'
import { cancelAppClose, prepareAppClose } from '@/core/lifecycle/appCloseGuards'
import { useUpdateChecker } from '@/core/update/useUpdateChecker'
import { confirmCloseIfRunningTasks, hasRunningTasks } from '@/core/tasks/useQueueCloseConfirmation'
import {
  cancelBackgroundInitCheck,
  checkBackgroundInit,
} from '@/core/services/backgroundInitNotice'
import { realtimeSnapshotApi } from '@/core/services/realtimeSnapshotApi'
import {
  bootstrapResidentResources,
  disposeResidentResources,
} from '@/core/websocket/residentResources'
import {
  connect,
  connectionState,
  onConnected,
  onDisconnected,
  onReconnectCycleFailed,
  reconnectNow,
  scheduleReconnect,
  shutdown as shutdownConnection,
  stopReconnect,
} from '@/core/websocket/connection'
import { subscribe, unsubscribe } from '@/core/websocket/subscriptions'
import {
  WS_BACKEND_SHUTDOWN_READY,
  WS_CLOSE_CODE_REPLACED,
  WS_FRONTEND_CLOSE_REQUESTED,
  WS_FRONTEND_RESTART_REQUESTED,
  WS_ID_MAIN,
  WS_POWER_COUNTDOWN_CANCELLED,
  WS_POWER_COUNTDOWN_UPDATED,
  type WSDisconnectEvent,
  type WSPowerCountdownData,
} from '@/core/websocket/types'

const logger = window.electronAPI.getLogger('应用生命周期')

// ==================== 常量 ====================

// 后端自动重启：时间窗内累计达到上限即进入恢复失败终态。不能按「重新连上就清零」计数：
// 后端能接受 WS 随即崩溃时，每次恢复都会先连上再断开，计数永远到不了上限，变成无限重启
const MAX_BACKEND_RESTART_ATTEMPTS = 3
const BACKEND_RESTART_WINDOW_MS = 600000
const RESTART_DELAY = 2000
// 一轮重连失败后，后端进程仍存活时的下一轮延迟
const NEXT_CYCLE_DELAY = 30000
const DEV_MODE_RETRY_DELAY = 3000
// 有意重启后端期间一轮重连失败后的下一轮延迟：更新流程随时可能把后端拉起来，
// 等满 NEXT_CYCLE_DELAY 只会白白拖长空窗期
const INTENTIONAL_RESTART_RETRY_DELAY = 3000
// 有意重启窗口的兜底时限：更新流程异常中断（初始化页报错停住、用户切走不管）时标志不能
// 永久滞留，否则之后真正的事故也不再提示与自动恢复。按最慢的一次后端更新取上限：
// 拉取源码 + 装依赖可达数分钟
const INTENTIONAL_RESTART_TIMEOUT = 600000
// 倒计时消息停止更新后自动清除展示状态；主连接断开期间只标记连接中断、不清除
const POWER_COUNTDOWN_STALE_MS = 3000
// 断开提示的通知 key：同一次断开只保留一条，重连成功后按 key 收起
const DISCONNECT_NOTICE_KEY = 'app-lifecycle-disconnect'
// 用户保留草稿的回执可能早于重启结束，收起自动恢复提示时要保留手动入口。
const INITIALIZATION_RETRY_NOTICE_KEY = 'app-lifecycle-initialization-retry'
// 被另一个前端窗口接管的提示 key：同样只保留一条，重新连上后收起
const SUPERSEDED_NOTICE_KEY = 'app-lifecycle-superseded'

export type BackendStatus = 'unknown' | 'starting' | 'running' | 'stopped' | 'error'

// ==================== 模块级状态 ====================

let initialized = false
let incidentAnalytics: ReturnType<
  typeof beginAnalyticsOperation<'connection_incident_finished'>
> | null = null
let incidentReason: AnalyticsEventProps['connection_incident_finished']['reason_kind'] = 'other'
let recoveryKind: AnalyticsEventProps['connection_incident_finished']['recovery_kind'] = 'reconnect'
const finishIncidentAnalytics = (
  outcome: AnalyticsEventProps['connection_incident_finished']['outcome']
) => {
  incidentAnalytics?.finish({ outcome, recovery_kind: recoveryKind, reason_kind: incidentReason })
  incidentAnalytics = null
}
let lifecycleDisposers: Array<() => void> = []
let residentSubscriptionIds: string[] = []

// 正常关闭流程状态（权威，优先级最高）
let closePromise: Promise<void> | null = null
// 保存准备可以撤销；只有真正开始关闭后端后，断线才进入禁止重连的终态。
let backendClosing = false
let closeSequence = 0

// 后端自动重启状态
let restartPromise: Promise<void> | null = null
let disconnectRecoveryPromise: Promise<void> | null = null
let resumeRecoveryPromise: Promise<void> | null = null
// 每次自动重启后端的发起时刻，只保留 BACKEND_RESTART_WINDOW_MS 内的
let backendRestartTimestamps: number[] = []
let automaticRecoveryStopped = false
let closeRestartFailureModal: (() => void) | null = null
let disconnectIncidentShown = false
let closeDisconnectModal: (() => void) | null = null

// 有意重启后端状态：标题栏「更新后端」先关后端，再由初始化流程重新拉起
let intentionalRestartActive = false
let intentionalRestartTimer: number | undefined

// HTTP 快照与同时到达的 WS 事件使用单调序号协调：HTTP 是连接建立时的初始权威状态，
// 但请求发出后到达的 WS 事件必须覆盖该快照，不能被较旧的 HTTP 响应回滚。
let lifecycleSnapshotGeneration = 0
let powerMutationSequence = 0

const backendStatus: Ref<BackendStatus> = ref('unknown')
const powerCountdown: Ref<WSPowerCountdownData | null> = ref(null)
// 倒计时推送因主连接断开而中断：弹窗保留（仍可取消），剩余秒数停在最后一次推送
const powerCountdownDisconnected: Ref<boolean> = ref(false)
// 同一次倒计时只向主进程请求一次警示；结束或取消时撤回，避免窗口永久置顶
let powerWarningRaised = false

let powerCountdownStaleTimer: number | undefined

const delay = (ms: number): Promise<void> => new Promise(resolve => window.setTimeout(resolve, ms))

const isClosing = (): boolean => backendClosing

// 计划内的后端重启窗口期：断开是预期的，既不提示也不自行恢复
const isIntentionalRestart = (): boolean => intentionalRestartActive || !!pluginBatchHandoff.value

// ==================== 常驻订阅 ====================

const handleShutdownReady = (): void => {
  // 仅在本次关闭流程期间生效：第三方（如 Koishi 远程命令）触发的 /close
  // 也会广播 ready，不能留下陈旧标志影响之后真正的关闭流程
  if (!isClosing()) {
    // 有意重启期间后端也会播报 ready，单独记一条日志，避免排查时误判成意外断开
    logger.info(
      isIntentionalRestart()
        ? '收到 backend.shutdown.ready（后端有意重启期间，忽略）'
        : '收到 backend.shutdown.ready（非关闭流程期间，忽略）'
    )
    return
  }
  logger.info('收到 backend.shutdown.ready，后端清理完成')
}

const handleCloseRequested = (restart = false, request: FrontendCloseRequest = {}): void => {
  // 自有后端的 WS 消息不是退出授权；只有主进程能接手已核验的退出凭证。
  if (managesBackendProcess() || isClosing()) return
  logger.info(
    restart
      ? '收到后端重启请求 frontend.restart.requested，收尾后重启应用'
      : '收到后端关闭请求 frontend.close.requested，前端开始退出'
  )
  // 后端可接管仍在保存的 renderer 退出；迟到的旧准备结果不得干扰新流程。
  const sequence = ++closeSequence
  closePromise = runBackendRequestedClose(restart, request).catch(error =>
    restoreFailedClose(sequence, error)
  )
}

const armPowerCountdownStaleTimer = (): void => {
  powerCountdownStaleTimer = window.setTimeout(() => {
    powerCountdownStaleTimer = undefined
    if (connectionState().value !== 'open') {
      // 断开期间收不到逐秒推送，不代表倒计时已结束：保留弹窗给用户留取消入口，
      // 标记连接中断后继续观察，重新连上后由快照或新推送接管
      powerCountdownDisconnected.value = true
      armPowerCountdownStaleTimer()
      return
    }
    // 连接正常而更新停止（已执行或已结束）：清除展示状态
    powerCountdown.value = null
    powerCountdownDisconnected.value = false
    dismissPowerWarning()
  }, POWER_COUNTDOWN_STALE_MS)
}

/**
 * 请求主进程把窗口拉到最前并临时置顶。
 * 光靠窗口 focus() 会被 Windows 的前台锁定挡下，用户很容易错过即将执行的电源操作。
 */
const raisePowerWarning = (): void => {
  if (powerWarningRaised) return
  powerWarningRaised = true
  const request = window.electronAPI?.powerWarningStart?.()
  void request?.catch(error => {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.warn(`请求窗口置顶失败: ${errorMsg}`)
  })
}

/** 撤回置顶（倒计时结束、已取消，或推送中断后按超时清除时调用）。 */
const dismissPowerWarning = (): void => {
  if (!powerWarningRaised) return
  powerWarningRaised = false
  const request = window.electronAPI?.powerWarningEnd?.()
  void request?.catch(error => {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.warn(`撤回窗口置顶失败: ${errorMsg}`)
  })
}

const handlePowerCountdownUpdated = (data: WSPowerCountdownData): void => {
  powerMutationSequence++
  powerCountdown.value = data
  powerCountdownDisconnected.value = false
  raisePowerWarning()
  if (powerCountdownStaleTimer !== undefined) {
    window.clearTimeout(powerCountdownStaleTimer)
  }
  armPowerCountdownStaleTimer()
}

const handlePowerCountdownCancelled = (): void => {
  powerMutationSequence++
  logger.info('电源倒计时已取消')
  if (powerCountdownStaleTimer !== undefined) {
    window.clearTimeout(powerCountdownStaleTimer)
    powerCountdownStaleTimer = undefined
  }
  powerCountdown.value = null
  powerCountdownDisconnected.value = false
  dismissPowerWarning()
}

/**
 * 经 HTTP 取消电源倒计时，成功后立即在本地清除展示状态。
 * 主连接断开期间后端回发的 power.countdown.cancelled 收不到，不能只等它来关弹窗。
 * 请求失败时向调用方抛出，展示状态不变。
 */
const cancelPowerCountdown = async (): Promise<void> => {
  await Service.cancelPowerTaskApiDispatchCancelPowerPost()
  handlePowerCountdownCancelled()
}

const refreshLifecycleSnapshots = async (): Promise<void> => {
  const generation = ++lifecycleSnapshotGeneration
  const powerSequenceAtStart = powerMutationSequence

  try {
    const snapshot = await realtimeSnapshotApi.getPowerCountdown()
    if (generation !== lifecycleSnapshotGeneration || isClosing()) return

    // 请求期间有更新/取消事件时，WS 后续事件优先，不能被初始快照回滚。
    if (powerMutationSequence === powerSequenceAtStart) {
      if (
        snapshot.active === true &&
        typeof snapshot.operation === 'string' &&
        typeof snapshot.remaining === 'number'
      ) {
        handlePowerCountdownUpdated({
          operation: snapshot.operation,
          remaining: snapshot.remaining,
        })
      } else {
        handlePowerCountdownCancelled()
      }
    }
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.warn(`读取电源倒计时 HTTP 快照失败: ${errorMsg}`)
  }
}

const handleConnected = async (): Promise<void> => {
  finishIncidentAnalytics('recovered')
  // 重新连上（系统恢复后重连、手动重连）说明后端实际可用：撤掉恢复失败终态和它的弹窗。
  // 自动重启计数不在这里清零，按时间窗累计
  dismissRestartFailure()
  backendStatus.value = 'running'
  endIntentionalBackendRestart('后端已重新连上')
  dismissDisconnectIncident()
  // 后台初始化（主定时器等）失败时 UI 其余部分照常可用，只能靠这里提示出来
  void checkBackgroundInit()
  await refreshLifecycleSnapshots()
}

// ==================== 正常关闭流程 ====================

const queryBackendRunning = async (): Promise<boolean | null> => {
  try {
    const status = await window.electronAPI?.backendStatus?.()
    if (typeof status?.isRunning === 'boolean') {
      return status.isRunning
    }
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.warn(`查询后端进程状态失败: ${errorMsg}`)
  }
  return null
}

/**
 * 只请求 Electron 核验本次退出再经 Runtime 停止。renderer 不直接请求 /close，
 * 也不用连接断开作为成功信号。
 */
const stopBackendViaRuntime = async (): Promise<boolean> => {
  const result = await window.electronAPI?.appStopBackendForQuit?.()
  if (result?.stoppedWaiting) {
    if (result.stoppedWaiting === 'timeout')
      notification.warning({ message: t('bootstrap.comp.backupWaitTimeout') })
    return false
  }
  if (!result?.success) throw new Error(result?.error ?? '受控退出 IPC 不可用')
  logger.info('Runtime 已确认后端关闭')
  return true
}

const restoreFailedClose = async (sequence: number, error?: unknown): Promise<void> => {
  if (sequence !== closeSequence) return
  if (error !== undefined) {
    logger.error(`关闭流程未完成: ${error instanceof Error ? error.message : String(error)}`)
    notification.warning({ message: t('bootstrap.desktopSession.closeFailed') })
  }
  const wasClosing = backendClosing
  try {
    cancelAppClose()
    await window.electronAPI?.appCancelQuit?.()
  } catch (cancelError) {
    logger.warn(`撤销退出失败: ${String(cancelError)}`)
  } finally {
    if (sequence === closeSequence) {
      backendClosing = false
      closePromise = null
      useAppClosing().hideClosingOverlay()
      if (wasClosing) scheduleReconnect(RESTART_DELAY)
    }
  }
}

/** 释放所有常驻订阅、连接事件和 Electron 生命周期监听器（幂等）。 */
export function disposeAppLifecycle(): void {
  if (!initialized && lifecycleDisposers.length === 0 && residentSubscriptionIds.length === 0) {
    return
  }

  initialized = false
  lifecycleSnapshotGeneration++
  for (const dispose of lifecycleDisposers.splice(0).reverse()) {
    try {
      dispose()
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.warn(`释放生命周期监听器失败: ${errorMsg}`)
    }
  }
  for (const subscriptionId of residentSubscriptionIds.splice(0)) {
    unsubscribe(subscriptionId)
  }
  disposeResidentResources()
  cancelBackgroundInitCheck()
  if (powerCountdownStaleTimer !== undefined) {
    window.clearTimeout(powerCountdownStaleTimer)
    powerCountdownStaleTimer = undefined
  }
  // 释放后不再有倒计时推送，别把窗口留在置顶状态
  dismissPowerWarning()
  endIntentionalBackendRestart('生命周期协调器释放')
  dismissDisconnectIncident()
  // 4 小时更新检查是应用级定时器，跟着生命周期一起停，不绑任何页面
  useUpdateChecker().stopPolling()
  logger.info('应用生命周期协调器已释放')
}

const finishRendererExit = async (reason: string): Promise<void> => {
  shutdownConnection(reason)
  disposeAppLifecycle()
  try {
    await window.electronAPI?.appQuit?.()
  } catch (error) {
    // 后端已确认退出；丢失 renderer 的最终信号由主进程本地收尾。
    logger.warn(`通知主进程结束退出失败: ${String(error)}`)
  }
}

const beginCloseFlow = (): void => {
  backendClosing = true
  useAppClosing().showClosingOverlay()
  stopReconnect()
  endIntentionalBackendRestart('进入关闭流程')
  dismissDisconnectIncident()
}

const runCloseFlow = async (sequence: number): Promise<void> => {
  beginCloseFlow()
  if (!managesBackendProcess()) {
    await finishRendererExit('前端退出，保留外部后端')
    return
  }
  if (!(await stopBackendViaRuntime())) return restoreFailedClose(sequence)
  await finishRendererExit('应用关闭')
}

const runBackendRequestedClose = async (
  restart: boolean,
  request: FrontendCloseRequest
): Promise<void> => {
  window.electronAPI?.appObserveBackendClose?.(request)
  beginCloseFlow()
  if (restart) await window.electronAPI?.appRestartOnQuit?.()
  await finishRendererExit(restart ? '后端请求重启' : '后端请求关闭')
}

/** 退出并关闭后端；重复请求共享同一流程。 */
export function closeApp(): Promise<void> {
  if (closePromise) return closePromise
  const sequence = ++closeSequence
  closePromise = (async () => {
    let prepared = false
    let preparationToken: number | null | undefined
    try {
      // 主进程只允许在页面保存并获得明确同意后启动退出预检。
      preparationToken = await window.electronAPI?.appPrepareQuit?.()
      if (preparationToken !== null) prepared = await prepareAppClose()
      if (sequence !== closeSequence) return
      if (prepared && preparationToken !== undefined && preparationToken !== null) {
        prepared = (await window.electronAPI?.appConfirmQuit?.(preparationToken)) === true
        if (!prepared)
          notification.warning({ message: t('bootstrap.comp.closePreparationTimedOut') })
      }
    } catch (error) {
      prepared = false
      logger.error(`退出前保存失败: ${error instanceof Error ? error.message : String(error)}`)
    }
    if (sequence !== closeSequence) return
    if (!prepared) {
      await restoreFailedClose(sequence)
      return
    }
    await runCloseFlow(sequence)
  })().catch(error => restoreFailedClose(sequence, error))
  return closePromise
}

// ==================== 异常断开与自动恢复 ====================

const stopAutomaticRecovery = (): void => {
  finishIncidentAnalytics('recovery_stopped')
  automaticRecoveryStopped = true
  backendStatus.value = 'error'
  stopReconnect()
}

const showRestartFailureModal = (): void => {
  // 达到恢复失败上限：仅提示一次，提供重启应用兜底
  if (automaticRecoveryStopped) return
  stopAutomaticRecovery()

  const modal = Modal.error({
    title: t('bootstrap.misc.couldNotRecoverBackend'),
    content: t('bootstrap.misc.backendStillCannotConnect'),
    okText: t('bootstrap.misc.restartApp'),
    onOk: () => {
      // 主进程还可能需要用户确认；只有退出已开始才显示遮罩。
      if (window.electronAPI?.appRestart) {
        window.electronAPI.appRestart()
      } else if (window.electronAPI?.windowClose) {
        window.electronAPI.windowClose()
      } else {
        window.location.reload()
      }
    },
  })
  if (modal && typeof modal.destroy === 'function') {
    closeRestartFailureModal = () => modal.destroy()
  }
}

const dismissRestartFailure = (): void => {
  automaticRecoveryStopped = false
  closeRestartFailureModal?.()
  closeRestartFailureModal = null
}

/** 清掉时间窗外的记录，返回窗口内已发起的自动重启次数 */
const countRecentBackendRestarts = (): number => {
  const windowStart = Date.now() - BACKEND_RESTART_WINDOW_MS
  backendRestartTimestamps = backendRestartTimestamps.filter(startedAt => startedAt > windowStart)
  return backendRestartTimestamps.length
}

const restartBackendFlow = (): Promise<void> => {
  // 单飞行：断开、重连周期失败和系统恢复只能共享同一个后端重启流程。
  // 关闭流程具有最高优先级，任何异步步骤后都会重新检查并退出。
  if (restartPromise) return restartPromise
  if (automaticRecoveryStopped || isClosing()) return Promise.resolve()
  if (isIntentionalRestart()) {
    // 后端由更新流程负责拉起：这里再起一个会与它抢同一个进程（停止后再启动）
    logger.info('后端有意重启进行中，跳过自动恢复')
    return Promise.resolve()
  }
  if (!managesBackendProcess()) {
    logger.info('外部后端由开发者管理，继续重连')
    scheduleReconnect(DEV_MODE_RETRY_DELAY)
    return Promise.resolve()
  }
  if (countRecentBackendRestarts() >= MAX_BACKEND_RESTART_ATTEMPTS) {
    showRestartFailureModal()
    return Promise.resolve()
  }

  const run = async (): Promise<void> => {
    recoveryKind = 'backend_restart'
    backendRestartTimestamps.push(Date.now())
    backendStatus.value = 'starting'
    logger.warn(
      `尝试恢复后端服务 (${BACKEND_RESTART_WINDOW_MS / 60000} 分钟内第 ${backendRestartTimestamps.length} 次)`
    )

    try {
      let result: { success: boolean; error?: string; logs?: string; code?: string } | undefined
      if (window.electronAPI?.backendRestart) {
        result = await window.electronAPI.backendRestart('recovery')
      } else {
        await window.electronAPI?.stopBackend?.()
        if (isClosing()) return
        result = await window.electronAPI?.startBackend?.()
      }
      if (isClosing()) return

      if (result?.success === false && result.code === 'OPERATION_CANCELLED') {
        // 拒绝启动方案或选择留在编辑器后，等待用户手动重试。
        stopAutomaticRecovery()
        dismissAutomaticRecoveryNotice()
        return
      }
      if (!result?.success) {
        backendStatus.value = 'error'
        logger.error(`后端恢复失败: ${result?.error ?? '未知错误'}`)
        if (countRecentBackendRestarts() >= MAX_BACKEND_RESTART_ATTEMPTS) {
          showRestartFailureModal()
        } else if (!isClosing()) {
          scheduleReconnect(RESTART_DELAY)
        }
        return
      }

      logger.info('后端恢复成功，原子替换 WebSocket 连接')
      backendStatus.value = 'running'
      await delay(RESTART_DELAY)
      if (isClosing()) return
      const connected = await reconnectNow('后端恢复完成')
      if (!connected && !isClosing()) {
        backendStatus.value = 'error'
        scheduleReconnect(RESTART_DELAY)
      }
    } catch (error) {
      backendStatus.value = 'error'
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`后端恢复异常: ${errorMsg}`)
      if (countRecentBackendRestarts() >= MAX_BACKEND_RESTART_ATTEMPTS) {
        showRestartFailureModal()
      } else if (!isClosing()) {
        scheduleReconnect(RESTART_DELAY)
      }
    }
  }

  restartPromise = run().finally(() => {
    restartPromise = null
  })
  return restartPromise
}

// ==================== 后端有意重启 ====================
// 标题栏「更新后端」会先关掉后端，再由初始化流程拉源码、装依赖并重新拉起它。
// 这段窗口期内的断开是计划内的，不该走事故路径：提示会出现在用户自己点的更新流程里，
// 自动恢复更会 taskkill 后抢着起一个后端，与初始化流程争同一个进程。
// 判据必须是显式标志而不是「多久内恢复」：更新耗时从几秒到几分钟不等。

/**
 * 进入有意重启窗口。调用方必须在流程未能走到「后端重新连上」时调用
 * {@link endIntentionalBackendRestart}；两者都没发生时由超时兜底解除。
 *
 * @param reason 记入日志的触发原因
 */
export function beginIntentionalBackendRestart(reason: string): void {
  incidentAnalytics = null
  if (intentionalRestartTimer !== undefined) window.clearTimeout(intentionalRestartTimer)
  intentionalRestartActive = true
  intentionalRestartTimer = window.setTimeout(() => {
    intentionalRestartTimer = undefined
    if (!intentionalRestartActive) return
    intentionalRestartActive = false
    logger.warn('后端有意重启窗口超时未结束，恢复断开提示与自动恢复')
  }, INTENTIONAL_RESTART_TIMEOUT)
  logger.info(`进入后端有意重启窗口: ${reason}`)
}

/**
 * 结束有意重启窗口，恢复正常的断开提示与自动恢复。幂等。
 *
 * @param reason 记入日志的结束原因
 */
export function endIntentionalBackendRestart(reason: string): void {
  if (intentionalRestartTimer !== undefined) {
    window.clearTimeout(intentionalRestartTimer)
    intentionalRestartTimer = undefined
  }
  if (!intentionalRestartActive) return
  intentionalRestartActive = false
  logger.info(`结束后端有意重启窗口: ${reason}`)
}

// ==================== 断开提示 ====================
// 断开先只给右上角非阻塞通知：后端偶发抖动或 Electron 主动重启后端时几秒即恢复，
// 一断开就弹阻塞式模态框只是噪音。生产模式仅在整轮重连失败后才升级为模态框；
// 开发模式后端由开发者手动重启，属于常规操作，始终不弹模态框。

const showDisconnectNotice = (event: WSDisconnectEvent): void => {
  if (disconnectIncidentShown) return
  incidentAnalytics = beginAnalyticsOperation('connection_incident_finished')
  recoveryKind = 'reconnect'
  incidentReason =
    event.code === 1000
      ? 'normal'
      : event.code === 1006
        ? 'abnormal'
        : event.code === 1008
          ? 'policy'
          : [1001, 1011, 1012, 1013].includes(event.code)
            ? 'server'
            : 'other'
  disconnectIncidentShown = true
  logger.error(`主 WebSocket 异常断开: code=${event.code}, reason=${event.reason || '无'}`)
  notification.warning({
    key: DISCONNECT_NOTICE_KEY,
    message: t('bootstrap.misc.lostConnectionBackend'),
    description: t(
      isRemoteWeb
        ? 'bootstrap.misc.remoteBackendReconnecting'
        : !managesBackendProcess()
          ? 'bootstrap.misc.devBackendReconnecting'
          : 'bootstrap.misc.checkingBackendRecoveringAutomatically'
    ),
    // 持续到重连成功或关闭流程开始时按 key 收起，不自动消失
    duration: null,
  })
}

const dismissAutomaticRecoveryNotice = (): void => {
  disconnectIncidentShown = false
  notification.close(DISCONNECT_NOTICE_KEY)
  closeDisconnectModal?.()
  closeDisconnectModal = null
}

// 用户保留草稿时后端可能已停止，允许处理完草稿后再回到初始化页。
export function offerInitializationRetry(recover: () => Promise<boolean>): void {
  if (isClosing()) return
  const onClick = async () => {
    if (await recover()) notification.close(INITIALIZATION_RETRY_NOTICE_KEY)
  }
  notification.warning({
    key: INITIALIZATION_RETRY_NOTICE_KEY,
    message: t('bootstrap.misc.lostConnectionBackend'),
    btn: () => h(Button, { onClick }, () => t('bootstrap.i18n.recover')),
    duration: null,
  })
}

const escalateDisconnectIncident = (): void => {
  // 只升级由断开事件开启的事故；开发模式与已升级过的事故不重复弹
  if (!disconnectIncidentShown || closeDisconnectModal || !managesBackendProcess()) return
  notification.close(DISCONNECT_NOTICE_KEY)
  const modal = Modal.warning({
    title: t('bootstrap.misc.lostConnectionBackend'),
    content: t('bootstrap.misc.checkingBackendRecoveringAutomatically'),
    okText: t('bootstrap.misc.gotIt'),
  })
  if (modal && typeof modal.destroy === 'function') {
    closeDisconnectModal = () => modal.destroy()
  }
}

const dismissDisconnectIncident = (): void => {
  incidentAnalytics = null
  dismissAutomaticRecoveryNotice()
  notification.close(INITIALIZATION_RETRY_NOTICE_KEY)
  notification.close(SUPERSEDED_NOTICE_KEY)
}

const showSupersededNotice = (event: WSDisconnectEvent): void => {
  // 另一个前端窗口接管了后端主连接（后端以专用关闭码通知）。后端没坏，
  // 连接层也已停止自动重连，所以只给一次非阻塞提示：不弹模态框、不自动重启后端、
  // 不进入恢复流程，否则本窗口会把对方踢掉、两边无限互踢。
  logger.warn(`主连接已被另一个前端窗口接管: code=${event.code}, reason=${event.reason || '无'}`)
  dismissDisconnectIncident()
  notification.info({
    key: SUPERSEDED_NOTICE_KEY,
    message: t('bootstrap.misc.anotherWindowTookOverBackend'),
    description: t('bootstrap.misc.thisWindowStoppedReconnecting'),
    // 本窗口不会自己恢复，提示保留到显式重连成功或关闭流程开始
    duration: null,
  })
}

const recoverAfterDisconnect = (): Promise<void> => {
  if (!managesBackendProcess()) {
    scheduleReconnect(DEV_MODE_RETRY_DELAY)
    return Promise.resolve()
  }
  if (disconnectRecoveryPromise) return disconnectRecoveryPromise
  disconnectRecoveryPromise = (async () => {
    const running = await queryBackendRunning()
    if (isClosing() || automaticRecoveryStopped) return
    if (running === false) await restartBackendFlow()
  })().finally(() => {
    disconnectRecoveryPromise = null
  })
  return disconnectRecoveryPromise
}

const handleDisconnected = (event: WSDisconnectEvent): void => {
  if (isClosing()) {
    // 预检失败后仍能重连；此时不能提前把 WebSocket 标为永久关闭。
    return
  }
  if (event.code === WS_CLOSE_CODE_REPLACED) {
    // 被另一个窗口接管：后端仍在运行，backendStatus 不改，不进入恢复流程
    showSupersededNotice(event)
    return
  }
  if (isIntentionalRestart()) {
    // 计划内重启（标题栏「更新后端」）：后端由更新流程重新拉起，连接层照常自动重连。
    // 这里既不提示也不恢复，否则用户会在自己点的更新流程里看到「与后端失去连接」，
    // 协调器还会 taskkill 后抢着起一个后端。
    logger.info(`后端有意重启期间断开: code=${event.code}，等待更新流程重新拉起后端`)
    backendStatus.value = 'starting'
    return
  }
  if (automaticRecoveryStopped) return
  backendStatus.value = 'stopped'
  showDisconnectNotice(event)
  void recoverAfterDisconnect()
}

const handleReconnectCycleFailed = async (): Promise<void> => {
  if (isClosing() || automaticRecoveryStopped) return
  if (!managesBackendProcess()) {
    scheduleReconnect(DEV_MODE_RETRY_DELAY)
    return
  }
  if (isIntentionalRestart()) {
    // 更新流程可能正在装依赖，耗时远超一轮重连（约 40 秒）：不升级弹窗、不抢着起后端，
    // 只缩短下一轮间隔，后端一起来就能连上
    logger.info('后端有意重启进行中，本轮重连失败后继续等待')
    scheduleReconnect(INTENTIONAL_RESTART_RETRY_DELAY)
    return
  }
  // 一整轮重连都没连上，才把非阻塞通知升级为模态框
  escalateDisconnectIncident()

  const running = await queryBackendRunning()
  // IPC 查询期间关闭流程可能已开始：重查后再决策，避免在关闭态重建重连计时器
  // 或触发自动重启（与 taskkill 互斥）
  if (isClosing() || automaticRecoveryStopped) return

  if (running === false) {
    await restartBackendFlow()
  } else {
    // 后端进程存活或状态未知：延迟后继续下一轮重连
    logger.warn('后端进程仍在运行或状态未知，稍后继续重连')
    scheduleReconnect(NEXT_CYCLE_DELAY)
  }
}

const handleSystemResume = (): Promise<void> => {
  if (resumeRecoveryPromise) return resumeRecoveryPromise
  resumeRecoveryPromise = (async () => {
    if (isClosing() || isIntentionalRestart()) return
    const telemetry = beginAnalyticsOperation('system_resume_recovery_finished')
    let recovery_kind: 'reconnect' | 'backend_restart' = 'reconnect'
    try {
      logger.info('检测到系统恢复，检查后端和主 WebSocket')

      let running = await queryBackendRunning()
      let httpReachable = false
      try {
        await Service.getWsMetaApiCoreWsMetaGet()
        httpReachable = true
      } catch (error) {
        const errorMsg = error instanceof Error ? error.message : String(error)
        logger.warn(`系统恢复后 ws_meta 检查失败: ${errorMsg}`)
      }
      if (isClosing() || isIntentionalRestart()) return
      if (!httpReachable && managesBackendProcess()) {
        try {
          const status = await window.electronAPI?.backendStatus?.(true)
          if (typeof status?.isRunning === 'boolean') running = status.isRunning
          httpReachable = status?.isRunning === true && status.healthy === true
        } catch (error) {
          logger.warn(`系统恢复后后端健康检查失败: ${String(error)}`)
        }
      }
      if (isClosing() || isIntentionalRestart()) return

      if (running === false || !httpReachable) {
        // 已处于恢复失败终态时 restartBackendFlow 直接返回：终态只停自动重启，弹窗保留
        recovery_kind = managesBackendProcess() ? 'backend_restart' : 'reconnect'
        await restartBackendFlow()
        return
      }

      // 后端确实可达：终态下也照常重连，连上后由 handleConnected 撤掉终态与失败弹窗，
      // 不能让「仍无法连接」的弹窗留在已经恢复的应用上
      await reconnectNow('系统从睡眠恢复')
    } finally {
      telemetry.finish({
        recovery_kind,
        outcome: isClosing()
          ? 'cancelled'
          : connectionState().value === 'open'
            ? 'success'
            : 'unknown',
      })
    }
  })().finally(() => {
    resumeRecoveryPromise = null
  })
  return resumeRecoveryPromise
}

// ==================== 初始化与连接 ====================

/**
 * 初始化生命周期协调器：注册应用级常驻订阅与连接事件监听。
 * 幂等；必须在建立 WebSocket 连接前调用，重连不会重复注册，页面切换不会取消。
 */
export function initializeAppLifecycle(): void {
  if (initialized) return

  // 所有应用级业务订阅都必须早于主连接建立；该入口覆盖初始化向导、正常进入和手动连接。
  bootstrapResidentResources()
  initialized = true

  // 先注册所有应用级常驻订阅，再允许建立连接；所有监听器都有明确释放函数。
  residentSubscriptionIds = [
    subscribe({ id: WS_ID_MAIN, type: WS_BACKEND_SHUTDOWN_READY }, () => handleShutdownReady()),
    subscribe({ id: WS_ID_MAIN, type: WS_FRONTEND_CLOSE_REQUESTED }, message =>
      handleCloseRequested(false, message.data)
    ),
    subscribe({ id: WS_ID_MAIN, type: WS_FRONTEND_RESTART_REQUESTED }, message =>
      handleCloseRequested(true, message.data)
    ),
    subscribe({ id: WS_ID_MAIN, type: WS_POWER_COUNTDOWN_UPDATED }, message =>
      handlePowerCountdownUpdated(message.data)
    ),
    subscribe({ id: WS_ID_MAIN, type: WS_POWER_COUNTDOWN_CANCELLED }, () =>
      handlePowerCountdownCancelled()
    ),
  ]

  lifecycleDisposers = [
    onConnected(handleConnected),
    onDisconnected(handleDisconnected),
    onReconnectCycleFailed(() => {
      void handleReconnectCycleFailed()
    }),
  ]

  const observePluginBatch = (state: { phase: string; operationId?: string }) => {
    if (!state.operationId) return
    if (state.phase === 'handoff' || state.phase === 'repair') {
      pluginBatchHandoff.value = state.operationId
      return
    }
    if (pluginBatchHandoff.value !== state.operationId) return
    pluginBatchHandoff.value = undefined
    if (!isClosing() && connectionState().value !== 'open') void reconnectNow('插件变更交接结束')
  }
  let receivedPluginBatchEvent = false
  const disposePluginBatch = window.electronAPI?.onPluginBatch?.(state => {
    receivedPluginBatchEvent = true
    observePluginBatch(state)
  })
  if (disposePluginBatch) {
    void window.electronAPI
      ?.pluginBatchStatus?.()
      .then(result => {
        if (!receivedPluginBatchEvent) observePluginBatch(result.snapshot)
      })
      .catch(() => {})
    lifecycleDisposers.push(() => {
      disposePluginBatch()
      pluginBatchHandoff.value = undefined
    })
  }

  const disposeSystemResume = window.electronAPI?.onSystemResume?.(() => {
    void handleSystemResume()
  })
  if (disposeSystemResume) lifecycleDisposers.push(disposeSystemResume)

  const disposeCloseRequested = window.electronAPI?.onAppCloseRequested?.(confirmRunningTasks => {
    void (async () => {
      if (confirmRunningTasks && hasRunningTasks()) {
        if (!(await window.electronAPI?.appWaitForQuitConfirmation?.())) return
        await window.electronAPI?.windowFocus?.()
        if (!(await confirmCloseIfRunningTasks())) {
          await window.electronAPI?.appCancelQuit?.()
          return
        }
      }
      await closeApp()
    })().catch(async error => {
      logger.error(`处理关闭请求失败: ${error instanceof Error ? error.message : String(error)}`)
      await window.electronAPI?.appCancelQuit?.()
    })
  })
  if (disposeCloseRequested) lifecycleDisposers.push(disposeCloseRequested)

  // 防止极端启动竞态：如果调用者在连接刚 open 后才完成初始化，立即补一次快照。
  if (connectionState().value === 'open') void handleConnected()

  logger.info('应用生命周期协调器已初始化')
}

/**
 * 建立主 WebSocket 连接，失败时按间隔重试。
 * 用于启动流程；连接失败不抛异常（初始化容错由调用方决定）。
 */
export async function connectWithRetry(
  attempts: number = 3,
  retryDelayMs: number = 2000
): Promise<boolean> {
  initializeAppLifecycle()

  for (let attempt = 1; attempt <= attempts; attempt++) {
    try {
      const connected = await connect()
      if (connected) {
        backendStatus.value = 'running'
        return true
      }
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.warn(`第 ${attempt} 次连接异常: ${errorMsg}`)
    }
    if (attempt < attempts) {
      await delay(retryDelayMs)
    }
  }
  logger.warn(`WebSocket 连接失败，已重试 ${attempts} 次`)
  return false
}

/** 手动重连（devtools/恢复入口） */
export async function manualReconnect(): Promise<boolean> {
  if (isClosing()) return false
  recoveryKind = 'manual'
  stopReconnect()
  // 连同失败弹窗一起撤掉，否则再次进入终态时旧弹窗失去句柄、叠在新弹窗下
  dismissRestartFailure()
  // 用户显式介入：重新给自动恢复完整的次数
  backendRestartTimestamps = []
  const connected = await reconnectNow('用户手动重连')
  if (connected) backendStatus.value = 'running'
  return connected
}

export function useAppLifecycle() {
  return {
    initializeAppLifecycle,
    disposeAppLifecycle,
    connectWithRetry,
    closeApp,
    manualReconnect,
    backendStatus,
    powerCountdown,
    powerCountdownDisconnected,
    cancelPowerCountdown,
    connectionState: connectionState(),
  }
}
