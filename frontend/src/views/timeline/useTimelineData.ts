import { keepPreviousData, useQuery } from '@tanstack/vue-query'
import { computed, type ComputedRef } from 'vue'
import { useSettingsApi } from '@/composables/useSettingsApi'
import { translate as t } from '@/i18n'
import { useConfigQuery } from '@/services/configUiSync'
import { DAY, type Clock } from './model/clock'
import { planFromQueues } from './model/queues'
import type { QueueSource, QueueWrite } from './model/queueFields'
import type { Lane, LaneKind, TimelineScript } from './model/types'
import * as timelineApi from './timelineApi'

/** 跑过的读多少天；页面能翻到上一周 */
const HISTORY_DAYS = 14

const NO_LANES: Lane[] = []

/** 模拟器和会话有自己的名字，其余的按哪一类叫；删掉的模拟器、会话只剩 id。 */
function named({ id, kind, name, custom }: Lane & { custom: boolean }): Lane {
  if (custom) return { id, kind, name }
  const key = id.slice(id.indexOf(':') + 1)
  const text = {
    desktop: () => t('core.timeline.lane.main'),
    session: () =>
      id === 'desktop'
        ? t('core.timeline.lane.desktop')
        : t('core.timeline.lane.session', { name: name || key }),
    emulator: () => name || `${t('core.timeline.bin.filter.emulator')} ${key.slice(0, 8)}`,
    background: () =>
      key === '1'
        ? t('core.timeline.lane.background')
        : t('core.timeline.lane.backgroundN', { n: key }),
  }[kind]()
  return { id, kind, name: text }
}

function kindOfLane(id: string): LaneKind {
  if (id === 'main') return 'desktop'
  if (id.startsWith('emu:')) return 'emulator'
  return id.startsWith('bg:') ? 'background' : 'session'
}

/** 时间轴从后端读的全部：队列、托管、行、跑过的记录，和写回。 */
export function useTimelineData(clock: ComputedRef<Clock>) {
  const { updateSettings } = useSettingsApi()
  const query = useConfigQuery({
    queryKey: ['config', 'timeline'],
    queryFn: timelineApi.fetchBoard,
  })
  const board = computed(() => query.data.value)

  const scripts = computed<TimelineScript[]>(() =>
    (board.value?.scripts ?? []).map(script => ({
      id: script.id,
      name: script.name,
      type: script.type,
      users: script.users,
      lane: script.lane,
      lanes: script.lanes,
      takesTurns: script.takesTurns,
      estimate: script.estimateMinutes,
    }))
  )
  const fileEstimates = computed(() => board.value?.fileEstimates ?? {})
  const lanes = computed<Lane[]>(() => board.value?.lanes?.map(named) ?? NO_LANES)
  const addableLanes = computed<Lane[]>(() => board.value?.addableLanes?.map(named) ?? NO_LANES)
  // 单独算：过零点只有时刻要重算，source 换了就是重新读到了
  const source = computed<QueueSource>(() => timelineApi.queueSource(board.value, scripts.value))
  const saved = computed(() => ({
    ...planFromQueues({ ...source.value, lanes: lanes.value, clock: clock.value }),
    source: source.value,
  }))

  // 前两周的有几兆，跑完一块一般只重读今天的
  const today = computed(() => clock.value.base.getTime())
  const fetchDays = (from: number, to: number) =>
    timelineApi.fetchRuns(clock.value.toDate(from * DAY), clock.value.toDate(to * DAY))
  const before = useQuery({
    queryKey: ['timeline-runs', 'before', today],
    queryFn: () => fetchDays(-HISTORY_DAYS, 0),
    staleTime: Infinity,
    placeholderData: keepPreviousData,
  })
  const latest = useQuery({
    queryKey: ['timeline-runs', 'latest', today],
    queryFn: () => fetchDays(0, 1),
    placeholderData: keepPreviousData,
  })
  const records = computed(() => {
    const fresh = latest.data.value ?? []
    // 跨零点的两边都有
    const known = new Set(fresh.map(record => record.recordId))
    return [...(before.data.value ?? []).filter(({ recordId }) => !known.has(recordId)), ...fresh]
  })

  const reload = async () => {
    const result = await query.refetch({ cancelRefetch: true })
    if (result.error) throw result.error
  }

  /** 行只记先后和自己起的名字；ids 是界面上现在有哪几行。 */
  async function saveRows(ids: readonly string[], names: Record<string, string> = {}) {
    const custom = board.value?.lanes?.filter(lane => lane.custom) ?? []
    const rows = ids.map(id => ({
      Id: id,
      Name: names[id] ?? custom.find(lane => lane.id === id)?.name ?? '',
    }))
    if (await updateSettings({ Timeline: { Rows: rows } })) await reload()
  }

  return {
    loading: computed(() => query.isPending.value),
    error: computed(() => query.error.value?.message ?? ''),
    reload,
    /** 跑完一次用时变了；正在读就等它，不能打断写回后的那次重读 */
    refresh: async () => void (await query.refetch({ cancelRefetch: false })),
    scripts,
    saved,
    records,
    /** late：有昨天受理的刚跑完，昨天那一份也重读 */
    reloadRecords: async (late: boolean) =>
      void (await Promise.all([latest.refetch(), late && before.refetch()])),
    fileEstimates,
    wakeEnabled: computed(() => board.value?.wakeEnabled ?? false),
    apply: (writes: QueueWrite[]) => timelineApi.applyWrites(writes, saved.value.source),
    logOf: timelineApi.fetchRunLog,

    collapsed: computed(() => board.value?.collapsed ?? false),
    saveCollapsed: (collapsed: boolean) => updateSettings({ Timeline: { Collapsed: collapsed } }),

    addableLanes,
    /** 没存过、也没排着东西的一行 */
    laneOf: (id: string): Lane =>
      addableLanes.value.find(lane => lane.id === id) ??
      named({ id, kind: kindOfLane(id), name: '', custom: false }),
    saveRows,
  }
}
