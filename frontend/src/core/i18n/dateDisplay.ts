import { translate as t } from '@/core/i18n'
import { displayUtcOffset, usesHostZone } from '../runtime/hostTime'

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const ISO_MONTH_RE = /^\d{4}-\d{2}$/
const ISO_WEEK_RE = /^(\d{4})-W(\d{2})$/
const ISO_OFFSET_RE = /(?:Z|[+-]\d{2}:?\d{2})$/
const ISO_DATETIME_RE =
  /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?(?:Z|[+-]\d{2}:?\d{2})?$/
const CN_DATETIME_RE = /^(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2}):(\d{2})(?::(\d{2}))?$/

const pad2 = (value: number) => String(value).padStart(2, '0')

const toLocalDate = (
  year: number,
  month: number,
  day: number,
  hour = 0,
  minute = 0,
  second = 0,
  millisecond = 0
) => new Date(year, month - 1, day, hour, minute, second, millisecond)

const parseBackendDateTime = (value: string): Date | null => {
  if (!value) return null

  // 优先解析旧中文格式，避免依赖浏览器对本地化日期字符串的支持。
  const cnMatch = value.trim().match(CN_DATETIME_RE)
  if (cnMatch) {
    const [, y, mo, d, h, mi, s = '0'] = cnMatch
    return toLocalDate(Number(y), Number(mo), Number(d), Number(h), Number(mi), Number(s))
  }

  const normalized = value.includes(' ') ? value.replace(' ', 'T') : value
  const parsed = new Date(normalized)
  if (!Number.isNaN(parsed.getTime())) return parsed

  const isoMatch = value.trim().match(ISO_DATETIME_RE)
  if (isoMatch) {
    const [, y, mo, d, h, mi, s = '0', ms = '0'] = isoMatch
    return toLocalDate(
      Number(y),
      Number(mo),
      Number(d),
      Number(h),
      Number(mi),
      Number(s),
      Number(ms.slice(0, 3).padEnd(3, '0'))
    )
  }

  return null
}

interface WallClock {
  y: number
  mo: number
  d: number
  h: number
  mi: number
  s: number
}

// 远程网页可能不在主机时区：带时区的时刻按主机偏移平移后读 UTC 字段，不受浏览器
// 夏令时切换影响；本地钟点文本按字面显示，不经浏览器时区换算（否则落在浏览器
// 夏令时跳过的那一小时里会被推后一小时）
const toHostWallClock = (date: Date, value: string): WallClock => {
  const text = value.trim()
  const hasOffset = ISO_OFFSET_RE.test(text)
  if (!hasOffset) {
    const match = text.match(ISO_DATETIME_RE) ?? text.match(CN_DATETIME_RE)
    if (match) {
      const [, y, mo, d, h, mi, s = '0'] = match
      return {
        y: Number(y),
        mo: Number(mo),
        d: Number(d),
        h: Number(h),
        mi: Number(mi),
        s: Number(s),
      }
    }
  }
  if (usesHostZone() && hasOffset) {
    const host = new Date(date.getTime() + displayUtcOffset() * 60_000)
    return {
      y: host.getUTCFullYear(),
      mo: host.getUTCMonth() + 1,
      d: host.getUTCDate(),
      h: host.getUTCHours(),
      mi: host.getUTCMinutes(),
      s: host.getUTCSeconds(),
    }
  }
  return {
    y: date.getFullYear(),
    mo: date.getMonth() + 1,
    d: date.getDate(),
    h: date.getHours(),
    mi: date.getMinutes(),
    s: date.getSeconds(),
  }
}

export const formatBackendDateTime = (value: string): string => {
  const parsed = parseBackendDateTime(value)
  if (!parsed) return value
  const c = toHostWallClock(parsed, value)

  return t('core.misc.dateTime', {
    y: c.y,
    mo: pad2(c.mo),
    d: pad2(c.d),
    h: pad2(c.h),
    mi: pad2(c.mi),
    s: pad2(c.s),
  })
}

/** 数据中心存储 UTC。SQLite 返回的时间可能不带偏移，不能按本地钟点解析。 */
export const formatDataCenterTime = (value: string): string => {
  const text = value.trim()
  const missingZone = ISO_DATETIME_RE.test(text) && !ISO_OFFSET_RE.test(text)
  return formatBackendDateTime(missingZone ? text + 'Z' : text)
}

export const formatHistoryGroupLabel = (value: string): string => {
  if (!value) return value

  if (ISO_DATE_RE.test(value)) {
    const [year, month, day] = value.split('-')
    return t('core.misc.dateGroup', { y: year, mo: month, d: day })
  }

  if (ISO_MONTH_RE.test(value)) {
    const [year, month] = value.split('-')
    return t('core.misc.monthGroup', { y: year, mo: month })
  }

  const weekMatch = value.match(ISO_WEEK_RE)
  if (weekMatch) {
    const [, year, week] = weekMatch
    return t('core.misc.weekGroup', { y: year, w: week })
  }

  return value
}

/** 历史记录按主机钟点显示；游戏日分组仍沿用后端保存的日期。 */
export const formatHistoryDateTime = (value: string): string => {
  const parsed = parseBackendDateTime(value)
  if (!parsed) return value
  const c = toHostWallClock(parsed, value)

  const day = `${c.y}-${pad2(c.mo)}-${pad2(c.d)}`
  const time = `${pad2(c.h)}:${pad2(c.mi)}:${pad2(c.s)}`
  return `${day} ${time}`
}
