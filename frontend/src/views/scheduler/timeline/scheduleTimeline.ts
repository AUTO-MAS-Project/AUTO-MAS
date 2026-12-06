import type { QueueTimelineOut, QueueTimelineQueue, QueueTimelineRun } from '@/api'

/** 今天 / 未来 7 天 / 过去 7 天。 */
export type TimelineMode = 'today' | 'next7' | 'past7'

const MINUTE = 60_000
export const DAY = 24 * 60 * MINUTE
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
/** 晚于计划这么多分钟才开始，算作「晚开始」。 */
export const LATE_MINUTES = 2
/** 「需要留意」里只列晚开始超过这么多分钟的。 */
export const ATTENTION_LATE_MINUTES = 5
/** 计划时刻过去这么多分钟仍没有对应运行，才判定为没运行（留出排队与补跑窗口）。 */
export const MISS_AFTER_MINUTES = 15
/** 实际运行块的最小宽度（百分比），太短的运行也看得见。 */
const MIN_BLOCK = 0.35
/** 时间轴一格的小时数，与刻度线一致。 */
export const CELL_HOURS = 2

/** 队列在时间轴上的区分色，按队列顺序循环取用。 */
export const QUEUE_COLORS = [
  '#1677ff',
  '#13a8a8',
  '#d48806',
  '#722ed1',
  '#c41d7f',
  '#389e0d',
  '#08979c',
  '#d4380d',
]

/**
 * 计划了但没跑的缘由：前三种由定时器记下，offline 来自在线时段的空档，
 * unknown 是在线却没有记录，beforeRecording 是开始记录之前、没有实际数据。
 */
export type MissCause = 'late' | 'blocked' | 'error' | 'offline' | 'unknown' | 'beforeRecording'

export type RunStatus =
  | 'success'
  | 'partial'
  | 'failed'
  | 'running'
  | 'cancelled'
  | 'interrupted'
  | 'other'

/** 主机墙钟的年月日时分；用 UTC 取值器读取已加上主机偏移的时间戳。 */
export interface HostWall {
  year: number
  month: number
  day: number
  hour: number
  minute: number
  weekday: string
  /** 主机当天 00:00 距 1970-01-01 的天数，用来比较日期先后。 */
  dayIndex: number
  /** 当天已过去的分钟数（含秒的小数部分）。 */
  minuteOfDay: number
}

export function hostWall(ms: number, offsetMinutes: number): HostWall {
  const shiftedMs = ms + offsetMinutes * MINUTE
  const shifted = new Date(shiftedMs)
  const hour = shifted.getUTCHours()
  const minute = shifted.getUTCMinutes()
  return {
    year: shifted.getUTCFullYear(),
    month: shifted.getUTCMonth() + 1,
    day: shifted.getUTCDate(),
    hour,
    minute,
    weekday: WEEKDAYS[shifted.getUTCDay()],
    dayIndex: Math.floor(shiftedMs / DAY),
    minuteOfDay: hour * 60 + minute + shifted.getUTCSeconds() / 60,
  }
}

const pad = (n: number) => String(n).padStart(2, '0')

export function formatOffset(offsetMinutes: number): string {
  const sign = offsetMinutes < 0 ? '-' : '+'
  const abs = Math.abs(offsetMinutes)
  return `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`
}

/** 时区标签，如 UTC+8、UTC-4:30。 */
export function offsetLabel(offsetMinutes: number): string {
  const sign = offsetMinutes < 0 ? '-' : '+'
  const abs = Math.abs(offsetMinutes)
  return `UTC${sign}${Math.floor(abs / 60)}${abs % 60 ? `:${pad(abs % 60)}` : ''}`
}

export const hhmm = (wall: HostWall) => `${pad(wall.hour)}:${pad(wall.minute)}`
export const hhmmss = (ms: number, offset: number) => {
  const wall = hostWall(ms, offset)
  return `${hhmm(wall)}:${pad(new Date(ms + offset * MINUTE).getUTCSeconds())}`
}
export const mmdd = (wall: HostWall) => `${pad(wall.month)}-${pad(wall.day)}`
/** 主机日期序号当天 00:00 的墙钟（用 0 偏移读取）。 */
export const dayWall = (dayIndex: number) => hostWall(dayIndex * DAY, 0)

/**
 * 查询区间：今天 1 天；未来 7 天从今天起；过去 7 天到今天为止。
 * ``shiftDays`` 按视图跨度翻页。用主机偏移拼出 ISO 时刻，后端按同一偏移展开计划。
 */
export function queryRange(
  mode: TimelineMode,
  shiftDays: number,
  nowMs: number,
  offsetMinutes: number
): { start: string; end: string; firstDayIndex: number; days: number } {
  const days = mode === 'today' ? 1 : 7
  const today = hostWall(nowMs, offsetMinutes).dayIndex
  const firstDayIndex = (mode === 'past7' ? today - 6 : today) + shiftDays
  const iso = (dayIndex: number, endOfDay = false) => {
    const date = new Date(dayIndex * DAY)
    return (
      `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}` +
      `T${endOfDay ? '23:59:59' : '00:00:00'}${formatOffset(offsetMinutes)}`
    )
  }
  return {
    start: iso(firstDayIndex),
    end: iso(firstDayIndex + days - 1, true),
    firstDayIndex,
    days,
  }
}

export interface TimelineBlock {
  key: string
  kind: 'plan' | 'run'
  queueId: string | null
  queueName: string
  color: string
  dayIndex: number
  /** 在所在行的横向位置与宽度，0–100。 */
  left: number
  width: number
  startMs: number
  endMs: number | null
  /** 计划块：计划时刻；运行块：对应的计划时刻（有的话）。 */
  plannedMs: number | null
  past: boolean
  /** 计划块：循环第二次起按间隔外推。 */
  estimated: boolean
  /** 计划块：按估计耗时画出宽度。 */
  estimatedSeconds: number | null
  /** 无估计耗时的计划块铺满所在格；tickLeft 是计划时刻在块内的位置（0–100）。 */
  cell: boolean
  tickLeft: number | null
  /** 已过去、没对上实际运行的计划块：没跑的缘由。 */
  miss: MissCause | null
  /** 起止跨过每日刷新时刻时，刷新时刻在块内的位置（0–100）。 */
  resetTickLeft: number | null
  reason: string
  status: RunStatus | null
  lateMinutes: number | null
  runNames: string[]
  skippedNames: string[]
  run: QueueTimelineRun | null
}

export interface TimelineBand {
  key: string
  left: number
  width: number
}

export interface TimelineRow {
  key: string
  title: string
  subtitle: string
  avatar: string
  color?: string
  timeSetCount: number
  isToday: boolean
  blocks: TimelineBlock[]
  /** 排程冲突的重叠区间。 */
  bands: TimelineBand[]
}

export interface TimelineConflict {
  first: TimelineBlock
  second: TimelineBlock
  overlapMinutes: number
}

/** 按队列汇总区间内的计划与实际，周视图下方的统计表用。 */
export interface QueueStat {
  queueId: string
  name: string
  color: string
  planned: number
  runs: number
  success: number
  failed: number
  missed: number
  medianMs: number | null
  longestMs: number | null
  /** 有计划时刻的运行平均晚开始分钟数。 */
  avgLateMinutes: number | null
}

export interface TimelineView {
  rows: TimelineRow[]
  /** 现在所在的横向位置；不在当前区间时为 null。 */
  nowLeft: number | null
  nowRowKey: string | null
  plannedCount: number
  plannedQueues: number
  done: { success: number; failed: number; running: number }
  upcoming: TimelineBlock | null
  upcomingMs: number | null
  hiddenQueues: number
  startupQueues: QueueTimelineQueue[]
  /** 有启用的定时、但队列关了定时启动。 */
  timedOff: QueueTimelineQueue[]
  conflicts: TimelineConflict[]
  failedRuns: TimelineBlock[]
  lateRuns: TimelineBlock[]
  /** 没跑的计划（不含开始记录之前的）。 */
  missedPlans: TimelineBlock[]
  /** 实际或预计跨过每日刷新时刻的块。 */
  crossReset: TimelineBlock[]
  stats: QueueStat[]
  recordingSince: number | null
}

const KNOWN_STATUS: RunStatus[] = [
  'success',
  'partial',
  'failed',
  'running',
  'cancelled',
  'interrupted',
]
const asStatus = (value: string): RunStatus =>
  (KNOWN_STATUS as string[]).includes(value) ? (value as RunStatus) : 'other'

function itemNames(queue: QueueTimelineQueue | undefined, skipped: Set<string>) {
  const named = (queue?.items ?? []).filter(item => item.name)
  return {
    runNames: named.filter(item => !skipped.has(item.queueItemId)).map(item => item.name),
    skippedNames: named.filter(item => skipped.has(item.queueItemId)).map(item => item.name),
  }
}

function place(startMs: number, endMs: number | null, offset: number) {
  const wall = hostWall(startMs, offset)
  const left = (wall.minuteOfDay / 1440) * 100
  const span = endMs === null ? 0 : ((endMs - startMs) / MINUTE / 1440) * 100
  // 跨过午夜的部分截在当天末尾。
  return { wall, left, width: Math.min(Math.max(span, MIN_BLOCK), 100 - left) }
}

/** 把接口结果排成时间轴：今天每个队列一行，7 天视图每天一行。 */
export function buildTimeline(
  data: QueueTimelineOut,
  mode: TimelineMode,
  firstDayIndex: number,
  days: number,
  weekdayLabel: (weekday: string) => string,
  resetMinutes: number | null = null
): TimelineView {
  const offset = data.hostUtcOffsetMinutes
  const nowMs = Date.parse(data.now)
  const now = hostWall(nowMs, offset)
  const queues = new Map(data.queues.map((queue, index) => [queue.queueId, { queue, index }]))
  const colorOf = (queueId: string | null) =>
    queueId && queues.has(queueId)
      ? QUEUE_COLORS[queues.get(queueId)!.index % QUEUE_COLORS.length]
      : '#8c8c8c'
  const inRange = (dayIndex: number) => dayIndex >= firstDayIndex && dayIndex < firstDayIndex + days

  const runBlocks: TimelineBlock[] = (data.runs ?? []).map(run => {
    const startMs = Date.parse(run.startedAt)
    const status = asStatus(run.status)
    const endMs = run.endedAt ? Date.parse(run.endedAt) : status === 'running' ? nowMs : null
    const plannedMs = run.plannedAt ? Date.parse(run.plannedAt) : null
    const late = plannedMs === null ? null : Math.round((startMs - plannedMs) / MINUTE)
    const { wall, left, width } = place(startMs, endMs, offset)
    const entry = run.queueId ? queues.get(run.queueId) : undefined
    return {
      key: `run-${run.taskId}`,
      kind: 'run',
      queueId: entry ? run.queueId! : null,
      queueName: entry?.queue.name ?? run.scripts.map(script => script.name).join('、'),
      color: colorOf(run.queueId ?? null),
      dayIndex: wall.dayIndex,
      left,
      width,
      startMs,
      endMs,
      plannedMs,
      past: true,
      estimated: false,
      estimatedSeconds: null,
      cell: false,
      tickLeft: null,
      miss: null,
      resetTickLeft: null,
      reason: run.trigger,
      status,
      lateMinutes: late !== null && late >= LATE_MINUTES ? late : null,
      runNames: run.scripts.map(script => script.name).filter(Boolean),
      skippedNames: [],
      run,
    }
  })

  // 已有实际运行对应的计划不再单独画：定时按计划时刻对上，循环按开始时刻 3 分钟内对上。
  const matched = (queueId: string, reason: string, ms: number) =>
    runBlocks.find(block => {
      if (block.queueId !== queueId || !block.run) return false
      if (reason === 'timed') return block.plannedMs === ms
      return block.reason === 'cycle' && Math.abs(block.startMs - ms) <= 3 * MINUTE
    })

  const recordingSince = data.recordingSince ? Date.parse(data.recordingSince) : null
  const uptime = (data.uptime ?? []).map(span => [Date.parse(span.start), Date.parse(span.end)])
  const missed = (data.missed ?? []).map(item => ({ ...item, ms: Date.parse(item.plannedAt) }))
  /** 已过去、没对上运行的计划为什么没跑；还在排队或补跑窗口内的不判定。 */
  const missCause = (queueId: string, reason: string, ms: number): MissCause | null => {
    if (nowMs - ms < MISS_AFTER_MINUTES * MINUTE) return null
    const logged = missed.find(
      item =>
        item.queueId === queueId &&
        item.reason === reason &&
        Math.abs(item.ms - ms) <= (reason === 'timed' ? MINUTE : 3 * MINUTE)
    )
    if (logged) return logged.cause as MissCause
    if (recordingSince === null || ms < recordingSince) return 'beforeRecording'
    // 心跳每分钟一次，末端放宽两分钟。
    const online = uptime.some(([start, end]) => ms >= start && ms <= end + 2 * MINUTE)
    return online ? 'unknown' : 'offline'
  }

  const matchedRuns = new Set<TimelineBlock>()
  const planBlocks: TimelineBlock[] = data.occurrences.flatMap(occurrence => {
    const entry = queues.get(occurrence.queueId)
    if (!entry) return []
    const ms = Date.parse(occurrence.plannedAt)
    const run = matched(occurrence.queueId, occurrence.reason, ms)
    const names = itemNames(entry.queue, new Set(occurrence.skippedQueueItemIds))
    if (run) {
      matchedRuns.add(run)
      run.plannedMs ??= ms
      run.skippedNames = names.skippedNames
      return []
    }
    const estimate = entry.queue.estimatedSeconds ?? null
    const { wall, left, width } = place(ms, estimate ? ms + estimate * 1000 : null, offset)
    const past = ms <= nowMs
    return [
      {
        key: `plan-${occurrence.queueId}-${occurrence.reason}-${occurrence.plannedAt}`,
        kind: 'plan',
        queueId: occurrence.queueId,
        queueName: entry.queue.name,
        color: colorOf(occurrence.queueId),
        dayIndex: wall.dayIndex,
        left,
        width,
        startMs: ms,
        endMs: estimate ? ms + estimate * 1000 : null,
        plannedMs: ms,
        past,
        estimated: occurrence.estimated,
        estimatedSeconds: estimate,
        cell: !estimate,
        tickLeft: null,
        miss: past ? missCause(occurrence.queueId, occurrence.reason, ms) : null,
        resetTickLeft: null,
        reason: occurrence.reason,
        status: null,
        lateMinutes: null,
        run: null,
        ...names,
      } satisfies TimelineBlock,
    ]
  })

  const blocks = [...planBlocks, ...runBlocks]
    .filter(block => inRange(block.dayIndex))
    .sort((a, b) => a.startMs - b.startMs)

  const shown = data.queues.filter(
    queue =>
      queue.timeEnabled || queue.cycleEnabled || blocks.some(b => b.queueId === queue.queueId)
  )
  let rows: TimelineRow[]
  if (mode === 'today') {
    rows = shown.map(queue => ({
      key: queue.queueId,
      title: queue.name,
      subtitle: queue.items
        .map(item => item.name)
        .filter(Boolean)
        .join(' · '),
      avatar: [...queue.name][0] ?? '?',
      color: colorOf(queue.queueId),
      timeSetCount: queue.timeSetCount ?? 0,
      isToday: false,
      blocks: blocks.filter(b => b.queueId === queue.queueId),
      bands: [],
    }))
    const others = blocks.filter(b => b.queueId === null)
    if (others.length) {
      rows.push({
        key: '__other',
        title: '',
        subtitle: '',
        avatar: '·',
        timeSetCount: 0,
        isToday: false,
        blocks: others,
        bands: [],
      })
    }
  } else {
    rows = Array.from({ length: days }, (_, i) => {
      const dayIndex = firstDayIndex + i
      const wall = dayWall(dayIndex)
      return {
        key: String(dayIndex),
        title: `${mmdd(wall)} ${weekdayLabel(wall.weekday)}`,
        subtitle: '',
        avatar: '',
        timeSetCount: 0,
        isToday: dayIndex === now.dayIndex,
        blocks: blocks.filter(b => b.dayIndex === dayIndex),
        bands: [],
      }
    })
  }

  for (const row of rows) layoutCells(row.blocks, offset)
  if (resetMinutes !== null) {
    for (const block of blocks) markReset(block, resetMinutes, offset)
  }

  const plans = blocks.filter(b => b.kind === 'plan')
  const upcoming = plans.find(b => !b.past) ?? null
  const runs = blocks.filter(b => b.kind === 'run')
  const conflicts: TimelineConflict[] = []
  const future = plans.filter(b => !b.past && b.endMs !== null)
  for (const first of future) {
    for (const second of plans) {
      if (second === first || second.queueId === first.queueId) continue
      if (second.startMs > first.startMs && second.startMs < first.endMs!) {
        conflicts.push({
          first,
          second,
          overlapMinutes: Math.round((first.endMs! - second.startMs) / MINUTE),
        })
      }
    }
  }
  // 冲突带：今天视图画在两个队列各自的行上，7 天视图画在当天那一行。
  for (const conflict of conflicts) {
    const { left, width } = place(conflict.second.startMs, conflict.first.endMs, offset)
    const band = { key: `${conflict.first.key}|${conflict.second.key}`, left, width }
    const keys =
      mode === 'today'
        ? [conflict.first.queueId, conflict.second.queueId]
        : [String(conflict.second.dayIndex)]
    for (const row of rows) if (keys.includes(row.key)) row.bands.push(band)
  }

  const missedPlans = plans.filter(b => b.miss && b.miss !== 'beforeRecording')
  const today = now.dayIndex >= firstDayIndex && now.dayIndex < firstDayIndex + days
  return {
    rows,
    nowLeft: today ? (now.minuteOfDay / 1440) * 100 : null,
    nowRowKey: today && mode !== 'today' ? String(now.dayIndex) : null,
    // 计划次数只数计划：未画出的计划块已换成对上的实际运行。
    plannedCount: plans.length + runs.filter(b => matchedRuns.has(b)).length,
    plannedQueues: new Set(
      [...plans, ...runs].map(b => b.queueId).filter((id): id is string => id !== null)
    ).size,
    done: {
      success: runs.filter(b => b.status === 'success' || b.status === 'partial').length,
      failed: runs.filter(b => b.status === 'failed').length,
      running: runs.filter(b => b.status === 'running').length,
    },
    upcoming,
    upcomingMs: upcoming ? upcoming.startMs - nowMs : null,
    hiddenQueues: data.queues.length - shown.length,
    startupQueues: data.queues.filter(queue => queue.startupWillRun),
    timedOff: data.queues.filter(queue => !queue.timeEnabled && (queue.timeSetCount ?? 0) > 0),
    conflicts,
    failedRuns: runs.filter(b => b.status === 'failed'),
    lateRuns: runs.filter(b => (b.lateMinutes ?? 0) >= ATTENTION_LATE_MINUTES),
    missedPlans,
    crossReset: blocks.filter(
      b => b.resetTickLeft !== null && (b.kind === 'run' || (!b.past && b.estimatedSeconds))
    ),
    stats: queueStats(shown, plans, runs, matchedRuns, colorOf),
    recordingSince,
  }
}

const median = (values: number[]) => {
  const sorted = [...values].sort((a, b) => a - b)
  const mid = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
}

function queueStats(
  shown: QueueTimelineQueue[],
  plans: TimelineBlock[],
  runs: TimelineBlock[],
  matched: Set<TimelineBlock>,
  colorOf: (queueId: string | null) => string
): QueueStat[] {
  return shown.map(queue => {
    const own = runs.filter(b => b.queueId === queue.queueId)
    const finished = own.filter(
      b => b.status === 'success' || b.status === 'failed' || b.status === 'partial'
    )
    const durations = finished.filter(b => b.endMs !== null).map(b => b.endMs! - b.startMs)
    const lates = own
      .filter(b => b.plannedMs !== null)
      .map(b => Math.max(0, (b.startMs - b.plannedMs!) / MINUTE))
    return {
      queueId: queue.queueId,
      name: queue.name,
      color: colorOf(queue.queueId),
      planned:
        plans.filter(b => b.queueId === queue.queueId).length +
        own.filter(b => matched.has(b)).length,
      runs: own.length,
      success: own.filter(b => b.status === 'success' || b.status === 'partial').length,
      failed: own.filter(b => b.status === 'failed').length,
      missed: plans.filter(
        b => b.queueId === queue.queueId && b.miss && b.miss !== 'beforeRecording'
      ).length,
      medianMs: durations.length ? median(durations) : null,
      longestMs: durations.length ? Math.max(...durations) : null,
      avgLateMinutes: lates.length
        ? Math.round(lates.reduce((sum, value) => sum + value, 0) / lates.length)
        : null,
    }
  })
}

/** 块的起止跨过每日刷新时刻时，记下刷新时刻在块内的位置。 */
function markReset(block: TimelineBlock, resetMinutes: number, offset: number) {
  if (block.endMs === null || block.cell) return
  const startDay = hostWall(block.startMs, offset).dayIndex
  for (const dayIndex of [startDay, startDay + 1]) {
    const resetMs = dayIndex * DAY + (resetMinutes - offset) * MINUTE
    if (resetMs > block.startMs && resetMs < block.endMs) {
      block.resetTickLeft = ((resetMs - block.startMs) / (block.endMs - block.startMs)) * 100
      return
    }
  }
}

/**
 * 无估计耗时的计划块铺满所在的格（两小时一格），同一行同一格有几个就平分；
 * tickLeft 记下计划时刻在块内的位置，块内画一条竖线标出准确时刻。
 */
function layoutCells(blocks: TimelineBlock[], offset: number) {
  const cellWidth = (CELL_HOURS / 24) * 100
  const groups = new Map<number, TimelineBlock[]>()
  for (const block of blocks) {
    if (!block.cell) continue
    const cell = Math.floor(hostWall(block.startMs, offset).minuteOfDay / (CELL_HOURS * 60))
    groups.set(cell, [...(groups.get(cell) ?? []), block])
  }
  for (const [cell, group] of groups) {
    const width = cellWidth / group.length
    group.forEach((block, i) => {
      const exact = block.left
      block.left = cell * cellWidth + i * width
      block.width = width
      // 竖线离开边框一点，正好在格起点时也看得见。
      block.tickLeft = Math.min(Math.max(((exact - block.left) / width) * 100, 4), 96)
    })
  }
}

/** 倒计时、耗时文案用的时、分。 */
export function splitDuration(ms: number): { hours: number; minutes: number } {
  const total = Math.max(0, Math.ceil(ms / MINUTE))
  return { hours: Math.floor(total / 60), minutes: total % 60 }
}

/** 每日刷新时刻（HH:MM）是当天第几分钟。 */
export function resetMinutesOf(reset: string): number | null {
  const match = /^(\d{1,2}):(\d{2})$/.exec(reset)
  return match ? Number(match[1]) * 60 + Number(match[2]) : null
}

/** 每日刷新时刻（HH:MM）在当天的横向位置。 */
export function resetLeft(reset: string): number | null {
  const minutes = resetMinutesOf(reset)
  return minutes === null ? null : (minutes / 1440) * 100
}
