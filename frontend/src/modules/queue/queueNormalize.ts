import type { QueueItemRow } from './useQueueItems'
import type { QueueTimeSet } from './useQueueTimeSets'
import { sortWeekdays } from './queueFormat'

export function normalizeQueueItems(response: {
  index?: Array<{ uid: string }>
  data?: Record<
    string,
    { Info?: Record<string, any> | null; Schedule?: Record<string, any> | null }
  >
}): QueueItemRow[] {
  const list: QueueItemRow[] = []
  for (const entry of response.index ?? []) {
    const raw = response.data?.[entry.uid]
    if (!raw?.Info) continue
    list.push({
      id: entry.uid,
      session: raw.Info.ExecutionSession ?? 'inherit',
      script: raw.Info.ScriptId || '-',
      userIds: raw.Info.UserIds ?? null,
      schedule: {
        ...(raw.Schedule || {}),
        Days: sortWeekdays(raw.Schedule?.Days || []),
      },
    })
  }
  return list
}

export function normalizeQueueTimeSets(response: {
  index?: Array<{ uid: string }>
  data?: Record<string, { Info?: Record<string, any> | null }>
}): QueueTimeSet[] {
  const list: QueueTimeSet[] = []
  for (const entry of response.index ?? []) {
    const raw = response.data?.[entry.uid]
    if (!raw?.Info) continue
    list.push({
      id: entry.uid,
      time: raw.Info.Time || '00:00',
      localTime: raw.Info.local_time ?? undefined,
      enabled: Boolean(raw.Info.Enabled),
      days: sortWeekdays(raw.Info.Days || []),
      scheduleType: raw.Info.schedule_type,
      startDate: raw.Info.start_date,
      intervalDays: raw.Info.interval_days,
      nextRunAt: raw.Info.next_run_at,
    })
  }
  return list
}
