import type { QueueConfig_Info } from '@/api'

export type QueueWeekday =
  | 'Monday'
  | 'Tuesday'
  | 'Wednesday'
  | 'Thursday'
  | 'Friday'
  | 'Saturday'
  | 'Sunday'

export const WEEKDAY_ORDER: QueueWeekday[] = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
]

export const WEEKDAYS_ONLY: QueueWeekday[] = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
]

export const WEEKEND_ONLY: QueueWeekday[] = ['Saturday', 'Sunday']

export function sortWeekdays(days: readonly string[]): QueueWeekday[] {
  const valid = new Set<string>(WEEKDAY_ORDER)
  return [...new Set(days)]
    .filter((day): day is QueueWeekday => valid.has(day))
    .sort((a, b) => WEEKDAY_ORDER.indexOf(a) - WEEKDAY_ORDER.indexOf(b))
}

export function isSameDaySet(a: readonly string[], b: readonly string[]): boolean {
  const left = sortWeekdays(a)
  const right = sortWeekdays(b)
  return left.length === right.length && left.every((day, index) => day === right[index])
}

type TranslateFn = (key: string, params?: Record<string, unknown>) => string

/** 简洁描述星期集合（每天 / 工作日 / 周末 / 周一、周三 / 未选择）。 */
export function formatWeekdaySummary(days: readonly string[], t: TranslateFn): string {
  const sorted = sortWeekdays(days)
  if (!sorted.length) return t('core.queue.flow.noDays')
  if (sorted.length === 7) return t('core.queue.flow.everyDay')
  if (isSameDaySet(sorted, WEEKDAYS_ONLY)) return t('core.queue.flow.weekdays')
  if (isSameDaySet(sorted, WEEKEND_ONLY)) return t('core.queue.flow.weekend')
  return sorted.map(day => t(`core.queue.time.${day}`)).join(t('core.queue.flow.listSeparator'))
}

/** 将分钟数格式化为易读的循环间隔文本（如「8 小时」「1 小时 30 分钟」「45 分钟」）。 */
export function formatCycleDuration(minutes: number, t: TranslateFn): string {
  const safe = Math.max(1, Math.round(minutes || 1))
  const hours = Math.floor(safe / 60)
  const rest = safe % 60
  if (hours && rest) return t('core.queue.flow.durationHoursMinutes', { hours, minutes: rest })
  if (hours) return t('core.queue.flow.durationHours', { hours })
  return t('core.queue.flow.durationMinutes', { minutes: rest })
}

/** 汇总单条队列的触发方式文本（定时 / 循环 / 启动时 / 手动启动）。 */
export function formatQueueTimingSummary(
  info: QueueConfig_Info | null | undefined,
  cycleMinutes: number | null | undefined,
  times: readonly {
    time: string
    localTime?: string
    enabled: boolean
    days: readonly string[]
    scheduleType?: 'weekly' | 'calendar_interval'
    startDate?: string
    intervalDays?: number
  }[],
  displayTime: (raw: string) => string,
  t: TranslateFn
): string {
  const parts: string[] = []
  if (info?.TimeEnabled) {
    const enabled = times.filter(
      item => item.enabled && (item.scheduleType === 'calendar_interval' || item.days.length > 0)
    )
    if (enabled.length) {
      parts.push(
        enabled
          .map(item =>
            item.scheduleType === 'calendar_interval'
              ? t('core.queue.calendar.summary', {
                  start: item.startDate ?? '',
                  days: item.intervalDays ?? 2,
                  time: item.localTime?.slice(0, 5) ?? displayTime(item.time),
                })
              : `${formatWeekdaySummary(item.days, t)} ${displayTime(item.time)}`
          )
          .join(t('core.queue.flow.listSeparator'))
      )
    } else {
      parts.push(t('core.queue.flow.noActiveTime'))
    }
  }
  if (info?.CycleEnabled) {
    parts.push(
      t('core.queue.flow.everyInterval', {
        duration: formatCycleDuration(cycleMinutes ?? 480, t),
      })
    )
  }
  if (info?.StartUpMode === 'Always') parts.push(t('core.queue.flow.onStartAlways'))
  else if (info?.StartUpMode === 'DailyFirst') parts.push(t('core.queue.flow.onStartDailyFirst'))
  return parts.join(' · ') || t('core.queue.flow.manualTrigger')
}

/** 格式化 24 小时制输入（如 0425 → 04:25），非法返回 null。 */
export function normalizeClockInput(raw: string): string | null {
  const compact = raw.trim().replace(/^(\d{2})(\d{2})$/, '$1:$2')
  const match = compact.match(/^(\d{2}):(\d{2})$/)
  if (!match) return null
  const hour = Number(match[1])
  const minute = Number(match[2])
  if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return null
  return `${match[1]}:${match[2]}`
}
