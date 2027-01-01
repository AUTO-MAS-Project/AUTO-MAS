import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { parseConfigTime, serializeConfigTime } from './configDateTime'
import {
  formatBackendDateTime,
  formatDataCenterTime,
  formatHistoryDateTime,
} from '../i18n/dateDisplay'
import { hostZoneLabel, setHostUtcOffset } from './hostTime'

vi.mock('@/core/i18n', () => ({
  translate: (_key: string, p: Record<string, string>) => `${p.y}-${p.mo}-${p.d} ${p.h}:${p.mi}`,
}))

const BEIJING = 8 * 60

describe('远程网页按主机时区显示时间', () => {
  afterEach(() => setHostUtcOffset(null))

  it('定时以 UTC 存储，按主机钟点显示与写回，与浏览器所在时区无关', () => {
    setHostUtcOffset(BEIJING)
    // 主机北京时间 04:00 的定时
    const stored = '1999-12-31T20:00:00Z'
    expect(parseConfigTime(stored)?.format('HH:mm')).toBe('04:00')
    expect(serializeConfigTime('05:30', stored)).toBe('2000-01-01T05:30:00+08:00')
    expect(hostZoneLabel()).toBe('UTC+8')
  })

  it('历史接口返回的数字偏移时刻按主机日期与钟点显示', () => {
    setHostUtcOffset(BEIJING)
    // 主机 UTC+8 凌晨 02:00，在其他时区的浏览器里也不能显示成前一天
    expect(formatHistoryDateTime('2026-12-04T02:00:00+08:00')).toBe('2026-12-04 02:00:00')
    expect(formatHistoryDateTime('2026-12-04T02:00:00.123456+0800')).toBe('2026-12-04 02:00:00')
    expect(formatBackendDateTime('2026-12-04T02:00:00+08:00')).toBe('2026-12-04 02:00')
    expect(formatHistoryDateTime('2026-12-03T18:00:00Z')).toBe('2026-12-04 02:00:00')
  })

  it('数据中心无偏移时间按 UTC 解释，带偏移的值只转换一次', () => {
    setHostUtcOffset(BEIJING)
    for (const value of [
      '2026-12-03T18:00:00.123456',
      '2026-12-03T18:00:00Z',
      '2026-12-04T02:00:00+08:00',
      '2026-12-03T13:00:00-05:00',
    ]) {
      expect(formatDataCenterTime(value)).toBe('2026-12-04 02:00')
    }
    setHostUtcOffset(-210)
    expect(formatDataCenterTime('2026-12-03 18:00:00')).toBe('2026-12-03 14:30')
    expect(formatDataCenterTime('')).toBe('')
  })

  it('无偏移的本地钟点按字面显示，落在浏览器夏令时跳过的钟点也不推后', () => {
    // 北美 2026-03-08 02:00 拨快到 03:00，02:30 在多伦多浏览器里并不存在
    expect(formatHistoryDateTime('2026-03-08 02:30:00')).toBe('2026-03-08 02:30:00')
    expect(formatBackendDateTime('2026-03-08T02:30:00')).toBe('2026-03-08 02:30')
    expect(formatHistoryDateTime('2026年3月8日 02:30')).toBe('2026-03-08 02:30:00')
    setHostUtcOffset(BEIJING)
    expect(formatHistoryDateTime('2026-03-08 02:30:00')).toBe('2026-03-08 02:30:00')
  })

  it('浏览器夏令时切换前后，主机钟点保持不变', () => {
    setHostUtcOffset(BEIJING)
    // 多伦多 2026-11-01 02:00 结束夏令时；主机没有夏令时，钟点不能随之偏一小时
    for (const value of [
      '2026-11-01T12:00:00+08:00',
      '2026-11-02T12:00:00+08:00',
      '2026-03-08T23:30:00+08:00',
      '2026-03-09T12:00:00+08:00',
    ]) {
      expect(formatHistoryDateTime(value)).toBe(value.slice(0, 19).replace('T', ' '))
      expect(formatBackendDateTime(value)).toBe(value.slice(0, 16).replace('T', ' '))
    }
  })
})
