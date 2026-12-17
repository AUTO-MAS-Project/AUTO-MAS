import dayjs, { type Dayjs } from 'dayjs'
import utc from 'dayjs/plugin/utc'
import { ref } from 'vue'
import { isRemoteWeb } from './environment'

dayjs.extend(utc)

// 定时与历史以主机时钟为准。桌面端与主机同机，沿用浏览器时区；远程网页可能在
// 另一个时区打开，由网关告知主机的 UTC 偏移。用 ref 保存，重连后偏移变化时界面跟着更新。
const hostOffsetMinutes = ref<number | null>(null)
// 后端是否由 AUTO-MAS 运行时托管；没有托管时“重启软件”只会让后端退出。
// 远程网页在 ws_meta 确认托管之前按未托管处理，首屏超时期间不提供该选项。
const hostSupervised = ref(!isRemoteWeb)

export const setHostUtcOffset = (minutes: number | null): void => {
  hostOffsetMinutes.value = minutes
}

export const setHostSupervised = (supervised: boolean): void => {
  hostSupervised.value = supervised
}

export const isHostSupervised = (): boolean => hostSupervised.value

/** 远程网页且后端未被托管时，“重启软件”会让网页从此连不上，不提供该选项。 */
export const restartSelfUnavailable = (): boolean => isRemoteWeb && !hostSupervised.value

/** 应用网关 ws_meta 中的主机信息；字段缺失时保持原值。 */
export const applyHostMeta = (meta: {
  hostUtcOffsetMinutes?: unknown
  supervised?: unknown
}): void => {
  if (Number.isInteger(meta.hostUtcOffsetMinutes)) {
    setHostUtcOffset(meta.hostUtcOffsetMinutes as number)
  }
  if (typeof meta.supervised === 'boolean') setHostSupervised(meta.supervised)
}

export const usesHostZone = (): boolean => hostOffsetMinutes.value !== null

export const displayUtcOffset = (): number => hostOffsetMinutes.value ?? dayjs().utcOffset()

export const hostNow = (): Dayjs => dayjs().utcOffset(displayUtcOffset())

export const hostZoneLabel = (): string => {
  const offset = displayUtcOffset()
  const hours = Math.floor(Math.abs(offset) / 60)
  const minutes = Math.abs(offset) % 60
  return `UTC${offset < 0 ? '-' : '+'}${hours}${minutes ? `:${String(minutes).padStart(2, '0')}` : ''}`
}
