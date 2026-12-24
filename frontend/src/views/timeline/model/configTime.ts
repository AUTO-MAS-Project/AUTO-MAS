import dayjs from 'dayjs'
import utc from 'dayjs/plugin/utc'
import { parseConfigTime, serializeConfigTime } from '@/utils/configDateTime'
import { displayUtcOffset, usesHostZone } from '@/utils/hostTime'
import { DAY, dayOf, mod, type Clock } from './clock'
import type { DayIndex, Minute } from './types'

dayjs.extend(utc)

const pad = (value: number) => String(value).padStart(2, '0')

/**
 * 接口上的时刻换成主机墙钟：交回的 Date 要用本地 getter 读，读出来就是主机上的钟点。
 * 桌面端直接用浏览器时区，跨夏令时的日期也对；远程网页只知道主机现在的偏移，按它平移。
 */
export function hostWall(time: Date): Date {
  if (!usesHostZone()) return time
  const host = new Date(time.getTime() + displayUtcOffset() * 60_000)
  return new Date(
    host.getUTCFullYear(),
    host.getUTCMonth(),
    host.getUTCDate(),
    host.getUTCHours(),
    host.getUTCMinutes(),
    host.getUTCSeconds(),
    host.getUTCMilliseconds()
  )
}

export function minuteFromIso(value: string | null | undefined, clock: Clock): Minute | null {
  if (!value) return null
  const time = new Date(value)
  if (Number.isNaN(time.getTime())) return null
  // 不带偏移的文本本来就是主机钟点，不再平移
  const zoned = /(?:Z|[+-]\d{2}:?\d{2})$/.test(value)
  return clock.toMinute(zoned ? hostWall(time) : time)
}

export function isoFromMinute(minute: Minute, clock: Clock): string {
  const wall = dayjs(clock.toDate(minute))
  const text = wall.format('YYYY-MM-DDTHH:mm:ss')
  return text + (usesHostZone() ? dayjs.utc().utcOffset(displayUtcOffset()) : wall).format('Z')
}

/** 只跑这一次的那天，存的是主机上的日期。 */
export function dayFromDate(value: string | null | undefined, clock: Clock): DayIndex | null {
  const match = value?.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!match) return null
  return dayOf(clock.toMinute(new Date(+match[1], +match[2] - 1, +match[3])))
}

export const dateFromDay = (day: DayIndex, clock: Clock): string =>
  dayjs(clock.toDate(day * DAY)).format('YYYY-MM-DD')

/** 定时只看钟点，日期没有意义；换算和调度队列页的定时行用同一套。 */
export function slotMinute(value: string | null | undefined): number | null {
  const time = value ? parseConfigTime(value) : undefined
  return time ? time.hour() * 60 + time.minute() : null
}

/** 只换钟点，原来的日期和秒留着，改回去时才和原来一样。 */
export function withSlotMinute(value: string | null | undefined, minute: number): string {
  const inDay = mod(Math.round(minute), DAY)
  const base = value ? parseConfigTime(value) : undefined
  if (!value || !base) {
    return serializeConfigTime(`${pad(Math.floor(inDay / 60))}:${pad(inDay % 60)}`)
  }
  return serializeConfigTime(base.hour(Math.floor(inDay / 60)).minute(inDay % 60), value)
}
