import { Service, TaskMode, type TaskCreateOut, type TriggerWriteIn } from '@/api'
import { ApiResponseError, requestApi, requestWithTimeout } from '@/utils/apiResult'
import { translate as t } from '@/i18n'
import { OperationResultError } from './usePluginApi'
import {
  bootstrapTaskRuntimeState,
  getTaskRuntimeStates,
  onTaskRuntimeEvent,
  refreshTaskRuntimeSnapshot,
} from './useTaskRuntimeState'

/** 原生配置业务认领 WS 关联的任务，配置触发器本身只提供后台任务状态。 */
export async function startNativeConfigTrigger(
  body: TriggerWriteIn,
  target: { scriptId: string; userId: string }
): Promise<TaskCreateOut> {
  bootstrapTaskRuntimeState()
  const previous = new Set(getTaskRuntimeStates().map(state => state.taskId))
  const mode = body.field === 'view_native' ? TaskMode.SCRIPT_VIEW : TaskMode.SCRIPT_CONFIG
  let backgroundTaskId: string | undefined
  let wake: (() => void) | undefined
  // 先监听再提交：创建通知可能先于 HTTP 受理响应到达。
  const unsubscribe = onTaskRuntimeEvent(() => wake?.())
  const findTask = () => {
    const matches = getTaskRuntimeStates().filter(
      state =>
        state.mode === mode &&
        (backgroundTaskId
          ? state.backgroundTaskId === backgroundTaskId
          : !previous.has(state.taskId) &&
            !!state.backgroundTaskId &&
            state.scriptId === target.scriptId &&
            state.userId === target.userId)
    )
    return matches.length === 1 ? matches[0] : undefined
  }
  // 沿用原生启动恢复窗口；离页后的迟到任务由 useNativeGuiSession 负责关闭。
  const deadline = Date.now() + 60 * 60 * 1000
  try {
    try {
      const accepted = await requestApi(
        () => requestWithTimeout(Service.writeConfigTriggerApiConfigTriggersWritePost(body), 5000),
        t('core.plugins.actionFailed')
      )
      if (!accepted.data) throw new OperationResultError('unknown')
      backgroundTaskId = accepted.data
    } catch (error) {
      if (error instanceof ApiResponseError || error instanceof OperationResultError) throw error
      // 受理响应丢失不重复提交。按任务树已有托管、账号身份认领快照中的新任务。
    }
    while (Date.now() < deadline) {
      let task = findTask()
      if (task) return { code: 200, status: 'success', taskId: task.taskId }
      try {
        if (backgroundTaskId) {
          const result = await requestApi(
            () =>
              requestWithTimeout(
                Service.getConfigTriggerResultApiConfigTriggersResultPost({
                  taskId: backgroundTaskId!,
                }),
                5000
              ),
            t('core.plugins.outcomeUnknown')
          )
          if (result.data?.state === 'failed' || result.data?.state === 'timed_out')
            throw new OperationResultError('failure', result.data.message || undefined)
          if (result.data?.state === 'cancelled') throw new OperationResultError('cancelled')
        }
        await refreshTaskRuntimeSnapshot()
      } catch (error) {
        if (error instanceof OperationResultError) throw error
        // 断线期间继续等待任务层重连快照，不把查询失败当成任务失败。
      }
      task = findTask()
      if (task) return { code: 200, status: 'success', taskId: task.taskId }
      await new Promise<void>(resolve => {
        const timer = window.setTimeout(() => {
          wake = undefined
          resolve()
        }, 500)
        wake = () => {
          window.clearTimeout(timer)
          wake = undefined
          resolve()
        }
      })
    }
    throw new OperationResultError('unknown')
  } finally {
    unsubscribe()
  }
}
