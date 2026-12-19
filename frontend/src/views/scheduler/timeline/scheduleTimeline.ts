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
const MIN_BLOCK = 0.6
/** 定时器的补跑宽限（分钟），与后端 TIMED_START_GRACE 一致。 */
const TIMED_GRACE_MINUTES = 10
/**
 * 计入「没运行」的缘由。记录开始前没有数据；unscheduled 是当时生效的定时配置里没有这一班
 * （计划按现在的配置展开），unknown 是在线却既没有运行也没有放弃记录，都只标出不计数。
 */
const UNCOUNTED: readonly MissCause[] = ['beforeRecording', 'unknown', 'unscheduled']
export const countsAsMissed = (cause: MissCause | null) =>
  cause !== null && !UNCOUNTED.includes(cause)
/** 计入没运行的缘由在块上的小图标；只作参考的缘由不加图标、整块淡显。 */
export const MISS_ICONS: Partial<Record<MissCause, string>> = {
  late: '◔',
  blocked: '⊘',
  error: '✕',
  offline: '◌',
}
/**
 * 只作参考的计划：记录开始前没有数据，按现在配置推算的当时并没有排。
 * 可以收起不画，统计不受影响；unknown 在线却没有记录，可能是真问题，始终画出。
 */
export const isReferencePlan = (block: TimelineBlock) =>
  block.kind === 'plan' && (block.miss === 'beforeRecording' || block.miss === 'unscheduled')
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
 * unknown 是在线却没有记录，beforeRecording 是开始记录之前、没有实际数据，
 * unscheduled 是当时生效的定时配置里没有这一班、只是按现在的配置推算出来的。
 */
export type MissCause =
  | 'late'
  | 'blocked'
  | 'error'
  | 'offline'
  | 'unknown'
  | 'beforeRecording'
  | 'unscheduled'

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

/**
 * 主机相对 UTC 的偏移：固定分钟数，或按时刻查。夏令时前后偏移不同，
 * 每个时刻要按它当时的偏移换成主机墙钟，否则切换那一周的块会错一小时。
 */
export type HostOffset = number | ((ms: number) => number)

const minutesAt = (offset: HostOffset, ms: number) =>
  typeof offset === 'number' ? offset : offset(ms)

/** 由接口返回的偏移变化表得出按时刻查的偏移；没有变化表时用主机当前偏移。 */
export function hostOffsetOf(
  data: Pick<QueueTimelineOut, 'hostOffsets' | 'hostUtcOffsetMinutes'>
): HostOffset {
  const changes = (data.hostOffsets ?? [])
    .map(item => ({ since: Date.parse(item.since), minutes: item.minutes }))
    .filter(change => Number.isFinite(change.since) && Number.isFinite(change.minutes))
    .sort((a, b) => a.since - b.since)
  if (changes.length === 0) return data.hostUtcOffsetMinutes
  if (changes.length === 1) return changes[0].minutes
  return ms => {
    let minutes = changes[0].minutes
    for (const change of changes) {
      if (change.since > ms) break
      minutes = change.minutes
    }
    return minutes
  }
}

/** 主机墙钟时刻（按 UTC 读取的毫秒数）对应的真实时刻；先按墙钟估偏移，再按估出的时刻校正。 */
export function wallToMs(wallMs: number, offset: HostOffset): number {
  const guess = wallMs - minutesAt(offset, wallMs) * MINUTE
  return wallMs - minutesAt(offset, guess) * MINUTE
}

export function hostWall(ms: number, offset: HostOffset): HostWall {
  const shiftedMs = ms + minutesAt(offset, ms) * MINUTE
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
export const hhmmss = (ms: number, offset: HostOffset) => {
  const wall = hostWall(ms, offset)
  return `${hhmm(wall)}:${pad(new Date(ms + minutesAt(offset, ms) * MINUTE).getUTCSeconds())}`
}
export const mmdd = (wall: HostWall) => `${pad(wall.month)}-${pad(wall.day)}`
/** 主机日期序号当天 00:00 的墙钟（用 0 偏移读取）。 */
export const dayWall = (dayIndex: number) => hostWall(dayIndex * DAY, 0)

/**
 * 查询区间：今天 1 天；未来 7 天从今天起；过去 7 天到今天为止。
 * ``shiftDays`` 按视图跨度翻页。用主机现在的偏移拼出 ISO 时刻；区间跨过夏令时切换时，
 * 两端那天的偏移可能不同，所以前后各多查 QUERY_PADDING_HOURS 小时，多出来的部分
 * 由 buildTimeline 按主机日期筛掉。
 */
/** 查询区间两端各多查的小时数，大于夏令时切换的偏移差。 */
export const QUERY_PADDING_HOURS = 3

/** 同一班定时：都有墙钟标识时按标识比，否则（旧记录）按计划时刻比。 */
const sameSlot = (
  a: { wall: string | null | undefined; ms: number | null },
  b: { wall: string | null | undefined; ms: number | null }
) => (a.wall && b.wall ? a.wall === b.wall : a.ms !== null && a.ms === b.ms)

/** 记下运行顶替的最早一班；跳钟时换算到同一时刻的几班按墙钟取最早。 */
function noteEarliest(block: TimelineBlock, ms: number, wall: string | null) {
  const earliest = block.earliestPlannedMs
  if (
    earliest === null ||
    ms < earliest ||
    (ms === earliest &&
      wall !== null &&
      (!block.earliestPlannedWall || wall < block.earliestPlannedWall))
  ) {
    block.earliestPlannedMs = ms
    block.earliestPlannedWall = wall
  }
}

export function queryRange(
  mode: TimelineMode,
  shiftDays: number,
  nowMs: number,
  offsetMinutes: number
): { start: string; end: string; firstDayIndex: number; days: number } {
  const days = mode === 'today' ? 1 : 7
  const today = hostWall(nowMs, offsetMinutes).dayIndex
  const firstDayIndex = (mode === 'past7' ? today - 6 : today) + shiftDays
  const iso = (wallMs: number) => {
    const date = new Date(wallMs)
    return (
      `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}` +
      `T${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}` +
      formatOffset(offsetMinutes)
    )
  }
  const padding = QUERY_PADDING_HOURS * 60 * MINUTE
  return {
    start: iso(firstDayIndex * DAY - padding),
    end: iso((firstDayIndex + days) * DAY - 1000 + padding),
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
  /**
   * 定时班次的主机墙钟标识（YYYY-MM-DDTHH:MM:SS）。春季跳钟时不存在的班次（如 02:30）
   * 换算出的时刻会落在跳钟那一刻，对账和显示都按它，plannedMs 只用来排位置。
   */
  plannedWall: string | null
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
  /** 跨过午夜的运行在后面几天的部分；统计和提醒只算开始那一段。 */
  continued: boolean
  reason: string
  status: RunStatus | null
  lateMinutes: number | null
  /**
   * 运行块：从计划时刻到实际开始的等待段在当天的位置（百分比），晚开始时才有。
   * 补跑宽限内并成一次派发时从最早那一班算起。
   */
  wait: { left: number; width: number } | null
  /** 运行块：顶替了几班计划，并成一次派发时大于 1；earliestPlannedMs 是其中最早的一班。 */
  planCount: number
  earliestPlannedMs: number | null
  earliestPlannedWall: string | null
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
  /** 今天视图里一行对应一个队列；周视图按天分行，没有队列。 */
  queueId?: string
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
  /** 区间内只作参考的计划数（见 isReferencePlan），收起时不画。 */
  referencePlans: number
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

/**
 * 对上计划的实际运行以运行记录为准：跳过名单按现在的星期设置算，改过设置后可能
 * 和当时不同，这次实际跑了的托管不再列为跳过。
 */
function skippedNotRun(
  queue: QueueTimelineQueue | undefined,
  skipped: Set<string>,
  run: QueueTimelineRun
): string[] {
  const ranIds = new Set(run.scripts.map(script => script.scriptId).filter(Boolean))
  const ranNames = new Set(run.scripts.map(script => script.name).filter(Boolean))
  return (queue?.items ?? [])
    .filter(
      item =>
        item.name &&
        skipped.has(item.queueItemId) &&
        !(item.scriptId && ranIds.has(item.scriptId)) &&
        !ranNames.has(item.name)
    )
    .map(item => item.name)
}

function place(startMs: number, endMs: number | null, offset: HostOffset) {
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
  resetMinutes: number | null = null,
  showReference = true
): TimelineView {
  const offset = hostOffsetOf(data)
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
      plannedWall: run.plannedWall ?? null,
      past: true,
      estimated: false,
      estimatedSeconds: null,
      cell: false,
      tickLeft: null,
      miss: null,
      resetTickLeft: null,
      wait: null,
      planCount: 0,
      earliestPlannedMs: null,
      earliestPlannedWall: null,
      continued: false,
      reason: run.trigger,
      status,
      lateMinutes: late !== null && late >= LATE_MINUTES ? late : null,
      runNames: run.scripts.map(script => script.name).filter(Boolean),
      skippedNames: [],
      run,
    }
  })

  const recordingSince = data.recordingSince ? Date.parse(data.recordingSince) : null
  const uptime = (data.uptime ?? []).map(span => [Date.parse(span.start), Date.parse(span.end)])
  const missed = (data.missed ?? []).map(item => ({ ...item, ms: Date.parse(item.plannedAt) }))
  /** 已过去、没对上运行的计划为什么没跑；还在排队或补跑窗口内的不判定。 */
  // 定时按同一班精确对上（相邻一分钟的两班不能串；跳钟时换算到同一时刻的两班也不能串）；
  // 循环时刻是推算的，取 3 分钟内最近的一条。
  const loggedMiss = (queueId: string, reason: string, ms: number, wall: string | null) => {
    const own = missed.filter(item => item.queueId === queueId && item.reason === reason)
    if (reason === 'timed') {
      return own.find(item => sameSlot({ wall: item.plannedWall, ms: item.ms }, { wall, ms }))
    }
    let best: (typeof own)[number] | undefined
    for (const item of own) {
      const gap = Math.abs(item.ms - ms)
      if (gap <= 3 * MINUTE && (!best || gap < Math.abs(best.ms - ms))) best = item
    }
    return best
  }
  const missCause = (
    queueId: string,
    reason: string,
    ms: number,
    wall: string | null,
    scheduledThen: boolean | null | undefined
  ): MissCause | null => {
    if (nowMs - ms < MISS_AFTER_MINUTES * MINUTE) return null
    const logged = loggedMiss(queueId, reason, ms, wall)
    // 记了「并入后一班」却找不到那次运行（如运行区间没写进库）：说不清，按 unknown 标出
    if (logged) return logged.cause === 'merged' ? 'unknown' : (logged.cause as MissCause)
    if (recordingSince === null || ms < recordingSince) return 'beforeRecording'
    // 当时的配置里没有这一班：离线也不能说明漏跑了它
    if (scheduledThen === false) return 'unscheduled'
    // 心跳每分钟一次，末端放宽两分钟。
    const online = uptime.some(([start, end]) => ms >= start && ms <= end + 2 * MINUTE)
    return online ? 'unknown' : 'offline'
  }

  // 已有实际运行对应的计划不再单独画：定时按计划时刻对上，循环按开始时刻 3 分钟内对上。
  // 睡眠醒来时定时器会把补跑宽限内到点的几个定时并成一次派发，运行只带最后一个计划时刻，
  // 前面几个由定时器记为 merged：只有这样记过的，才拿同队列宽限内稍后计划时刻的运行顶替。
  // 普通启动后只派发后一班时没有这条记录，前一班照常按在线时段等判定没跑的原因。
  const matched = (queueId: string, reason: string, ms: number, wall: string | null) => {
    const own = runBlocks.filter(block => block.queueId === queueId && block.run)
    if (reason !== 'timed') {
      return own.find(
        block => block.reason === 'cycle' && Math.abs(block.startMs - ms) <= 3 * MINUTE
      )
    }
    const exact = own.find(
      block =>
        block.reason === 'timed' &&
        sameSlot({ wall: block.plannedWall, ms: block.plannedMs }, { wall, ms })
    )
    if (exact || loggedMiss(queueId, reason, ms, wall)?.cause !== 'merged') return exact
    // 与定时器同一口径：先后按墙钟比，间隔按真实时间算。跳钟时并成一次派发的几班
    // 墙钟可以差得比宽限多，换算后却落在同一时刻。
    const later = (block: TimelineBlock) =>
      block.plannedWall && wall ? block.plannedWall > wall : (block.plannedMs ?? -Infinity) > ms
    return own.find(
      block =>
        block.reason === 'timed' &&
        block.plannedMs !== null &&
        later(block) &&
        block.plannedMs - ms <= TIMED_GRACE_MINUTES * MINUTE
    )
  }

  // 对上运行的计划不单独画，但仍算进计划次数；按日期记下，只数区间内的。
  const matchedPlans: { queueId: string; dayIndex: number }[] = []
  const planBlocks: TimelineBlock[] = data.occurrences.flatMap(occurrence => {
    const entry = queues.get(occurrence.queueId)
    if (!entry) return []
    const ms = Date.parse(occurrence.plannedAt)
    const slotWall = occurrence.plannedWall ?? null
    const run = matched(occurrence.queueId, occurrence.reason, ms, slotWall)
    const skipped = new Set(occurrence.skippedQueueItemIds)
    if (run) {
      matchedPlans.push({ queueId: occurrence.queueId, dayIndex: hostWall(ms, offset).dayIndex })
      run.plannedMs ??= ms
      run.plannedWall ??= slotWall
      run.planCount += 1
      noteEarliest(run, ms, slotWall)
      run.skippedNames = skippedNotRun(entry.queue, skipped, run.run!)
      return []
    }
    const names = itemNames(entry.queue, skipped)
    const estimate = entry.queue.estimatedSeconds ?? null
    const { wall, left, width } = place(ms, estimate ? ms + estimate * 1000 : null, offset)
    const past = ms <= nowMs
    return [
      {
        key: `plan-${occurrence.queueId}-${occurrence.reason}-${slotWall ?? occurrence.plannedAt}-${occurrence.timeSetId ?? ''}`,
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
        plannedWall: slotWall,
        past,
        estimated: occurrence.estimated,
        estimatedSeconds: estimate,
        cell: !estimate,
        tickLeft: null,
        miss: past
          ? missCause(occurrence.queueId, occurrence.reason, ms, slotWall, occurrence.scheduledThen)
          : null,
        resetTickLeft: null,
        wait: null,
        planCount: 0,
        earliestPlannedMs: null,
        earliestPlannedWall: null,
        continued: false,
        reason: occurrence.reason,
        status: null,
        lateMinutes: null,
        run: null,
        ...names,
      } satisfies TimelineBlock,
    ]
  })

  // 跨过午夜的运行按天切开，后面几天各画一段（从零点画起），开着的页面跨天也看得到。
  const runSegments = runBlocks.flatMap(block => {
    if (block.endMs === null) return [block]
    const lastDay = hostWall(Math.max(block.startMs, block.endMs - 1), offset).dayIndex
    const segments = [block]
    for (let day = block.dayIndex + 1; day <= Math.min(lastDay, block.dayIndex + 31); day++) {
      const dayStart = wallToMs(day * DAY, offset)
      const span = ((block.endMs - dayStart) / MINUTE / 1440) * 100
      segments.push({
        ...block,
        key: `${block.key}@${day}`,
        wait: null,
        dayIndex: day,
        left: 0,
        width: Math.min(Math.max(span, MIN_BLOCK), 100),
        continued: true,
      })
    }
    return segments
  })

  // 晚开始的运行画出从计划时刻到实际开始的等待段，截在开始那天的零点。
  for (const block of runBlocks) {
    if (block.plannedMs !== null) noteEarliest(block, block.plannedMs, block.plannedWall)
    const from = block.earliestPlannedMs
    if (from === null || block.startMs - from < LATE_MINUTES * MINUTE) continue
    const waitStart = Math.max(from, wallToMs(block.dayIndex * DAY, offset))
    block.wait = {
      left: (hostWall(waitStart, offset).minuteOfDay / 1440) * 100,
      width: ((block.startMs - waitStart) / MINUTE / 1440) * 100,
    }
  }

  const blocks = [...planBlocks, ...runSegments]
    .filter(block => inRange(block.dayIndex))
    .sort((a, b) => a.startMs - b.startMs)

  // 收起参考计划时只是不画，统计、提醒照常按全部计划算。
  const drawn = showReference ? blocks : blocks.filter(block => !isReferencePlan(block))
  const shown = data.queues.filter(
    queue => queue.timeEnabled || queue.cycleEnabled || drawn.some(b => b.queueId === queue.queueId)
  )
  let rows: TimelineRow[]
  if (mode === 'today') {
    rows = shown.map(queue => ({
      key: queue.queueId,
      queueId: queue.queueId,
      title: queue.name,
      subtitle: queue.items
        .map(item => item.name)
        .filter(Boolean)
        .join(' · '),
      avatar: [...queue.name][0] ?? '?',
      color: colorOf(queue.queueId),
      timeSetCount: queue.timeSetCount ?? 0,
      isToday: false,
      blocks: drawn.filter(b => b.queueId === queue.queueId),
      bands: [],
    }))
    const others = drawn.filter(b => b.queueId === null)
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
        blocks: drawn.filter(b => b.dayIndex === dayIndex),
        bands: [],
      }
    })
  }

  for (const row of rows) layoutCells(row.blocks, offset)
  if (resetMinutes !== null) {
    for (const block of blocks) if (!block.continued) markReset(block, resetMinutes, offset)
  }

  const plans = blocks.filter(b => b.kind === 'plan')
  // 当时的配置里没有的班次只是按现在的配置推算出来的，画出来但不算计划次数。
  const realPlans = plans.filter(b => b.miss !== 'unscheduled')
  const upcoming = plans.find(b => !b.past) ?? null
  // 一次运行只算一次：取它在区间里最早画出的一段（开始那天不在区间里时取后面的段）。
  const runs: TimelineBlock[] = []
  const counted = new Set<QueueTimelineRun>()
  for (const block of blocks) {
    if (block.kind !== 'run' || !block.run || counted.has(block.run)) continue
    counted.add(block.run)
    runs.push(block)
  }
  const matchedInRange = matchedPlans.filter(plan => inRange(plan.dayIndex))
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

  const missedPlans = plans.filter(b => countsAsMissed(b.miss))
  const today = now.dayIndex >= firstDayIndex && now.dayIndex < firstDayIndex + days
  return {
    rows,
    nowLeft: today ? (now.minuteOfDay / 1440) * 100 : null,
    nowRowKey: today && mode !== 'today' ? String(now.dayIndex) : null,
    // 计划次数只数计划：未画出的计划块已换成对上的实际运行。
    plannedCount: realPlans.length + matchedInRange.length,
    plannedQueues: new Set(
      [...realPlans, ...runs].map(b => b.queueId).filter((id): id is string => id !== null)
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
      b =>
        !b.continued &&
        b.resetTickLeft !== null &&
        (b.kind === 'run' || (!b.past && b.estimatedSeconds))
    ),
    stats: queueStats(shown, realPlans, runs, matchedInRange, colorOf),
    recordingSince,
    referencePlans: blocks.filter(isReferencePlan).length,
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
  matched: { queueId: string }[],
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
        matched.filter(plan => plan.queueId === queue.queueId).length,
      runs: own.length,
      success: own.filter(b => b.status === 'success' || b.status === 'partial').length,
      failed: own.filter(b => b.status === 'failed').length,
      missed: plans.filter(b => b.queueId === queue.queueId && countsAsMissed(b.miss)).length,
      medianMs: durations.length ? median(durations) : null,
      longestMs: durations.length ? Math.max(...durations) : null,
      avgLateMinutes: lates.length
        ? Math.round(lates.reduce((sum, value) => sum + value, 0) / lates.length)
        : null,
    }
  })
}

/** 块的起止跨过每日刷新时刻时，记下刷新时刻在块内的位置。 */
function markReset(block: TimelineBlock, resetMinutes: number, offset: HostOffset) {
  if (block.endMs === null || block.cell) return
  const startDay = hostWall(block.startMs, offset).dayIndex
  for (const dayIndex of [startDay, startDay + 1]) {
    const resetMs = wallToMs(dayIndex * DAY + resetMinutes * MINUTE, offset)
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
function layoutCells(blocks: TimelineBlock[], offset: HostOffset) {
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

/** 时间轴只显示一天中的某段时间（整点，0–24）；块位置仍按整天算，显示时再换算。 */
export interface HourWindow {
  from: number
  to: number
}
export const FULL_DAY: HourWindow = { from: 0, to: 24 }
/** 时段最短两小时：再短连一次运行都装不下。 */
export const MIN_WINDOW_HOURS = 2

export function clampWindow(from: number, to: number): HourWindow {
  let lo = Math.round(Math.min(Math.max(from, 0), 24))
  let hi = Math.round(Math.min(Math.max(to, 0), 24))
  if (hi < lo) [lo, hi] = [hi, lo]
  if (hi - lo < MIN_WINDOW_HOURS) {
    hi = Math.min(lo + MIN_WINDOW_HOURS, 24)
    lo = hi - MIN_WINDOW_HOURS
  }
  return { from: lo, to: hi }
}

/** 以某个时刻为中心取 span 小时；碰到 0 点或 24 点就整体平移，长度不变。 */
export function windowAround(minuteOfDay: number, span: number): HourWindow {
  const from = Math.min(Math.max(Math.floor(minuteOfDay / 60 - span / 2), 0), 24 - span)
  return clampWindow(from, from + span)
}

export const isFullDay = (window: HourWindow) => window.from <= 0 && window.to >= 24

/** 整天的百分比位置换算到时段内的百分比；时段外的结果会小于 0 或大于 100。 */
export function zoomLeft(left: number, window: HourWindow) {
  return (((left / 100) * 24 - window.from) / (window.to - window.from)) * 100
}

export function zoomWidth(width: number, window: HourWindow) {
  return (width * 24) / (window.to - window.from)
}

/**
 * 时段内的刻度：超过六小时每小时一条，六小时以内每半小时一条。
 * 长于十二小时时单数小时是次刻度；更短时整点是主刻度、半点是次刻度。
 */
export function axisTicks(window: HourWindow) {
  const span = window.to - window.from
  const step = span > 6 ? 60 : 30
  const ticks: { minutes: number; left: number; minor: boolean; label: string }[] = []
  for (let minutes = window.from * 60; minutes <= window.to * 60; minutes += step) {
    const hour = Math.floor(minutes / 60)
    ticks.push({
      minutes,
      left: ((minutes / 60 - window.from) / span) * 100,
      minor: span > 12 ? hour % 2 === 1 : minutes % 60 !== 0,
      label: `${String(hour).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`,
    })
  }
  return ticks
}
