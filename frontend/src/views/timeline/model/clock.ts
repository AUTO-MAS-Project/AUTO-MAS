import type { DayIndex, Minute } from './types'

export const DAY = 1440

export const mod = (value: number, size: number): number => ((value % size) + size) % size

export const dayOf = (minute: Minute): DayIndex => Math.floor(minute / DAY)

/** 写用了多久：最少 1 分，块上和右上才对得上。 */
export const wholeMinutes = (minutes: number): number => Math.max(1, Math.round(minutes))

export const minuteOfDay = (minute: Minute): number => mod(minute, DAY)

/**
 * 本地墙钟和「基准日起的分钟数」互换。
 *
 * 一天固定按 24 小时画：夏令时切换那天墙钟会跳，时间轴上的格子不跟着变长变短。
 */
export interface Clock {
  /** 基准日的本地零点 */
  readonly base: Date
  toMinute(date: Date): Minute
  toDate(minute: Minute): Date
  /** 0 = 周一 */
  weekdayOf(day: DayIndex): number
}

export function createClock(today: Date): Clock {
  const base = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  // 用 UTC 日期数天数，不受夏令时少一小时、多一小时的影响
  const dayNumber = (date: Date) =>
    Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86_400_000)
  const day0 = dayNumber(base)
  return {
    base,
    toMinute: date =>
      (dayNumber(date) - day0) * DAY +
      date.getHours() * 60 +
      date.getMinutes() +
      date.getSeconds() / 60 +
      date.getMilliseconds() / 60_000,
    toDate: minute => {
      const inDay = minuteOfDay(minute)
      const whole = Math.floor(inDay)
      return new Date(
        base.getFullYear(),
        base.getMonth(),
        base.getDate() + dayOf(minute),
        0,
        whole,
        0,
        Math.round((inDay - whole) * 60_000)
      )
    },
    weekdayOf: day => mod(base.getDay() + 6 + day, 7),
  }
}
