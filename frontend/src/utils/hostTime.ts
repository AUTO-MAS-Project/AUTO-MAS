import dayjs, { type Dayjs } from 'dayjs'
import utc from 'dayjs/plugin/utc'

dayjs.extend(utc)

// 定时与历史以主机时钟为准。桌面端与主机同机，沿用浏览器时区；远程网页可能在
// 另一个时区打开，启动时由网关告知主机的 UTC 偏移。
let hostOffsetMinutes: number | null = null

export const setHostUtcOffset = (minutes: number | null): void => {
  hostOffsetMinutes = minutes
}

export const usesHostZone = (): boolean => hostOffsetMinutes !== null

export const displayUtcOffset = (): number => hostOffsetMinutes ?? dayjs().utcOffset()

export const hostNow = (): Dayjs => dayjs().utcOffset(displayUtcOffset())

export const hostZoneLabel = (): string => {
  const offset = displayUtcOffset()
  const hours = Math.floor(Math.abs(offset) / 60)
  const minutes = Math.abs(offset) % 60
  return `UTC${offset < 0 ? '-' : '+'}${hours}${minutes ? `:${String(minutes).padStart(2, '0')}` : ''}`
}
