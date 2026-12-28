import { computed, onScopeDispose, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { TaskMode, TaskTriggerReason } from '@/api'
import { translate as t } from '@/core/i18n'
import type { TaskScopeDraft } from '@/core/tasks/taskSelection'
import { excessIdleTabs, loadWorkspace, savedTab, saveWorkspace } from './schedulerWorkspace'
import {
  getTaskRuntimeState,
  getTaskRuntimeStates,
  onTaskRuntimeEvent,
  retainTaskRuntime,
  registerAcceptedTask,
  releaseTaskRuntime,
  type TaskRuntimeEvent,
  type TaskRuntimeState,
} from '@/core/tasks/useTaskRuntimeState'
import { resolveTaskCompletionFeedback } from '@/core/tasks/taskFailures'
import {
  TASK_MODE_LABEL_KEYS,
  type SchedulerTab,
  type SchedulerStatus,
} from '@/modules/scheduler/schedulerConstants'

const logger = window.electronAPI.getLogger('调度台')

/** 页签只保存归属、草稿与运行 UUID。运行状态与日志由任务运行管理器持有。 */
export const useSchedulerStore = defineStore('scheduler', () => {
  const workspace = loadWorkspace()
  const tabs = ref<SchedulerTab[]>(workspace.tabs)
  const activeTab = ref(workspace.activeTab)
  let counter = Math.max(1, ...tabs.value.map(tab => Number(tab.key.replace('tab-', '')) || 0))
  let order = Math.max(0, ...tabs.value.map(tab => Math.max(tab.boundOrder, tab.lastUsed)))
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
        closable: canClose(tab),
        taskLabel: runtime?.taskName ?? t('core.scheduler.scope.task'),
        modeLabel:
          runtime?.taskType ?? t(TASK_MODE_LABEL_KEYS[runtime?.mode ?? TaskMode.AUTO_PROXY]),
      }
    })
  )

  function persist() {
    try {
      saveWorkspace(tabs.value, activeTab.value)
    } catch (error) {
      logger.warn(`保存调度台草稿失败: ${String(error)}`)
    }
  }
  watch(
    () => tabs.value.map(savedTab),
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
      next.forEach(id => {
        if (!retained.has(id)) retainTaskRuntime(id)
      })
      retained = next
    },
    { immediate: true, flush: 'sync' }
  )

  watch(
    activeTab,
    key => {
      const tab = tabs.value.find(item => item.key === key)
      if (tab) tab.lastUsed = ++order
      persist()
    },
    { flush: 'sync' }
  )

  function createTab(kind: 'user' | 'managed') {
    const tab: SchedulerTab = {
      key: `tab-${++counter}`,
      kind,
      title: '',
      titleNumber: counter,
      selectedTaskId: null,
      taskId: null,
      boundOrder: 0,
      lastUsed: ++order,
    }
    tabs.value.push(tab)
    return tabs.value[tabs.value.length - 1]
  }

  function addTab() {
    const tab = createTab('user')
    activeTab.value = tab.key
    persist()
    return tab
  }

  function isIdle(tab: SchedulerTab) {
    return !tab.starting && !tab.provisional && (!tab.taskId || runFor(tab)?.phase === 'completed')
  }
  const canClose = (tab: SchedulerTab) => tab.kind !== 'main' && isIdle(tab)
  const idleManaged = (tab: SchedulerTab) => tab.kind === 'managed' && isIdle(tab)

  // 只有用户操作能接管托管台；后台刷新名单不改变归属。
  function editDraft(tab: SchedulerTab, targetId: string | null, scope?: TaskScopeDraft) {
    if (!isIdle(tab)) return
    if (tab.kind === 'managed') tab.kind = 'user'
    tab.selectedTaskId = targetId
    tab.scope = scope
    persist()
    return true
  }

  function detach(closing: Set<SchedulerTab>) {
    const current = tabs.value.find(tab => tab.key === activeTab.value)
    const remaining = tabs.value.filter(tab => !closing.has(tab))
    if (current && closing.has(current)) {
      const replacement =
        current.kind === 'managed' && current.selectedTaskId
          ? remaining.find(
              other => other.kind === 'managed' && other.selectedTaskId === current.selectedTaskId
            )
          : undefined
      const previous = tabs.value
        .slice(0, tabs.value.indexOf(current))
        .reverse()
        .find(tab => !closing.has(tab))
      activeTab.value = replacement?.key ?? previous?.key ?? 'main'
    }
    tabs.value = remaining
  }

  /** 只删除请求时的那一轮。确认期间换绑后，即便新一轮已结束也要保留。 */
  function closeTabs(requests: Pick<SchedulerTab, 'key' | 'taskId'>[], managedOnly = false) {
    const expected = new Map(requests.map(({ key, taskId }) => [key, taskId]))
    const closing = tabs.value.filter(
      tab =>
        expected.get(tab.key) === tab.taskId &&
        canClose(tab) &&
        (!managedOnly || tab.kind === 'managed')
    )
    if (closing.length) {
      detach(new Set(closing))
      persist()
    }
    return closing.length
  }

  function prune() {
    const excess = excessIdleTabs(tabs.value.filter(idleManaged))
    if (excess.length) closeTabs(excess, true)
  }

  function hasPendingStart(targetId: string | null) {
    return tabs.value.some(tab => tab.starting && (!targetId || tab.selectedTaskId === targetId))
  }

  /** 所有入口按运行 UUID 绑定。只有请求返回的 UUID 才能确认手动启动的来源台。 */
  function assignRun(state: TaskRuntimeState, origin?: SchedulerTab) {
    if (state.mode !== TaskMode.AUTO_PROXY) return
    const { taskId, targetId } = state
    const existing = tabs.value.find(tab => tab.taskId === taskId)
    // 受理时目标未知的占位页，等拿到目标后再参与分配。已确定的绑定不随重复事件变化。
    const identified = existing?.kind === 'managed' && !existing.selectedTaskId && targetId
    if (existing && !identified && !(origin && existing.provisional)) return existing
    const provisional =
      !origin && state.trigger === TaskTriggerReason.MANUAL && hasPendingStart(targetId)
    const idle =
      !origin && !provisional && targetId
        ? tabs.value.find(tab => idleManaged(tab) && tab.selectedTaskId === targetId)
        : undefined
    const tab = origin ?? idle ?? existing ?? createTab('managed')
    if (existing && existing !== tab) detach(new Set([existing]))
    if (!origin) tab.selectedTaskId = targetId
    tab.provisional = provisional
    tab.taskId = taskId
    // 从临时页转回发起台只改变位置，回执到达时间不能改变两轮的先后。
    tab.lastUsed = ++order
    tab.boundOrder = existing?.boundOrder ?? tab.lastUsed
    activeTab.value = tab.key
    persist()
    return tab
  }

  async function startOnTab(tab: SchedulerTab, submit: () => Promise<{ taskId: string }>) {
    if (!isIdle(tab)) return false
    tab.starting = true
    try {
      const { taskId } = await submit()
      const state = registerAcceptedTask(taskId, TaskMode.AUTO_PROXY, tab.selectedTaskId)
      assignRun(state, tab)
      return true
    } finally {
      tab.starting = false
      // 并行发起的其他手动运行可能来自别的窗口；没有待确认来源时保留为普通托管台。
      for (const other of tabs.value) {
        if (other.provisional && !hasPendingStart(other.selectedTaskId)) other.provisional = false
      }
      prune()
    }
  }

  function trackStartedTask(task: {
    taskId: string
    selectedTaskId: string
    selectedMode: TaskMode
    taskLabel?: string
    modeLabel?: string
  }) {
    if (task.selectedMode !== TaskMode.AUTO_PROXY) return
    const state = registerAcceptedTask(task.taskId, task.selectedMode, task.selectedTaskId)
    // WS 或快照已经处理过这轮结束，迟到的快捷启动回执不能再分配页签。
    if (state.phase === 'completed') return
    const tab = assignRun(state)
    prune()
    return tab
  }

  function restoreRuns(event: Extract<TaskRuntimeEvent, { type: 'snapshot' }>) {
    // 受理时只有 UUID，重连后才知道目标的已结束运行也要参与同目标复用。
    for (const tab of tabs.value) {
      if (tab.kind === 'managed' && !tab.selectedTaskId) {
        const run = runFor(tab)
        if (run?.phase === 'completed') tab.selectedTaskId = run.targetId
      }
    }
    // 同一快照里结束的任务按服务端顺序去重，活跃运行优先。只补回此前没见过的结果。
    const latest = new Map<string, string>()
    for (const { taskId, targetId, mode } of [...event.finishedTasks, ...event.states]) {
      if (mode === TaskMode.AUTO_PROXY && targetId) latest.set(targetId, taskId)
    }
    for (const state of event.restored ?? []) {
      if (!state.targetId || latest.get(state.targetId) === state.taskId) assignRun(state)
    }
    for (const state of event.states) assignRun(state)
  }

  function bootstrap() {
    if (disposeRuntime) return
    for (const state of getTaskRuntimeStates()) {
      if (state.phase !== 'completed') assignRun(state)
    }
    prune()
    disposeRuntime = onTaskRuntimeEvent(event => {
      if (event.type === 'created') assignRun(event.state)
      else if (event.type === 'snapshot') restoreRuns(event)
      else if (event.type !== 'completed') return
      prune()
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
    activeTab,
    panels,
    addTab,
    closeTabs,
    isIdle,
    canClose,
    editDraft,
    startOnTab,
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
