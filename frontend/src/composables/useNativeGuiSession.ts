import type { ConfigOperation } from './scriptConfig'
import { GetService, TaskMode, TaskStatusOut, type TaskCreateOut } from '@/api'
import {
  requestTaskStart,
  stopNativeConfig,
  type NativeConfigStopAction,
} from '@/composables/useTaskApi'
// 原生设置会话通用实现（原生 GUI 配置 / 只读查看）
import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import { useWebSocket } from '@/composables/useWebSocket'
import { suppressTaskCompletionFeedback } from '@/composables/taskFeedbackSuppression'
import { configEditorTaskRef } from '@/composables/configEditorTaskOwnership'
import { showConfigDiscardWarning } from '@/utils/configSessionDiscard'
import {
  WS_TASK_COMPLETED,
  WS_TASK_CONFIG_DISCARDED,
  WS_TASK_NOTICE,
} from '@/services/websocket/types'

/**
 * 原生设置会话：打开原生 GUI 并遮罩等待，保存后结束会话。
 * 专项提供启动参数、日志名与 i18n 词条，页面直接解构
 * 通用状态即可（专项需要脚本前缀命名时用薄包装 re-export，见各 use*GuiSession）。
 *
 * 会话负责进程生命周期（WebSocket 订阅、遮罩、30 分钟超时自动保存、卸载
 * 清理）；配置的下发与回写由 ScriptConfig 任务完成。
 *
 * 查看会话（viewOnly）：只读预览（如「查看历史备份」），不显示保存入口，
 * 超时静默关闭；任务结束不回写 MAS 配置。
 */
export function useNativeGuiSession(options: {
  loggerName: string
  keys: {
    stopFailed: string
    startFailed: string
    viewStartFailed?: string
    /** WS 错误通知的正文词条（{p0} 为后端错误消息） */
    setupFailed: string
    opening: string
    viewOpening: string
    timeoutWarn: string
    saved: string
    saveFailed: string
  }
}) {
  const { t } = useI18n()
  const { subscribe, unsubscribe } = useWebSocket()
  const keys = options.keys

  const logger = window.electronAPI.getLogger(options.loggerName)

  const configLoading = ref(false)
  const subscriptionIds = ref<string[]>([])
  const taskId = configEditorTaskRef()
  const showConfigMask = ref(false)
  const showViewMask = ref(false)
  const currentSessionViewOnly = ref(false)
  const stopping = ref(false)
  let startingPromise: Promise<boolean> | null = null
  let shortenStartWait: (() => void) | null = null
  let unclaimedCleanup: Promise<void> | null = null
  let stoppingPromise: Promise<boolean> | null = null
  let savingPromise: Promise<void> | null = null
  let keepFailedSession = false
  let keepDiscardFrames = false
  // 本次会话的改动是否已被后端丢弃（原因见后端 WSTaskConfigDiscardedData）
  let discardedReason: string | null = null
  let sessionFailed = false

  // 原生设置会话超时自动保存的时长与提前提醒的提前量（避免无预告直接中断会话）
  const SESSION_TIMEOUT_MS = 30 * 60 * 1000
  const SESSION_WARNING_ADVANCE_MS = 30 * 1000
  // 启动请求未返回时，离页只短暂等待，迟到的任务按实际 UUID 收尾。
  const SESSION_WAIT_MS = 65 * 1000
  const SESSION_LEAVE_WAIT_MS = 8000
  // 停止响应返回后，再给后端已写出的 WebSocket 帧留一个回合，避免「已保存」
  // 提示抢先于「改动被丢弃」弹窗（后端在停止响应前就发出了丢弃帧）
  const DISCARD_FRAME_GRACE_MS = 300

  let configTimeout: number | null = null
  let warningTimeout: number | null = null

  // keepSubscriptions=true 时保留订阅：丢弃帧先于停止响应发出，但到达顺序不保证，
  // 保存流程要等完这一回合才能判断该不该提示「已保存」。
  const clearSession = (keepSubscriptions = false) => {
    if (!keepSubscriptions) {
      subscriptionIds.value.forEach(unsubscribe)
      subscriptionIds.value = []
    }
    taskId.value = null
    showConfigMask.value = false
    showViewMask.value = false
    if (configTimeout) {
      window.clearTimeout(configTimeout)
      configTimeout = null
    }
    if (warningTimeout) {
      window.clearTimeout(warningTimeout)
      warningTimeout = null
    }
  }

  const stopSession = (
    keepOnFailure = false,
    keepSubscriptions = false,
    action: NativeConfigStopAction = 'close'
  ): Promise<boolean> => {
    // 先等前台启动。创建请求仍未返回时，启动流程会把迟到的会话交给后台收尾。
    if (startingPromise) {
      const pending = startingPromise
      return Promise.resolve()
        .then(() => {
          shortenStartWait?.()
          return pending
        })
        .then(() => stopSession(keepOnFailure, keepSubscriptions, action))
    }
    if (stoppingPromise) {
      keepFailedSession ||= keepOnFailure
      keepDiscardFrames ||= keepSubscriptions
      return stoppingPromise
    }
    const currentTaskId = taskId.value
    if (!currentTaskId) {
      clearSession(keepDiscardFrames)
      return Promise.resolve(true)
    }
    keepFailedSession = keepOnFailure
    keepDiscardFrames = keepSubscriptions
    stopping.value = true
    stoppingPromise = Promise.resolve().then(async () => {
      try {
        const response = await stopNativeConfig(currentTaskId, action)
        if (response.code !== 200) {
          throw new Error(response.message || t(keys.stopFailed))
        }
        clearSession(keepDiscardFrames)
        return true
      } catch (e) {
        logger.error(e instanceof Error ? e.message : String(e))
        // 任一等待者要求保留失败会话，就保留现场供重试，不能由另一调用者清空。
        if (!keepFailedSession) clearSession()
        return false
      } finally {
        stopping.value = false
        stoppingPromise = null
        if (taskId.value) keepDiscardFrames = false
      }
    })
    return stoppingPromise
  }

  async function claimSession(pending: Promise<TaskCreateOut>) {
    let startTimeout: number | undefined
    let leaveTimeout: number | undefined
    try {
      const response = await Promise.race([
        pending,
        new Promise<null>(resolve => {
          const detach = () => resolve(null)
          startTimeout = window.setTimeout(detach, SESSION_WAIT_MS)
          shortenStartWait = () => {
            leaveTimeout ??= window.setTimeout(detach, SESSION_LEAVE_WAIT_MS)
          }
        }),
      ])
      if (response) return response

      // 离页可以继续；原请求恢复后只关闭它关联的会话，不挂遮罩或保存未认领的配置。
      unclaimedCleanup = pending
        .then(async result => {
          if (result.code !== 200 || !result.taskId) return
          const stopped = await stopNativeConfig(
            result.taskId,
            'close',
            Date.now() + SESSION_TIMEOUT_MS
          )
          if (stopped.code !== 200) throw new Error(stopped.message || t(keys.stopFailed))
        })
        .catch(error => logger.warn(`原生配置会话收尾失败: ${String(error)}`))
        .finally(() => {
          unclaimedCleanup = null
        })
      throw new Error(t('core.plugins.outcomeUnknown'))
    } finally {
      shortenStartWait = null
      window.clearTimeout(startTimeout)
      window.clearTimeout(leaveTimeout)
    }
  }

  function startConfig(
    scriptId: string,
    userId: string,
    operation: ConfigOperation,
    plan?: { id: string; day: string }
  ): Promise<boolean> {
    const viewOnly = operation === 'view'
    // 同一页面只持有一条会话；收尾帧窗口结束前也不覆盖旧订阅。
    if (startingPromise || unclaimedCleanup || taskId.value || stoppingPromise || savingPromise) {
      return Promise.resolve(false)
    }
    configLoading.value = true
    const requestedAt = Date.now()
    currentSessionViewOnly.value = viewOnly
    startingPromise = Promise.resolve().then(async () => {
      try {
        discardedReason = null
        sessionFailed = false
        keepDiscardFrames = false
        const response = await claimSession(
          requestTaskStart(
            {
              mode: viewOnly ? TaskMode.SCRIPT_VIEW : TaskMode.SCRIPT_CONFIG,
              fromConfigEditor: true,
              tasks: {
                0: {
                  uid: scriptId,
                  children: {
                    0: {
                      uid: userId,
                      ...(plan && { params: { plan_id: plan.id, plan_day: plan.day } }),
                    },
                  },
                },
              },
            },
            { source: 'script_config', target_kind: userId === 'default' ? 'script' : 'user' }
          )
        )
        if (response.code !== 200 || !response.taskId) {
          throw new Error(response.message || t(keys.startFailed))
        }

        showConfigMask.value = !viewOnly
        showViewMask.value = viewOnly
        taskId.value = response.taskId
        suppressTaskCompletionFeedback(response.taskId)
        subscriptionIds.value = [
          subscribe({ id: response.taskId, type: WS_TASK_NOTICE }, wsMessage => {
            if (wsMessage.data.level !== 'error') return

            sessionFailed = true
            message.error(t(keys.setupFailed, { p0: wsMessage.data.message }))
            void stopSession()
          }),
          subscribe({ id: response.taskId, type: WS_TASK_CONFIG_DISCARDED }, wsMessage => {
            discardedReason = wsMessage.data.reason
            showConfigDiscardWarning(t, wsMessage.data.reason)
          }),
          subscribe({ id: response.taskId, type: WS_TASK_COMPLETED }, () => {
            // 完成帧可能先于 HTTP 响应到达，保存中的丢弃订阅仍要留到宽限期结束。
            clearSession(keepDiscardFrames)
          }),
        ]
        // 任务创建响应到达之前会话可能已经结束，此时不会重发先前的 WS 帧。
        void GetService.getTaskStatusApiDispatchTaskTaskIdGet(response.taskId)
          .then(status => {
            if (taskId.value !== response.taskId || status.code !== 200) return
            if (status.status === TaskStatusOut.status.RUNNING) return
            if (status.status === TaskStatusOut.status.ERROR) {
              sessionFailed = true
              message.error(t(keys.setupFailed, { p0: status.error || status.message }))
            }
            clearSession(keepDiscardFrames)
          })
          .catch(error => logger.warn(`读取原生配置会话状态失败: ${String(error)}`))
        // 请求受理仅表示会话已排入调度，此时原生窗口可能尚未出现。
        message.info(viewOnly ? t(keys.viewOpening) : t(keys.opening))
        const remaining = Math.max(0, SESSION_TIMEOUT_MS - (Date.now() - requestedAt))
        if (viewOnly) {
          // 查看会话：超时静默关闭，不提示也不触发「保存」
          configTimeout = window.setTimeout(
            () => void stopSession(false, false, 'timeout'),
            remaining
          )
          return true
        }
        warningTimeout = window.setTimeout(
          () => {
            message.warning(t(keys.timeoutWarn))
          },
          Math.max(0, remaining - SESSION_WARNING_ADVANCE_MS)
        )
        configTimeout = window.setTimeout(() => void saveSession('timeout'), remaining)
        return true
      } catch (e) {
        logger.error(e instanceof Error ? e.message : String(e))
        message.error(
          e instanceof Error
            ? e.message
            : t(viewOnly ? (keys.viewStartFailed ?? keys.startFailed) : keys.startFailed)
        )
        clearSession()
        return false
      } finally {
        configLoading.value = false
        startingPromise = null
      }
    })
    return startingPromise
  }

  const saveSession = (action: 'save' | 'timeout' = 'save'): Promise<void> => {
    if (savingPromise) return savingPromise
    if (!taskId.value) return Promise.resolve()
    if (currentSessionViewOnly.value) {
      // 查看会话只有关闭语义，不发送保存动作，也不提示已保存。
      return stopSession().then(() => {})
    }
    savingPromise = (async () => {
      if (!(await stopSession(true, true, action))) {
        message.error(t(keys.saveFailed))
        return
      }
      await new Promise(resolve => window.setTimeout(resolve, DISCARD_FRAME_GRACE_MS))
      // 后端保存失败或改动被丢弃时，不再提示「已保存」。
      if (!discardedReason && !sessionFailed) message.success(t(keys.saved))
    })().finally(() => {
      keepDiscardFrames = false
      if (!taskId.value) clearSession()
      savingPromise = null
    })
    return savingPromise
  }

  const dispose = async () => {
    // 已认领的会话停止后再归档，尚未认领的会话由启动流程负责收尾。
    // 页面已销毁，不能让其他等待者的 keepOnFailure 把停止入口留在旧页面。
    if (!(await stopSession())) clearSession()
  }

  return {
    startConfig,
    configLoading,
    taskId,
    showConfigMask,
    showViewMask,
    currentSessionViewOnly,
    stopping,
    saveSession,
    stopSession,
    dispose,
  }
}

export function usePluginNativeGuiSession() {
  return useNativeGuiSession({
    loggerName: '插件配置',
    keys: {
      stopFailed: 'core.plan.universal.stopFailed',
      startFailed: 'core.plan.universal.startFailed',
      setupFailed: 'core.plan.universal.setupFailed',
      opening: 'core.plan.universal.sessionOpening',
      viewOpening: 'core.plan.universal.sessionOpening',
      timeoutWarn: 'core.edit.nativeSessionClosingSoon',
      saved: 'core.plan.universal.sessionSaved',
      saveFailed: 'core.plan.universal.saveFailed',
    },
  })
}
