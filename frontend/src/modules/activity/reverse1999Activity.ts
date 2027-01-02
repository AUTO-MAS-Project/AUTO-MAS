/**
 * 重返未来：1999 活动数据合成。
 *
 * 上游 MAA1999/M9A 自 2026-12 起把活动数据拆为两层：档期层 `servers/cn.json`
 * 给出各版本的板块时间窗（可选 `content` 指向变体内容键），内容层 `versions.json`
 * 给出活动名称与类型。这里把两层合成首页既有的 `RawVersion` 形状，概览与快照
 * 逻辑保持不变。
 */

/** 活动表由上游 M9A 项目维护（原 api.1999.fan 已失效） */
export const REVERSE1999_SCHEDULE_URL =
  'https://raw.githubusercontent.com/MAA1999/M9A/refs/heads/main/data/activity/servers/cn.json'
export const REVERSE1999_CONTENT_URL =
  'https://raw.githubusercontent.com/MAA1999/M9A/refs/heads/main/data/activity/versions.json'

const SCHEDULE_META_FIELDS = new Set(['version_name', 'start_time', 'end_time'])

const ACTIVITY_KEY_FALLBACK: Record<string, string> = {
  combat: '版本活动',
  're-release': '复刻活动',
  anecdote: '轶事活动',
}

const EVENT_TYPE_NAME: Record<string, string> = {
  MainStory: '主线活动',
  SideStory: '限时活动',
}

/** 活动类型对应的展示名；未知类型返回空串，由调用方决定是否回退。 */
export const reverse1999EventTypeName = (eventType: string | undefined): string =>
  (eventType && EVENT_TYPE_NAME[eventType]) || ''

export interface RawActivity {
  event_type?: string
  name?: string
  start_time?: number
  end_time?: number
}

export interface RawVersion {
  version_name?: string
  start_time?: number
  end_time?: number
  activity?: Record<string, RawActivity>
}

interface RawScheduleSection {
  start_time?: number
  end_time?: number
  content?: string
}

interface RawScheduleVersion {
  version_name?: string
  start_time?: number
  end_time?: number
  [section: string]: unknown
}

interface RawContentBlock {
  name?: string | string[]
  event_type?: string
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

const isNumber = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value)

const isScheduleSection = (value: unknown): value is RawScheduleSection =>
  isObject(value) && isNumber(value.start_time) && isNumber(value.end_time)

const activityName = (block: RawContentBlock | undefined, section: string): string => {
  const name = block?.name
  if (typeof name === 'string' && name.trim()) return name.trim()
  if (Array.isArray(name)) {
    const first = name.find(item => typeof item === 'string' && item.trim())
    if (typeof first === 'string') return first.trim()
  }
  const eventType = block?.event_type
  if (eventType && EVENT_TYPE_NAME[eventType]) return EVENT_TYPE_NAME[eventType]
  return ACTIVITY_KEY_FALLBACK[section] ?? section
}

/** 档期层 + 内容层 → 旧扁平结构（版本 → activity → 板块），供概览与快照复用。 */
export const mergeReverse1999Data = (
  schedule: unknown,
  content: unknown
): Record<string, RawVersion> => {
  if (!isObject(schedule) || !isObject(content)) {
    throw new Error('1999 活动数据格式无效')
  }
  const merged: Record<string, RawVersion> = {}
  for (const [versionKey, rawVersion] of Object.entries(schedule)) {
    if (!isObject(rawVersion)) continue
    const version = rawVersion as RawScheduleVersion
    const activities: Record<string, RawActivity> = {}
    for (const [section, entry] of Object.entries(version)) {
      if (SCHEDULE_META_FIELDS.has(section) || !isScheduleSection(entry)) continue
      const ref =
        typeof entry.content === 'string' && entry.content.trim()
          ? entry.content.trim()
          : versionKey
      const versionInfo = content[ref]
      const contentActivity =
        isObject(versionInfo) && isObject(versionInfo.activity) ? versionInfo.activity : undefined
      const rawBlock = contentActivity?.[section]
      const block = isObject(rawBlock) ? (rawBlock as RawContentBlock) : undefined
      activities[section] = {
        event_type: block?.event_type,
        name: activityName(block, section),
        start_time: entry.start_time,
        end_time: entry.end_time,
      }
    }
    merged[versionKey] = {
      version_name: typeof version.version_name === 'string' ? version.version_name : undefined,
      start_time: isNumber(version.start_time) ? version.start_time : undefined,
      end_time: isNumber(version.end_time) ? version.end_time : undefined,
      activity: activities,
    }
  }
  return merged
}
