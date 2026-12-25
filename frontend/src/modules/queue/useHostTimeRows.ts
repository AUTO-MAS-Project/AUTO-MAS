import { computed, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Dayjs } from 'dayjs'
import { isRemoteWeb } from '@/platform/runtime/environment'
import { displayUtcOffset, hostZoneLabel } from '@/platform/runtime/hostTime'
import { parseConfigTime, serializeConfigTime } from '@/platform/runtime/configDateTime'

/** 定时行的显示状态：timeOffset 记下 timeValue 按哪个主机 UTC 偏移换算。 */
export type HostTimeRow = { time: string; timeValue?: Dayjs; timeOffset?: number }

/**
 * 定时项按主机时钟显示与保存。
 *
 * 选择器里的钟点只在换算它的偏移下有意义，所以每行记下自己的 timeOffset；主机偏移
 * 晚到（首屏超时后由 WebSocket 补上）或重连后变化时，按新偏移重算各行。保存时用
 * 用户改动那一刻看到的偏移，避免偏移中途变化把钟点存错。
 */
export function useHostTimeRows(rows: Ref<HostTimeRow[]>, paused: () => boolean) {
  const { t } = useI18n()

  const zoneNote = computed(() =>
    isRemoteWeb ? ` (${t('bootstrap.comp.remoteHostTime', { zone: hostZoneLabel() })})` : ''
  )

  // 每次调用时读取主机偏移，切换语言或重连后偏移变化都会更新
  const parseTime = (value: string, offset = displayUtcOffset()) => parseConfigTime(value, offset)
  const formatTime = (value: Dayjs | string, original: string, offset: number) =>
    serializeConfigTime(value, original, offset)

  const withHostTime = <T extends { time: string }>(item: T, offset = displayUtcOffset()) => ({
    ...item,
    timeValue: parseTime(item.time, offset),
    timeOffset: offset,
  })

  const renderTime = (row: HostTimeRow) => {
    const offset = displayUtcOffset()
    row.timeValue = parseTime(row.time, offset)
    row.timeOffset = offset
  }

  watch(displayUtcOffset, offset => {
    if (paused()) return
    for (const row of rows.value) if (row.timeOffset !== offset) renderTime(row)
  })

  return { zoneNote, parseTime, formatTime, withHostTime, renderTime }
}
