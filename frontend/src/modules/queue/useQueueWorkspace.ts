import { nextTick, onScopeDispose, ref, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { Service as ApiService } from '@/api'
import { queueApi } from '@/core/tasks/useQueueApi'
import { displayUtcOffset } from '@/core/runtime/hostTime'
import { parseConfigTime } from '@/core/runtime/configDateTime'
import { useConfigLoader } from '@/core/config/configUiSync'
import type { ComponentHint, QueueConfig_Cycle, QueueConfig_Info } from '@/api'
import type { QueueItemRow } from './useQueueItems'
import type { QueueTimeSet } from './useQueueTimeSets'
import { nextQueuePageInstance } from './useQueueScopedList'
import { applyQueueOrder, saveQueueOrder, loadQueueOrder } from './queueOrder'
import { formatQueueTimingSummary } from './queueFormat'
import { normalizeQueueItems, normalizeQueueTimeSets } from './queueNormalize'

export { normalizeQueueItems, normalizeQueueTimeSets }

export interface QueueWorkspaceRecord {
  id: string
  name: string
  info: QueueConfig_Info
  cycle: QueueConfig_Cycle
  hints: ComponentHint[]
  items: QueueItemRow[]
  times: QueueTimeSet[]
  listsLoaded: boolean
}

export interface QueueChangeLog {
  key: string
  queueName: string
  itemName: string
  field: string
  before: string
  after: string
  undo?: () => unknown
}

const queueSaveTails = new Map<string, Promise<void>>()

/** 按队列/行串行排队写请求，保证后端写入与本地回写顺序等于操作顺序。 */
export async function runInQueueOrder<T>(key: string, task: () => Promise<T>): Promise<T> {
  const previous = queueSaveTails.get(key)
  const turn = previous ? previous.then(task) : task()
  const settled = turn.then(
    () => {},
    () => {}
  )
  queueSaveTails.set(key, settled)
  try {
    return await turn
  } finally {
    if (queueSaveTails.get(key) === settled) queueSaveTails.delete(key)
  }
}

export function useQueueWorkspaceData() {
  const { t } = useI18n()
  const logger = window.electronAPI.getLogger('调度队列')
  const pageInstance = nextQueuePageInstance()

  let alive = true
  onScopeDispose(() => {
    alive = false
  })

  const queues = ref<QueueWorkspaceRecord[]>([])
  const loading = ref(true)
  const loadError = ref('')
  const change = shallowRef<QueueChangeLog | null>(null)
  const freshNonce = ref(0)
  const lastFresh = shallowRef<{ key: string; field: string; value: string; nonce: number } | null>(
    null
  )

  const recordChange = (entry: QueueChangeLog) => {
    change.value = entry
    freshNonce.value += 1
    lastFresh.value = {
      key: entry.key,
      field: entry.field,
      value: entry.after,
      nonce: freshNonce.value,
    }
  }

  const displayTime = (raw: string): string => {
    const parsed = parseConfigTime(raw, displayUtcOffset())
    return parsed?.isValid() ? parsed.format('HH:mm') : raw.slice(0, 5)
  }

  const timingSummary = (q: QueueWorkspaceRecord): string =>
    formatQueueTimingSummary(q.info, q.cycle?.IntervalMinutes, q.times, displayTime, t)

  async function loadQueueLists(queueId: string): Promise<void> {
    const [itemsRes, timesRes] = await Promise.all([
      queueApi.getItems({ queueId }),
      ApiService.getTimeSetApiQueueTimeGetPost({ queueId }),
    ])
    if (!alive) return
    const target = queues.value.find(item => item.id === queueId)
    if (!target) return
    if (itemsRes.code === 200) target.items = normalizeQueueItems(itemsRes)
    if (timesRes.code === 200) target.times = normalizeQueueTimeSets(timesRes)
    target.listsLoaded = true
  }

  const refreshQueueConfig = async (queueId: string): Promise<void> => {
    try {
      const response = await queueApi.getQueues({})
      if (!alive || response.code !== 200 || !response.data) return
      const raw = response.data[queueId]
      const target = queues.value.find(item => item.id === queueId)
      if (!raw || !target) return
      target.info = { ...(raw.Info ?? {}) }
      target.cycle = { ...(raw.Cycle ?? {}) }
      target.hints = (raw.ui?.hints?.Cycle ?? []) as ComponentHint[]
      target.name = raw.Info?.Name || target.name
    } catch (error) {
      logger.error(`刷新队列配置失败: ${String(error)}`)
    }
  }

  const fetchAllQueues = useConfigLoader(['config', 'queues', pageInstance], async read => {
    if (!queues.value.length) loading.value = true
    loadError.value = ''
    try {
      const response = await queueApi.getQueues({})
      read(response)
      if (!alive) return
      if (response.code !== 200) {
        loadError.value = response.message || t('core.queue.toast.loadQueueFailed')
        queues.value = []
        return
      }
      const existingById = new Map(queues.value.map(item => [item.id, item]))
      const rawQueues: QueueWorkspaceRecord[] = (response.index ?? []).map(entry => {
        const raw = response.data?.[entry.uid]
        const prev = existingById.get(entry.uid)
        return {
          id: entry.uid,
          name: raw?.Info?.Name || t('core.queue.newQueueName'),
          info: { ...(raw?.Info ?? {}) },
          cycle: { ...(raw?.Cycle ?? {}) },
          hints: (raw?.ui?.hints?.Cycle ?? []) as ComponentHint[],
          items: prev?.items ?? [],
          times: prev?.times ?? [],
          listsLoaded: prev?.listsLoaded ?? false,
        }
      })
      queues.value = applyQueueOrder(rawQueues, loadQueueOrder())
      await nextTick()
      if (!alive) return
      await Promise.all(
        queues.value.map(q =>
          loadQueueLists(q.id).catch(error => {
            logger.error(`加载队列子项失败(${q.id}): ${String(error)}`)
          })
        )
      )
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error)
      logger.error(`获取队列列表失败: ${msg}`)
      loadError.value = msg
    } finally {
      if (alive) loading.value = false
    }
  })

  const persistQueueOrder = () => {
    saveQueueOrder(queues.value.map(item => item.id))
  }

  const handleError = (fallbackKey: string, error: unknown) => {
    const msg = error instanceof Error ? error.message : String(error)
    message.error(msg || t(fallbackKey))
  }

  const undoLastChange = async () => {
    const current = change.value
    if (!current?.undo) return
    change.value = null
    try {
      await current.undo()
    } catch (error) {
      handleError('core.queue.toast.saveFailed', error)
    }
  }

  return {
    queues,
    loading,
    loadError,
    change,
    lastFresh,
    displayTime,
    timingSummary,
    recordChange,
    loadQueueLists,
    refreshQueueConfig,
    fetchAllQueues,
    persistQueueOrder,
    undoLastChange,
    handleError,
    isAlive: () => alive,
  }
}
