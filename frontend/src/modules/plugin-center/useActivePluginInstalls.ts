import { computed, getCurrentScope, onScopeDispose, ref } from 'vue'
import type { PluginBatchSnapshot } from '../../../electron/services/runtime/pluginConflictReport'
import { byteProgressOf } from './pluginMetrics'

const ACTIVE_BATCH_PHASES = new Set(['planning', 'applying', 'handoff'])

/** 主进程里仍在进行的插件安装（插件中心页已卸载时供全局下载入口接回显示）。 */
export interface ActivePluginInstall {
  configUid: string
  message: string | null
  cancelling: boolean
  /** 当前所处阶段：handoff 阶段允许展示为重启中，且不可取消。 */
  phase: 'running' | 'restarting'
  progressPercent: number | null
  /** Runtime 上报的已下载字节数与总字节数；非下载阶段为空。 */
  downloadedBytes?: number | null
  totalBytes?: number | null
  canCancel: boolean
}

const progressPercentOf = (snapshot: PluginBatchSnapshot): number | null => {
  const percent = snapshot.progress?.percent
  if (typeof percent !== 'number' || !Number.isFinite(percent)) return null
  return Math.max(0, Math.min(100, Math.round(percent)))
}

/**
 * 全局在途插件安装：订阅主进程的批量插件变更快照（planning/applying/handoff），
 * 让下载入口在离开插件中心后仍能看到真实步骤与进度，并在预检/应用阶段取消。
 */
export function useActivePluginInstalls(enabled = true) {
  const installs = ref<ActivePluginInstall[]>([])
  let latest: PluginBatchSnapshot | null = null
  let disposed = false
  let timer: ReturnType<typeof setInterval> | undefined
  let off: (() => void) | undefined

  const apply = (snapshot: PluginBatchSnapshot | null | undefined) => {
    latest = snapshot ?? null
    if (
      !snapshot ||
      !ACTIVE_BATCH_PHASES.has(snapshot.phase) ||
      !snapshot.selection?.installs.length
    ) {
      installs.value = []
      return
    }
    const restarting = snapshot.phase === 'handoff'
    const message = snapshot.message ?? null
    const percent = restarting ? null : progressPercentOf(snapshot)
    const byteProgress = restarting ? null : byteProgressOf(snapshot.progress)
    installs.value = snapshot.selection.installs.map(item => ({
      configUid: item.uid,
      message,
      cancelling: false,
      phase: restarting ? 'restarting' : 'running',
      progressPercent: percent,
      downloadedBytes: byteProgress?.current ?? null,
      totalBytes: byteProgress?.total ?? null,
      canCancel: snapshot.phase === 'planning' || snapshot.phase === 'applying',
    }))
  }

  const refresh = async () => {
    const api = typeof window === 'undefined' ? undefined : window.electronAPI
    if (!api?.pluginBatchStatus) {
      apply(null)
      return
    }
    try {
      const result = await api.pluginBatchStatus()
      if (!disposed) apply(result.available ? result.snapshot : null)
    } catch {
      if (!disposed) apply(null)
    }
  }

  const cancel = async (): Promise<boolean> => {
    const api = typeof window === 'undefined' ? undefined : window.electronAPI
    const operationId = latest?.operationId
    const phase = latest?.phase
    if (!api?.pluginBatchCancel || !operationId || (phase !== 'planning' && phase !== 'applying'))
      return false
    await api.pluginBatchCancel(operationId)
    await refresh()
    return true
  }

  if (enabled && typeof window !== 'undefined') {
    off = window.electronAPI?.onPluginBatch?.(next => {
      if (!disposed) apply(next)
    })
    void refresh()
    timer = setInterval(() => {
      if (disposed) return
      if (typeof document !== 'undefined' && document.hidden) return
      void refresh()
    }, 1500)
  }

  if (getCurrentScope())
    onScopeDispose(() => {
      disposed = true
      off?.()
      if (timer !== undefined) clearInterval(timer)
    })

  return {
    installs: computed(() => installs.value),
    canCancel: computed(() => installs.value.some(install => install.canCancel)),
    refetch: refresh,
    cancel,
  }
}
