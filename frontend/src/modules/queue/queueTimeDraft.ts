import type { QueueTimeSet, QueueTimeSetPatch } from './useQueueTimeSets'
import { sortWeekdays } from './queueFormat'

export type QueueTimeDraft = {
  scheduleType: 'weekly' | 'calendar_interval'
  startDate: string
  intervalDays: number | null
  timeHHmm: string
  days: string[]
}
export type QueueTimeDraftField = keyof QueueTimeDraft

export function timeSetClock(
  ts: Pick<QueueTimeSet, 'time' | 'scheduleType' | 'localTime'>,
  displayTime: (raw: string) => string
): string {
  return ts.scheduleType === 'calendar_interval' && ts.localTime
    ? ts.localTime.slice(0, 5)
    : displayTime(ts.time)
}

export function timeSetDraftValues(
  ts: QueueTimeSet,
  displayTime: (raw: string) => string
): QueueTimeDraft {
  return {
    scheduleType: ts.scheduleType ?? 'weekly',
    startDate: ts.startDate ?? '',
    intervalDays: ts.intervalDays ?? 2,
    timeHHmm: timeSetClock(ts, displayTime),
    days: [...ts.days],
  }
}

/** 只写用户修改的字段；切换类型时带上目标规则所需的日期和钟点。 */
export function timeSetDraftPatch(
  draft: QueueTimeDraft,
  fields: ReadonlySet<QueueTimeDraftField>
): QueueTimeSetPatch {
  const patch: QueueTimeSetPatch = {}
  if (fields.has('days')) patch.days = sortWeekdays(draft.days)
  if (fields.has('timeHHmm')) patch.timeHHmm = draft.timeHHmm
  if (fields.has('startDate')) patch.startDate = draft.startDate
  if (fields.has('intervalDays')) patch.intervalDays = Number(draft.intervalDays)
  if (fields.has('scheduleType')) {
    patch.scheduleType = draft.scheduleType
    patch.timeHHmm = draft.timeHHmm
    if (draft.scheduleType === 'calendar_interval') {
      patch.startDate = draft.startDate
      patch.intervalDays = Number(draft.intervalDays)
    }
  }
  return patch
}
