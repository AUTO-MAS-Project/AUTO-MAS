import type { Query, QueryFunctionContext, QueryKey } from '@tanstack/vue-query'
import { useQuery } from '@tanstack/vue-query'
import { computed, onActivated, onDeactivated, ref, toValue, type MaybeRefOrGetter } from 'vue'
import { queryClient } from '@/platform/services/queryClient'
import { pluginBatchHandoff } from '@/platform/plugins/pluginHandoff'
import { connectionState, onConnected, onDisconnected } from '@/platform/websocket/connection'
import { subscribe, unsubscribe } from '@/platform/websocket/subscriptions'
import { WS_CONFIG_UI_CHANGED, WS_ID_CONFIG } from '@/platform/websocket/types'

export interface ConfigSnapshot {
  uiSources?: readonly string[]
}

/** 复用现有页面回读逻辑，并把它读取的快照登记给 QueryClient。 */
export function useConfigLoader<T>(
  key: MaybeRefOrGetter<QueryKey>,
  load: (read: (snapshot: ConfigSnapshot) => void) => Promise<T>
) {
  const enabled = ref(false)
  const query = useConfigQuery({
    queryKey: key,
    enabled,
    queryFn: async ({ queryKey }) => {
      const sources = new Set<string>()
      const value = await load(snapshot => snapshot.uiSources?.forEach(uid => sources.add(uid)))
      const previous = queryClient.getQueryData<ConfigSnapshot>(queryKey)
      return { value, uiSources: sources.size ? [...sources] : (previous?.uiSources ?? []) }
    },
  })
  return async () => {
    enabled.value = true
    const result = await query.refetch({ cancelRefetch: false })
    if (result.error) throw result.error
    return result.data?.value
  }
}

export function useConfigQuery<T extends ConfigSnapshot>(options: {
  queryKey: MaybeRefOrGetter<QueryKey>
  queryFn: (context: QueryFunctionContext) => Promise<T>
  enabled?: MaybeRefOrGetter<boolean>
}) {
  const shown = ref(true)
  onActivated(() => (shown.value = true))
  onDeactivated(() => (shown.value = false))
  return useQuery({
    queryKey: computed(() => toValue(options.queryKey)),
    queryFn: options.queryFn,
    enabled: computed(() => shown.value && toValue(options.enabled ?? true)),
    meta: { configSnapshot: true },
  })
}

let stop: (() => void) | undefined

export function bootstrapConfigUiSync(): void {
  if (stop) return
  const cache = queryClient.getQueryCache()
  const changed = new Set<string>()
  // 已命中旧快照或重连时必须刷新；其余通知等新快照返回后核对来源。
  const pending = new Map<Query, 'refresh' | Set<string>>()
  let flushTimer: number | undefined
  let pollTimer: number | undefined

  // 同一批通知只让 QueryClient 筛选一次失效目标，避免每个命中项都遍历整个缓存。
  function refresh(queries: Iterable<Query>) {
    // 计划内停机时跳过断线轮询和已排队的旧通知，重连后统一回读。
    if (pluginBatchHandoff.value && connectionState().value !== 'open') return
    const active = new Set<Query>()
    for (const query of queries) {
      if (query.state.fetchStatus !== 'idle') pending.set(query, 'refresh')
      else if (query.isActive()) active.add(query)
      else query.invalidate()
    }
    if (active.size) {
      void queryClient.invalidateQueries({
        predicate: query => active.has(query),
        refetchType: 'active',
      })
    }
  }

  const subscription = subscribe({ id: WS_ID_CONFIG, type: WS_CONFIG_UI_CHANGED }, ({ data }) => {
    for (const uid of data.nodeUids) changed.add(uid)
    if (flushTimer !== undefined) return
    flushTimer = window.setTimeout(() => {
      flushTimer = undefined
      const affected: Query[] = []
      for (const query of cache.getAll()) {
        if (!query.meta?.configSnapshot) continue
        const snapshot = query.state.data as ConfigSnapshot | undefined
        if (snapshot?.uiSources?.some(uid => changed.has(uid))) {
          affected.push(query)
        } else if (query.state.fetchStatus === 'fetching') {
          const sources = pending.get(query)
          if (!sources) pending.set(query, new Set(changed))
          else if (sources !== 'refresh') changed.forEach(uid => sources.add(uid))
        }
      }
      changed.clear()
      refresh(affected)
    }, 25)
  })

  const unsubscribeCache = cache.subscribe(({ type, query }) => {
    if (type === 'removed') pending.delete(query)
    if (type !== 'updated' || query.state.fetchStatus !== 'idle') return
    const received = pending.get(query)
    if (!received) return
    pending.delete(query)
    const snapshot = query.state.data as ConfigSnapshot | undefined
    if (received === 'refresh' || snapshot?.uiSources?.some(uid => received.has(uid))) {
      queueMicrotask(() => refresh([query]))
    }
  })

  function stopPolling() {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }

  function syncPolling() {
    stopPolling()
    const state = connectionState().value
    if (state === 'open' || state === 'superseded' || document.hidden) return
    pollTimer = window.setInterval(() => {
      refresh(
        cache.findAll({
          type: 'active',
          fetchStatus: 'idle',
          predicate: query => query.meta?.configSnapshot === true,
        })
      )
    }, 5000)
  }

  const offConnected = onConnected(() => {
    stopPolling()
    refresh(cache.findAll({ predicate: query => query.meta?.configSnapshot === true }))
  })
  const offDisconnected = onDisconnected(syncPolling)
  document.addEventListener('visibilitychange', syncPolling)
  syncPolling()
  stop = () => {
    unsubscribe(subscription)
    unsubscribeCache()
    offConnected()
    offDisconnected()
    document.removeEventListener('visibilitychange', syncPolling)
    window.clearTimeout(flushTimer)
    stopPolling()
  }
}

export function disposeConfigUiSync(): void {
  stop?.()
  stop = undefined
}
