import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import {
  downloadCenterApi,
  type DownloadStorageSummary,
  type DownloadTaskSnapshot,
  type MirrorStatusItem,
  type PrefetchRateLimitConfig,
} from './downloadCenterApi'

export type DockTab = 'tasks' | 'mirrors' | 'settings'
export type TaskFilter = 'all' | 'active' | 'finished'

const ACTIVE_STATES = new Set(['pending', 'running', 'retrying', 'cancelling'])

export function isTaskActive(task: Pick<DownloadTaskSnapshot, 'state'>): boolean {
  return ACTIVE_STATES.has(task.state)
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`
}

export function formatSpeed(bytesPerSec: number): string {
  if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return '0 B/s'
  return `${formatBytes(bytesPerSec)}/s`
}

export function taskProgressPercent(task: Pick<DownloadTaskSnapshot, 'downloaded' | 'total' | 'state'>): number {
  if (task.state === 'succeeded') return 100
  if (task.total <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((task.downloaded / task.total) * 100)))
}

export const useDownloadCenterStore = defineStore('download-center-v2', () => {
  const tasks = ref<DownloadTaskSnapshot[]>([])
  const activeCount = ref(0)
  const totalSpeed = ref(0)
  const rateLimit = ref<PrefetchRateLimitConfig>({
    enabled: true,
    limit_kbps: 1024,
    active_limit_kbps: 1024,
  })
  const networkFingerprint = ref('direct')
  const mirrors = ref<MirrorStatusItem[]>([])
  const storage = ref<DownloadStorageSummary>({
    cache_bytes: 0,
    cache_files: 0,
    cache_limit_mb: 1024,
    baseline_bytes: 0,
    baseline_count: 0,
    baseline_limit_mb: 2048,
    baselines: [],
  })

  const isOpen = ref(false)
  const activeTab = ref<DockTab>('tasks')
  const taskFilter = ref<TaskFilter>('all')
  const probingMirrors = ref(false)
  const savingSettings = ref(false)
  const pruningStorage = ref(false)
  const lastError = ref<string | null>(null)
  const initialized = ref(false)

  let timer: ReturnType<typeof setTimeout> | null = null
  let polling = false
  let inflight = false
  let subscribers = 0

  const activeTasks = computed(() => tasks.value.filter(isTaskActive))
  const finishedTasks = computed(() => tasks.value.filter(item => !isTaskActive(item)))

  const filteredTasks = computed(() => {
    const list =
      taskFilter.value === 'active'
        ? activeTasks.value
        : taskFilter.value === 'finished'
          ? finishedTasks.value
          : tasks.value
    return [...list].sort((left, right) => {
      const leftActive = isTaskActive(left) ? 1 : 0
      const rightActive = isTaskActive(right) ? 1 : 0
      if (leftActive !== rightActive) return rightActive - leftActive
      return (right.updated_at || 0) - (left.updated_at || 0)
    })
  })

  const aggregatePercent = computed(() => {
    if (activeTasks.value.length === 0) return 0
    const knownTotal = activeTasks.value.reduce((sum, item) => sum + Math.max(0, item.total), 0)
    if (knownTotal <= 0) return 0
    const downloaded = activeTasks.value.reduce(
      (sum, item) => sum + Math.max(0, Math.min(item.downloaded, item.total || item.downloaded)),
      0
    )
    return Math.max(0, Math.min(100, Math.round((downloaded / knownTotal) * 100)))
  })

  const hasThrottledPrefetch = computed(() =>
    activeTasks.value.some(item => item.priority === 'prefetch' && item.rate_limit_kbps > 0)
  )

  function scheduleNext() {
    if (!polling) return
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    const interval = activeCount.value > 0 || isOpen.value ? 900 : 5000
    timer = setTimeout(() => {
      void refresh()
    }, interval)
  }

  async function refresh(): Promise<void> {
    if (inflight) return
    inflight = true
    try {
      const response = await downloadCenterApi.getOverview()
      if (response.code === 200 && response.data) {
        const data = response.data
        tasks.value = data.tasks ?? []
        activeCount.value = data.active_count ?? activeTasks.value.length
        totalSpeed.value = data.total_speed ?? 0
        if (
          data.rate_limit &&
          (data.rate_limit.enabled !== rateLimit.value.enabled ||
            data.rate_limit.limit_kbps !== rateLimit.value.limit_kbps ||
            data.rate_limit.active_limit_kbps !== rateLimit.value.active_limit_kbps)
        ) {
          rateLimit.value = data.rate_limit
        }
        if (data.mirrors) {
          networkFingerprint.value = data.mirrors.network_fingerprint || 'direct'
          mirrors.value = data.mirrors.mirrors ?? []
        }
        if (data.storage) storage.value = data.storage
        lastError.value = null
        initialized.value = true
      }
    } catch (error) {
      lastError.value = error instanceof Error ? error.message : String(error)
    } finally {
      inflight = false
      scheduleNext()
    }
  }

  function start(): void {
    subscribers += 1
    if (polling) {
      void refresh()
      return
    }
    polling = true
    void refresh()
  }

  function stop(): void {
    subscribers = Math.max(0, subscribers - 1)
    if (subscribers > 0) return
    polling = false
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function setOpen(open: boolean): void {
    isOpen.value = open
    if (open) {
      void refresh()
    } else {
      scheduleNext()
    }
  }

  function toggleOpen(): void {
    setOpen(!isOpen.value)
  }

  async function promoteTask(task: DownloadTaskSnapshot): Promise<boolean> {
    const res = await downloadCenterApi.promote({ key: task.key, url: task.url })
    await refresh()
    return res.code === 200
  }

  async function cancelTask(task: DownloadTaskSnapshot): Promise<boolean> {
    const res = await downloadCenterApi.cancel({ key: task.key, url: task.url })
    await refresh()
    return res.code === 200
  }

  async function retryTask(task: DownloadTaskSnapshot): Promise<boolean> {
    const res = await downloadCenterApi.retry({ key: task.key, url: task.url })
    await refresh()
    return res.code === 200
  }

  async function clearFinished(): Promise<number> {
    const res = await downloadCenterApi.clearFinished()
    await refresh()
    return res.data?.removed ?? 0
  }

  async function probeMirrors(): Promise<void> {
    if (probingMirrors.value) return
    probingMirrors.value = true
    try {
      const res = await downloadCenterApi.probeMirrors(true)
      if (res.code === 200 && res.data?.status) {
        networkFingerprint.value = res.data.status.network_fingerprint || 'direct'
        mirrors.value = res.data.status.mirrors ?? []
      }
      lastError.value = null
    } catch (error) {
      lastError.value = error instanceof Error ? error.message : String(error)
    } finally {
      probingMirrors.value = false
    }
  }

  async function saveRateLimit(enabled: boolean, limitKbps: number): Promise<boolean> {
    savingSettings.value = true
    try {
      const safeKbps = Number.isFinite(limitKbps) ? limitKbps : 0
      const normalized = Math.max(0, Math.min(1048576, Math.round(safeKbps)))
      const res = await downloadCenterApi.updateRateLimit(enabled, normalized)
      if (res.code === 200 && res.data) {
        rateLimit.value = res.data
        lastError.value = null
        await refresh()
        return true
      }
      lastError.value = res.message || '保存失败'
      return false
    } catch (error) {
      lastError.value = error instanceof Error ? error.message : String(error)
      return false
    } finally {
      savingSettings.value = false
    }
  }

  async function pruneStorage(includeCache: boolean, includeBaselines: boolean): Promise<void> {
    pruningStorage.value = true
    try {
      const res = await downloadCenterApi.pruneStorage(includeCache, includeBaselines)
      if (res.code === 200 && res.data?.storage) {
        storage.value = res.data.storage
      }
      await refresh()
    } finally {
      pruningStorage.value = false
    }
  }

  return {
    tasks,
    activeTasks,
    finishedTasks,
    filteredTasks,
    activeCount,
    totalSpeed,
    aggregatePercent,
    hasThrottledPrefetch,
    rateLimit,
    networkFingerprint,
    mirrors,
    storage,
    isOpen,
    activeTab,
    taskFilter,
    probingMirrors,
    savingSettings,
    pruningStorage,
    lastError,
    initialized,
    start,
    stop,
    refresh,
    setOpen,
    toggleOpen,
    promoteTask,
    cancelTask,
    retryTask,
    clearFinished,
    probeMirrors,
    saveRateLimit,
    pruneStorage,
  }
})

/**
 * 限速草稿控制器：仅在草稿干净或保存成功后与服务端同步，避免周期轮询覆盖用户正在输入的自定义值。
 */
export function useRateLimitDraft(store: ReturnType<typeof useDownloadCenterStore>) {
  const draftEnabled = ref(store.rateLimit.enabled)
  const draftKbps = ref(store.rateLimit.limit_kbps)
  const isKbpsDirty = ref(false)

  watch(
    () => [store.rateLimit.enabled, store.rateLimit.limit_kbps] as const,
    ([enabled, limitKbps]) => {
      if (!store.savingSettings) {
        draftEnabled.value = enabled
      }
      if (!isKbpsDirty.value) {
        draftKbps.value = limitKbps
      }
    },
    { immediate: true }
  )

  function updateDraftKbps(value: number | string | null): void {
    const parsed = typeof value === 'number' ? value : Number(value)
    draftKbps.value = Number.isFinite(parsed) ? parsed : 0
    isKbpsDirty.value = draftKbps.value !== store.rateLimit.limit_kbps
  }

  async function toggleEnabled(enabled: boolean): Promise<boolean> {
    draftEnabled.value = enabled
    const ok = await store.saveRateLimit(enabled, store.rateLimit.limit_kbps)
    draftEnabled.value = store.rateLimit.enabled
    return ok
  }

  async function applyPreset(kbps: number): Promise<boolean> {
    const prevKbps = draftKbps.value
    draftEnabled.value = true
    draftKbps.value = kbps
    const ok = await store.saveRateLimit(true, kbps)
    if (ok) {
      isKbpsDirty.value = false
      draftEnabled.value = store.rateLimit.enabled
      draftKbps.value = store.rateLimit.limit_kbps
    } else {
      draftEnabled.value = store.rateLimit.enabled
      draftKbps.value = isKbpsDirty.value ? prevKbps : store.rateLimit.limit_kbps
    }
    return ok
  }

  async function applyCustom(): Promise<boolean> {
    const submittedKbps = draftKbps.value
    const ok = await store.saveRateLimit(draftEnabled.value, submittedKbps)
    if (ok) {
      draftEnabled.value = store.rateLimit.enabled
      if (draftKbps.value === submittedKbps) {
        isKbpsDirty.value = false
        draftKbps.value = store.rateLimit.limit_kbps
      }
    }
    return ok
  }

  return {
    draftEnabled,
    draftKbps,
    isKbpsDirty,
    updateDraftKbps,
    toggleEnabled,
    applyPreset,
    applyCustom,
  }
}
