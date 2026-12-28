import { ref } from 'vue'
import { storeToRefs } from 'pinia'
import { message } from 'ant-design-vue'
import { openAlert, openConfirm } from '@/shared/composables/useConfirm'
import { translate as t } from '@/core/i18n'
import { Service, PowerSignal } from '@/api'
import { useSchedulerStore } from '@/modules/scheduler/public/store'
import { TaskStartCancelled, useTaskApi } from '@/core/tasks/useTaskApi'
import { useAudioPlayer } from '@/core/services/useAudioPlayer'
import { scopeRequest, reconcileScope, type TaskScopeDraft } from '@/core/tasks/taskSelection'
import { fetchTaskTargets, fetchTaskScope, type TaskTarget } from '@/core/tasks/useTaskOptions'
import { onTaskRuntimeEvent } from '@/core/tasks/useTaskRuntimeState'
import { subscribe, unsubscribe } from '@/core/websocket/subscriptions'
import { WS_ID_MAIN, WS_POWER_SIGN_UPDATED } from '@/core/websocket/types'
import { useConfigLoader } from '@/core/config/configUiSync'
import type { SchedulerTab } from '@/modules/scheduler/schedulerConstants'

/** 页面只编排草稿、请求和局部界面；运行数据与订阅不随页面挂载变化。 */
export function useSchedulerLogic() {
  const store = useSchedulerStore()
  const {
    tabs: schedulerTabs,
    activeTab: activeSchedulerTab,
    panels: schedulerPanels,
  } = storeToRefs(store)
  const taskApi = useTaskApi()
  const taskOptions = ref<TaskTarget[]>([])
  const taskOptionsLoading = ref(false)
  const powerAction = ref(PowerSignal.NO_ACTION)
  const latestScopeRequest = new WeakMap<SchedulerTab, object>()
  let optionsRequest: object | undefined
  let viewActive = true
  let initialized = false
  let powerSubscription: string | undefined
  let disposeRuntime: (() => void) | undefined

  async function loadTaskScope(tab: SchedulerTab) {
    const target = taskOptions.value.find(item => item.value === tab.selectedTaskId)
    const request = {}
    latestScopeRequest.set(tab, request)
    if (!target) {
      tab.scope = undefined
      tab.scopeLoading = false
      return
    }
    tab.scopeLoading = true
    tab.scopeError = undefined
    try {
      const fresh = await fetchTaskScope(target, taskOptions.value)
      if (latestScopeRequest.get(tab) === request && tab.selectedTaskId === target.value)
        tab.scope = reconcileScope(fresh, tab.scope)
    } catch (error) {
      if (latestScopeRequest.get(tab) === request)
        tab.scopeError =
          error instanceof Error ? error.message : t('core.scheduler.control.runScopeLoadFailed')
    } finally {
      if (latestScopeRequest.get(tab) === request) tab.scopeLoading = false
    }
  }
  async function handleTaskSelectionChange(tab: SchedulerTab, taskId: string | null) {
    if (tab.selectedTaskId === taskId) return
    if (store.editDraft(tab, taskId)) await loadTaskScope(tab)
  }
  function handleScopeChange(tab: SchedulerTab, scope: TaskScopeDraft) {
    if (tab.selectedTaskId === scope.uid) store.editDraft(tab, scope.uid, scope)
  }
  const loadTaskOptions = useConfigLoader(['config', 'scheduler-targets'], async read => {
    const request = (optionsRequest = {})
    if (!taskOptions.value.length) taskOptionsLoading.value = true
    try {
      const options = await fetchTaskTargets(read)
      if (optionsRequest !== request) return
      taskOptions.value = options
      for (const tab of schedulerTabs.value) {
        if (!store.isIdle(tab)) continue
        if (!options.some(option => option.value === tab.selectedTaskId)) {
          tab.selectedTaskId = null
          tab.scope = undefined
        } else if (viewActive) void loadTaskScope(tab)
      }
    } catch (error) {
      if (optionsRequest === request)
        message.error(
          error instanceof Error ? error.message : t('core.scheduler.toast.fetchTaskListFailed')
        )
    } finally {
      if (optionsRequest === request) taskOptionsLoading.value = false
    }
  })
  async function startTask(tab: SchedulerTab) {
    if (!store.isIdle(tab)) return
    const target = taskOptions.value.find(item => item.value === tab.selectedTaskId)
    if (!target || !tab.scope || tab.scopeLoading || tab.scopeError) {
      message.error(tab.scopeError || t('core.scheduler.control.runScopeLoadFailed'))
      return
    }
    try {
      const request = scopeRequest(tab.scope)
      const started = await store.startOnTab(tab, () =>
        taskApi.startTask(request, { source: 'scheduler', target_kind: target.kind })
      )
      if (!started) return
      if (target.kind === 'queue') {
        tab.scope = undefined
        void loadTaskScope(tab)
      }
      await useAudioPlayer().playSound('task_started')
      message.success(t('core.scheduler.toast.taskStarted'))
    } catch (error) {
      if (error instanceof TaskStartCancelled) return
      message.error(
        error instanceof Error ? error.message : t('core.scheduler.toast.startTaskFailed')
      )
    }
  }
  async function stopTask(tab: SchedulerTab) {
    if (!tab.taskId || store.statusFor(tab) !== '运行') return
    try {
      await taskApi.stopTask(tab.taskId, { source: 'scheduler' })
      await useAudioPlayer().playSound('maa_task_aborted')
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error))
    }
  }
  function removeSchedulerTab(key: string) {
    const tab = schedulerTabs.value.find(tab => tab.key === key)
    if (!tab) return
    if (!store.isIdle(tab)) {
      void openAlert({
        tone: 'warning',
        title: t('core.scheduler.modal.cannotDeleteTitle'),
        description: t('core.scheduler.modal.cannotDeleteContent', { title: store.titleFor(tab) }),
        okText: t('core.scheduler.modal.gotIt'),
      })
      return
    }
    if (tab.kind === 'main') {
      message.warning(t('core.scheduler.toast.mainTabUndeletable'))
      return
    }
    const { taskId } = tab
    void openConfirm({
      tone: 'danger',
      title: t('core.scheduler.modal.deleteTitle'),
      description: t('core.scheduler.modal.deleteContent', { title: store.titleFor(tab) }),
      okText: t('core.scheduler.modal.deleteOk'),
      cancelText: t('core.common.cancel'),
      onOk() {
        store.closeTabs([{ key, taskId }])
      },
    })
  }
  function removeAllNonRunningTabs() {
    const idle = schedulerTabs.value
      .filter(store.canClose)
      .map(({ key, taskId }) => ({ key, taskId }))
    if (!idle.length) {
      message.info(t('core.scheduler.toast.noIdleTabs'))
      return
    }
    void openConfirm({
      tone: 'danger',
      title: t('core.scheduler.modal.batchDeleteTitle'),
      description: t('core.scheduler.modal.batchDeleteContent', { count: idle.length }),
      okText: t('core.scheduler.modal.deleteOk'),
      cancelText: t('core.common.cancel'),
      onOk() {
        const count = store.closeTabs(idle)
        if (count) message.success(t('core.scheduler.toast.batchDeleted', { count }))
        else message.info(t('core.scheduler.toast.noIdleTabs'))
      },
    })
  }
  async function getPowerState() {
    try {
      const response = await Service.getPowerApiDispatchGetPowerPost()
      if (response.code === 200 && response.signal) powerAction.value = response.signal
    } catch (error) {
      window.electronAPI.getLogger('调度台').warn('读取电源操作失败', error)
    }
  }
  async function onPowerActionChange(signal: PowerSignal) {
    try {
      const response = await Service.setPowerApiDispatchSetPowerPost({ signal })
      if (response.code !== 200) throw new Error(response.message)
    } catch (error) {
      message.error(
        error instanceof Error ? error.message : t('core.scheduler.toast.powerActionFailed')
      )
      void getPowerState()
    }
  }
  async function initialize() {
    store.bootstrap()
    if (!initialized) {
      initialized = true
      window.addEventListener('power-state-changed', getPowerState)
      powerSubscription = subscribe({ id: WS_ID_MAIN, type: WS_POWER_SIGN_UPDATED }, () => {
        void getPowerState()
      })
      disposeRuntime = onTaskRuntimeEvent(event => {
        if (event.type === 'completed' && viewActive) void loadTaskOptions()
      })
    }
    void getPowerState()
    await loadTaskOptions()
  }
  async function setSchedulerViewActive(active: boolean) {
    const wasActive = viewActive
    viewActive = active
    if (active && !wasActive) await loadTaskOptions()
  }
  function cleanup() {
    optionsRequest = undefined
    window.removeEventListener('power-state-changed', getPowerState)
    if (powerSubscription) unsubscribe(powerSubscription)
    disposeRuntime?.()
    initialized = false
  }
  return {
    schedulerTabs,
    schedulerPanels,
    activeSchedulerTab,
    taskOptionsLoading,
    taskOptions,
    powerAction,
    addSchedulerTab: () => store.addTab(),
    removeSchedulerTab,
    removeAllNonRunningTabs,
    startTask,
    stopTask,
    handleTaskSelectionChange,
    handleScopeChange,
    loadTaskScope,
    loadTaskOptions,
    onPowerActionChange,
    initialize,
    cleanup,
    setSchedulerViewActive,
  }
}
