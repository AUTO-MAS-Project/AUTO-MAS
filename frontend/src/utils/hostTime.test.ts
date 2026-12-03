import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { parseConfigTime, serializeConfigTime } from './configDateTime'
import { formatBackendDateTime } from './dateDisplay'
import { displayUtcOffset, hostZoneLabel, setHostUtcOffset } from './hostTime'

vi.mock('@/i18n', () => ({
  translate: (_key: string, p: Record<string, string>) => `${p.y}-${p.mo}-${p.d} ${p.h}:${p.mi}`,
}))

const BEIJING = 8 * 60

describe('远程网页按主机时区显示时间', () => {
  afterEach(() => setHostUtcOffset(null))

  it('未设置主机时区时沿用浏览器时区', () => {
    expect(displayUtcOffset()).toBe(-new Date().getTimezoneOffset())
  })

  it('定时以 UTC 存储，按主机钟点显示与写回，与浏览器所在时区无关', () => {
    setHostUtcOffset(BEIJING)
    // 主机北京时间 04:00 的定时
    const stored = '1999-12-31T20:00:00Z'
    expect(parseConfigTime(stored)?.format('HH:mm')).toBe('04:00')
    expect(serializeConfigTime('05:30', stored)).toBe('2000-01-01T05:30:00+08:00')
    expect(hostZoneLabel()).toBe('UTC+8')
  })

  it('带时区的执行时刻按主机钟点显示，本地钟点文本原样显示', () => {
    setHostUtcOffset(BEIJING)
    expect(formatBackendDateTime('2026-12-03T18:43:59Z')).toBe('2026-12-04 02:43')
    expect(formatBackendDateTime('2026-12-04 02:43:59')).toBe('2026-12-04 02:43')
  })
})
