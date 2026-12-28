import { persistScope } from '@/core/tasks/taskSelection'
import type { SchedulerTab } from '@/modules/scheduler/schedulerConstants'

const STORAGE_KEY = 'scheduler-tabs-session'
const MAX_IDLE_MANAGED = 20

/** 启动中、临时展示和范围加载状态都只在当前页面会话内有效。 */
export function savedTab(tab: SchedulerTab) {
  return {
    key: tab.key,
    kind: tab.kind,
    title: tab.titleNumber === undefined ? tab.title : '',
    titleNumber: tab.titleNumber,
    selectedTaskId: tab.selectedTaskId ?? null,
    scope: tab.scope && Array.isArray(tab.scope.entries) ? persistScope(tab.scope) : undefined,
    taskId: tab.taskId ?? null,
    boundOrder: tab.boundOrder,
    lastUsed: tab.lastUsed,
  }
}

export function saveWorkspace(tabs: SchedulerTab[], activeTab: string) {
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ tabs: tabs.map(savedTab), activeTab }))
}

export function loadWorkspace() {
  const main: SchedulerTab = {
    key: 'main',
    kind: 'main',
    title: '',
    selectedTaskId: null,
    taskId: null,
    boundOrder: 0,
    lastUsed: 0,
  }
  const tabs = [main]
  const seen = new Set<string>()
  let activeTab = main.key
  try {
    const workspace = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? 'null')
    const saved = Array.isArray(workspace) ? workspace : workspace?.tabs
    if (!Array.isArray(saved)) return { tabs, activeTab }
    for (const item of saved) {
      if (typeof item?.key !== 'string' || seen.has(item.key)) continue
      seen.add(item.key)
      // 老版 automatic 不随编辑变更。有草稿或来源不明时保留为用户台。
      const managed =
        item.kind === 'managed' ||
        (!item.kind && item.automatic === true && !item.scope && item.selectedTaskId && item.taskId)
      const tab = savedTab(item)
      tab.kind = tab.key === 'main' ? 'main' : managed ? 'managed' : 'user'
      tab.boundOrder = Number.isSafeInteger(item.boundOrder) ? item.boundOrder : tabs.length
      tab.lastUsed = Number.isSafeInteger(item.lastUsed) ? item.lastUsed : tab.boundOrder
      if (tab.kind === 'main') tabs[0] = tab
      else tabs.push(tab)
    }
    if (seen.has(workspace.activeTab)) activeTab = workspace.activeTab
  } catch (error) {
    window.electronAPI.getLogger('调度台').warn(`读取调度台草稿失败: ${String(error)}`)
  }
  return { tabs, activeTab }
}

/** 仅接收空闲托管台。并行任务结束有先后，旧任务晚结束也不能挤掉较新的一轮。 */
export function excessIdleTabs(idle: SchedulerTab[]) {
  const latest = new Map<string, SchedulerTab>()
  const excess: SchedulerTab[] = []
  for (const tab of idle) {
    const target = tab.selectedTaskId
    if (!target) continue
    const prior = latest.get(target)
    if (!prior || prior.boundOrder < tab.boundOrder) {
      if (prior) excess.push(prior)
      latest.set(target, tab)
    } else excess.push(tab)
  }
  const keep = idle.filter(tab => !tab.selectedTaskId || latest.get(tab.selectedTaskId) === tab)
  if (keep.length > MAX_IDLE_MANAGED) {
    keep.sort((a, b) => b.lastUsed - a.lastUsed)
    excess.push(...keep.slice(MAX_IDLE_MANAGED))
  }
  return excess
}
