import type { TaskRuntimeState } from '@/core/tasks/useTaskRuntimeState'
import type { WSConnectionState } from '@/core/websocket/types'

export type DockConnectionTone = 'online' | 'connecting' | 'offline'

export interface DockConnectionDescriptor {
  tone: DockConnectionTone
  labelKey: string
  badgeKey: string
  detailKey: string
}

export interface DockTaskProgress {
  done: number
  total: number
  percent: number
}

export interface DockActiveTaskProjection {
  taskName: string
  accountName: string
  progress: DockTaskProgress
}

const ACTIVE_STATUSES = new Set(['运行', '运行中'])
const TERMINAL_STATUSES = new Set([
  '完成',
  '已完成',
  '跳过',
  '失败',
  '错误',
  '异常',
  '已取消',
  '取消',
])
const CANCELLED_STATUSES = new Set(['已取消', '取消'])

export function isActiveTaskStatus(status?: string | null): boolean {
  return Boolean(status && ACTIVE_STATUSES.has(status))
}

export function isTerminalTaskStatus(status?: string | null): boolean {
  if (!status) return false
  return TERMINAL_STATUSES.has(status) || status.includes('异常') || status.includes('已取消')
}

function isCancelledStatus(status?: string | null): boolean {
  return Boolean(status && (CANCELLED_STATUSES.has(status) || status.includes('已取消')))
}

export function resolveConnectionDescriptor(
  wsState: WSConnectionState
): DockConnectionDescriptor {
  switch (wsState) {
    case 'open':
      return {
        tone: 'online',
        labelKey: 'core.comp.scheduler',
        badgeKey: 'bootstrap.uiEnhance.wsConnected',
        detailKey: 'bootstrap.uiEnhance.wsConnected',
      }
    case 'connecting':
      return {
        tone: 'connecting',
        labelKey: 'bootstrap.uiEnhance.wsConnecting',
        badgeKey: 'bootstrap.uiEnhance.wsConnecting',
        detailKey: 'bootstrap.uiEnhance.wsConnecting',
      }
    case 'reconnecting':
      return {
        tone: 'connecting',
        labelKey: 'bootstrap.uiEnhance.wsReconnecting',
        badgeKey: 'bootstrap.uiEnhance.wsReconnecting',
        detailKey: 'bootstrap.uiEnhance.wsReconnecting',
      }
    case 'superseded':
      return {
        tone: 'offline',
        labelKey: 'bootstrap.uiEnhance.wsOffline',
        badgeKey: 'bootstrap.uiEnhance.wsOffline',
        detailKey: 'bootstrap.uiEnhance.wsSuperseded',
      }
    case 'idle':
    case 'closed':
    default:
      return {
        tone: 'offline',
        labelKey: 'bootstrap.uiEnhance.wsOffline',
        badgeKey: 'bootstrap.uiEnhance.wsOffline',
        detailKey: 'bootstrap.uiEnhance.wsOffline',
      }
  }
}

export function computeActiveTaskProgress(
  activeTasks: readonly Pick<TaskRuntimeState, 'taskInfo'>[]
): DockTaskProgress {
  let done = 0
  let total = 0

  for (const task of activeTasks) {
    for (const info of task.taskInfo) {
      const users = info.userList ?? []
      if (users.length > 0) {
        total += users.length
        if (isCancelledStatus(info.status)) {
          done += users.length
        } else {
          done += users.filter(user => isTerminalTaskStatus(user.status)).length
        }
      } else {
        total += 1
        if (isTerminalTaskStatus(info.status)) {
          done += 1
        }
      }
    }
  }

  const percent = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  return { done, total, percent }
}

export function projectActiveTaskDock(
  activeTasks: readonly Pick<TaskRuntimeState, 'taskInfo' | 'taskName' | 'scripts'>[],
  fallbackTitle: string
): DockActiveTaskProjection {
  const primaryTask = activeTasks[0]
  if (!primaryTask) {
    return {
      taskName: '',
      accountName: '',
      progress: { done: 0, total: 0, percent: 0 },
    }
  }

  const currentScript =
    primaryTask.taskInfo.find(info => info.current) ??
    primaryTask.taskInfo.find(info => isActiveTaskStatus(info.status))

  const taskName =
    currentScript?.name ||
    primaryTask.taskName ||
    primaryTask.scripts[0]?.scriptType ||
    fallbackTitle

  let accountName = ''
  if (currentScript?.currentUserName) {
    accountName = currentScript.currentUserName
  } else if (currentScript) {
    accountName = currentScript.userList?.find(user => isActiveTaskStatus(user.status))?.name ?? ''
  }

  if (!accountName) {
    const projectedAccount = primaryTask.taskInfo.find(info => info.currentUserName)?.currentUserName
    if (projectedAccount) {
      accountName = projectedAccount
    } else {
      for (const info of primaryTask.taskInfo) {
        const runningUser = info.userList?.find(user => isActiveTaskStatus(user.status))
        if (runningUser?.name) {
          accountName = runningUser.name
          break
        }
      }
    }
  }

  return {
    taskName,
    accountName,
    progress: computeActiveTaskProgress(activeTasks),
  }
}
