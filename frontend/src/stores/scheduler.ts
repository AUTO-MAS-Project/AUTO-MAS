import { computed, onScopeDispose, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { TaskMode, TaskTriggerReason } from '@/api'
import { translate as t } from '@/i18n'
import { persistScope, usesDefaultScopeEntries } from '@/composables/taskSelection'
import {
  getTaskRuntimeState,
  getTaskRuntimeStates,
  onTaskRuntimeEvent,
  retainTaskRuntime,
  registerAcceptedTask,
  releaseTaskRuntime,
  type TaskRuntimeState,
} from '@/composables/useTaskRuntimeState'
import { resolveTaskCompletionFeedback } from '@/utils/taskFailures'
import { usePerformanceStore } from './performance'
import {
  TASK_MODE_LABEL_KEYS,
  type SchedulerTab,
  type SchedulerStatus,
} from '@/views/scheduler/schedulerConstants'

const STORAGE_KEY = 'scheduler-tabs-session'
const MAX_AUTOMATIC_COMPLETED_TABS = 20
const logger = window.electronAPI.getLogger('调度台')

function draft(tab: SchedulerTab): SchedulerTab {
  return {
    key: tab.key,
    title: tab.titleNumber === undefined ? tab.title : '',
    titleNumber: tab.titleNumber,
    closable: tab.closable,
    selectedTaskId: tab.selectedTaskId,
    selectedMode: tab.selectedMode,
    scope: tab.scope && Array.isArray(tab.scope.entries) ? persistScope(tab.scope) : undefined,
    taskId: tab.taskId,
    automatic: tab.automatic === true,
  }
}

function restoreTabs(): SchedulerTab[] {
  try {
    const workspace = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? 'null')
    const saved = Array.isArray(workspace) ? workspace : workspace?.tabs
    if (Array.isArray(saved) && saved.length && saved.every(tab => typeof tab?.key === 'string')) {
      return saved.map(draft)
    }
  } catch (error) {
    logger.warn(`读取调度台草稿失败: ${String(error)}`)
  }
  return [
    {
      key: 'main',
      title: '',
      closable: false,
      selectedTaskId: null,
      selectedMode: TaskMode.AUTO_PROXY,
      taskId: null,
    },
  ]
}

/** 标签及草稿的唯一所有者；运行信息和日志只通过运行 UUID 引用。 */
export const useSchedulerStore = defineStore('scheduler', () => {
  const tabs = ref<SchedulerTab[]>(restoreTabs())
  const savedActive = (() => {
    try {
      return JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? 'null')?.activeTab
    } catch {
      return null
    }
  })()
  const viewing = ref(false)
  const performanceStore = usePerformanceStore()
  const activeTab = ref(
    tabs.value.find(tab => tab.key === savedActive)?.key ?? tabs.value[0]?.key ?? 'main'
  )
  let counter = Math.max(1, ...tabs.value.map(tab => Number(tab.key.replace('tab-', '')) || 0))
  let saveTimer: number | undefined
  let disposeRuntime: (() => void) | undefined
  let retained = new Set<string>()

  const titleFor = (tab: SchedulerTab) =>
    tab.key === 'main'
      ? t('core.scheduler.mainTab')
      : tab.titleNumber === undefined
        ? tab.title
        : t('core.scheduler.tabName', { n: tab.titleNumber })
  const runFor = (tab: SchedulerTab) => (tab.taskId ? getTaskRuntimeState(tab.taskId) : undefined)
  const statusFor = (tab: SchedulerTab): SchedulerStatus => {
    const state = runFor(tab)
    if (!state) return tab.taskId ? '运行' : '空闲'
    if (state.phase !== 'completed') return '运行'
    const feedback = state.outcome
      ? resolveTaskCompletionFeedback({
          outcome: state.outcome,
          task_info: state.taskInfo,
        })
      : null
    return feedback?.kind === 'error' || feedback?.kind === 'partialFailure' ? '异常' : '结束'
  }
  // 不读取日志正文；高频日志不会重新计算总览、标题和状态。
  const panels = computed(() =>
    tabs.value.map(tab => {
      const runtime = runFor(tab)
      return {
        tab,
        runtime,
        title: titleFor(tab),
        status: statusFor(tab),
        taskLabel: runtime?.taskName ?? t('core.scheduler.scope.task'),
        modeLabel:
          runtime?.taskType ?? t(TASK_MODE_LABEL_KEYS[runtime?.mode ?? TaskMode.AUTO_PROXY]),
      }
    })
  )

  function persist() {
    try {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ tabs: tabs.value.map(draft), activeTab: activeTab.value })
      )
    } catch (error) {
      logger.warn(`保存调度台草稿失败: ${String(error)}`)
    }
  }
  watch(
    () => tabs.value.map(draft),
    () => {
      if (saveTimer !== undefined) window.clearTimeout(saveTimer)
      saveTimer = window.setTimeout(() => {
        saveTimer = undefined
        persist()
      }, 800)
    }
  )
  watch(
    () => tabs.value.map(tab => tab.taskId),
    ids => {
      const next = new Set(ids.filter((id): id is string => Boolean(id)))
      retained.forEach(id => {
        if (!next.has(id)) releaseTaskRuntime(id)
      })
      next.forEach(id => retainTaskRuntime(id))
      retained = next
    },
    { immediate: true, flush: 'sync' }
  )

  watch(activeTab, persist)

  function addTab(activate = true): SchedulerTab {
    const tab: SchedulerTab = {
      key: `tab-${++counter}`,
      title: '',
      titleNumber: counter,
      closable: true,
      selectedTaskId: null,
      selectedMode: TaskMode.AUTO_PROXY,
      taskId: null,
    }
    tabs.value.push(tab)
    if (activate) activeTab.value = tab.key
    persist()
    return tabs.value[tabs.value.length - 1]
  }
  function removeTab(key: string) {
    const index = tabs.value.findIndex(tab => tab.key === key)
    if (index < 0) return
    tabs.value.splice(index, 1)
    if (activeTab.value === key) activeTab.value = tabs.value[Math.max(0, index - 1)]?.key ?? 'main'
    persist()
  }
  function bindRun(tab: SchedulerTab, taskId: string, activate = true) {
    // WS 可能先创建了展示页；只调整绑定，运行对象及其日志不发生迁移。
    const extra = tabs.value.find(item => item.taskId === taskId && item.key !== tab.key)
    if (extra) removeTab(extra.key)
    tab.taskId = taskId
    if (activate) activeTab.value = tab.key
    persist()
  }
  function trackStartedTask(task: {
    taskId: string
    selectedTaskId: string
    selectedMode: TaskMode
    taskLabel?: string
    modeLabel?: string
  }) {
    registerAcceptedTask(task.taskId, task.selectedMode)
    const existing = tabs.value.find(tab => tab.taskId === task.taskId)
    const reusable = tabs.value.find(
      tab =>
        tab.key !== 'main' &&
        !tab.starting &&
        statusFor(tab) !== '运行' &&
        tab.selectedTaskId === task.selectedTaskId
    )
    const tab = reusable ?? existing ?? addTab()
    tab.selectedTaskId = task.selectedTaskId
    tab.selectedMode = task.selectedMode
    bindRun(tab, task.taskId)
    return tab
  }
  function successfulTimedQueue(state?: TaskRuntimeState) {
    if (
      state?.phase !== 'completed' ||
      state.mode !== TaskMode.AUTO_PROXY ||
      state.trigger !== TaskTriggerReason.TIMED ||
      state.outcome !== 'success' ||
      !state.targetId
    )
      return null
    return resolveTaskCompletionFeedback({ outcome: state.outcome, task_info: state.taskInfo })
      .kind === 'success'
      ? state.targetId
      : null
  }
  function ensureRun(state: TaskRuntimeState, focused: SchedulerTab | undefined) {
    const targetId = state.mode === TaskMode.AUTO_PROXY ? state.targetId : null
    const existing = tabs.value.find(tab => tab.taskId === state.taskId)
    if (existing) {
      if (existing.automatic && existing.selectedTaskId === null && targetId)
        existing.selectedTaskId = targetId
      return
    }
    // 同一队列再跑时不要把用户正看的上次结果切走，否则随后收起旧标签时会丢掉它。
    const keepFocus =
      state.trigger === TaskTriggerReason.TIMED &&
      targetId &&
      focused?.automatic &&
      successfulTimedQueue(runFor(focused)) === targetId
    const tab = addTab(false)
    tab.selectedTaskId = targetId
    tab.automatic = true
    bindRun(tab, state.taskId, !keepFocus)
  }
  const focusedTab = () =>
    viewing.value && !performanceStore.isBackgrounded && document.visibilityState === 'visible'
      ? tabs.value.find(tab => tab.key === activeTab.value)
      : undefined
  function restoreFinishedTabs(
    restored: TaskRuntimeState[],
    finishedTaskIds: readonly string[],
    focused: SchedulerTab | undefined
  ) {
    const positions = new Map(finishedTaskIds.map((id, index) => [id, index]))
    // 只以已有或将要补回的标签作为最新结果，别用已关闭的标签清掉当前结果。
    const candidates = new Set([
      ...tabs.value.map(tab => tab.taskId),
      ...restored.map(state => state.taskId),
    ])
    const latest = new Map<string, number>()
    for (const [id, index] of positions) {
      if (!candidates.has(id)) continue
      const queue = successfulTimedQueue(getTaskRuntimeState(id))
      if (queue) latest.set(queue, index)
    }
    const isSuperseded = (taskId: string, queueId: string) => {
      const older = positions.get(taskId)
      const newer = latest.get(queueId)
      return older !== undefined && newer !== undefined && older < newer
    }
    for (const state of restored) {
      const queue = successfulTimedQueue(state)
      // 两个 UUID 都出现在同一次快照时才有先后证据；不拿补回的时间猜本地顺序。
      if (!queue || !isSuperseded(state.taskId, queue)) ensureRun(state, focused)
    }
    return isSuperseded
  }
  function pruneAutomaticTabs(
    isSuperseded?: (taskId: string, queueId: string) => boolean,
    focusedKey = activeTab.value
  ) {
    const completed = tabs.value.filter(
      tab => tab.automatic && tab.closable && !tab.starting && runFor(tab)?.phase === 'completed'
    )
    const remaining = completed.filter(tab => {
      if (!isSuperseded || !tab.taskId || tab.key === focusedKey || tab.key === activeTab.value)
        return true
      const queue = successfulTimedQueue(runFor(tab))
      // 用户改选的队列、临时选择或参数属于草稿，不当成重复结果。
      if (
        !queue ||
        tab.selectedTaskId !== queue ||
        (tab.scope &&
          (!usesDefaultScopeEntries(tab.scope) || Object.keys(tab.scope.params).length > 0)) ||
        !isSuperseded(tab.taskId, queue)
      )
        return true
      removeTab(tab.key)
      return false
    })
    let excess = remaining.length - MAX_AUTOMATIC_COMPLETED_TABS
    for (const tab of remaining) {
      if (excess <= 0) break
      if (tab.key === activeTab.value) continue
      removeTab(tab.key)
      excess--
    }
  }
  function bootstrap() {
    if (disposeRuntime) return
    const focused = focusedTab()
    getTaskRuntimeStates()
      .filter(state => state.phase !== 'completed')
      .forEach(state => ensureRun(state, focused))
    pruneAutomaticTabs()
    disposeRuntime = onTaskRuntimeEvent(event => {
      if (event.type === 'created') {
        ensureRun(event.state, focusedTab())
        pruneAutomaticTabs()
      }
      if (event.type === 'completed') {
        const queue = successfulTimedQueue(event.state)
        pruneAutomaticTabs((taskId, queueId) => queue === queueId && taskId !== event.state.taskId)
      }
      if (event.type === 'snapshot') {
        const focused = focusedTab()
        event.states.forEach(state => ensureRun(state, focused))
        const isSuperseded = restoreFinishedTabs(
          event.restored ?? [],
          event.finishedTaskIds,
          focused
        )
        tabs.value.forEach(tab => {
          if (
            tab.taskId &&
            !event.activeTaskIds.has(tab.taskId) &&
            !getTaskRuntimeState(tab.taskId)
          )
            tab.taskId = null
        })
        pruneAutomaticTabs(isSuperseded, focused?.key)
      }
    })
  }
  function shutdown() {
    disposeRuntime?.()
    disposeRuntime = undefined
    persist()
  }
  onScopeDispose(() => {
    shutdown()
    if (saveTimer !== undefined) window.clearTimeout(saveTimer)
    retained.forEach(id => releaseTaskRuntime(id))
  })

  return {
    tabs,
    viewing,
    activeTab,
    panels,
    addTab,
    removeTab,
    bindRun,
    trackStartedTask,
    statusFor,
    titleFor,
    bootstrap,
    shutdown,
  }
})

export function bootstrapSchedulerTabs() {
  useSchedulerStore().bootstrap()
}
export function disposeSchedulerTabs() {
  useSchedulerStore().shutdown()
}
