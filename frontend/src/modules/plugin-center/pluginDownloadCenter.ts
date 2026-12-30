import { computed, ref } from 'vue'
import { isInstallPhaseActive, type InstallPhase, type PluginIcon } from './pluginCenterModel'

/**
 * 全局插件下载中心：插件中心页内的安装/更新任务会镜像到这里，
 * 供主窗口右下角的下载入口在任意页面显示当前正在下载或更新的插件。
 */
export interface PluginDownloadTask {
  /** 市场条目的配置 UID。 */
  uid: string
  pluginId: string | null
  name: string
  icon: PluginIcon
  upgrade: boolean
  /** 目标版本（安装或更新后的版本）。 */
  version: string | null
  /** 当前已安装版本（仅更新时用于显示版本变化）。 */
  installedVersion: string | null
  phase: InstallPhase
  /** 安装运行中的真实步骤文案（后端下发）。 */
  detail: string | null
  /** Runtime 上报的真实下载百分比；总量未知时为空。 */
  progressPercent?: number | null
  /** Runtime 上报的已下载字节数与总字节数；非下载阶段为空。 */
  downloadedBytes?: number | null
  totalBytes?: number | null
  cancelling: boolean
  /** 「全部更新」批量排队的条目由批处理统一调度，不能单独取消。 */
  batch: boolean
  startedAt: number
  updatedAt: number
  /** 在下载面板里直接取消当前任务；后台自动恢复的任务没有该回调。 */
  cancel?: () => Promise<boolean>
}

const tasks = ref<Record<string, PluginDownloadTask>>({})

export function upsertPluginDownloadTask(
  task: Omit<PluginDownloadTask, 'startedAt' | 'updatedAt'> & {
    startedAt?: number
    updatedAt?: number
  }
): void {
  if (!isInstallPhaseActive(task.phase)) {
    removePluginDownloadTask(task.uid)
    return
  }
  const previous = tasks.value[task.uid]
  const now = Date.now()
  tasks.value = {
    ...tasks.value,
    [task.uid]: {
      ...task,
      startedAt: previous?.startedAt ?? task.startedAt ?? now,
      updatedAt: task.updatedAt ?? now,
    },
  }
}

export function removePluginDownloadTask(uid: string): void {
  if (!(uid in tasks.value)) return
  const next = { ...tasks.value }
  delete next[uid]
  tasks.value = next
}

export function clearPluginDownloadTasks(): void {
  if (!Object.keys(tasks.value).length) return
  tasks.value = {}
}

export function usePluginDownloadCenter() {
  const activeTasks = computed(() =>
    Object.values(tasks.value)
      .filter(task => isInstallPhaseActive(task.phase))
      .sort((left, right) => left.startedAt - right.startedAt)
  )
  const activeCount = computed(() => activeTasks.value.length)
  return { tasks, activeTasks, activeCount }
}
