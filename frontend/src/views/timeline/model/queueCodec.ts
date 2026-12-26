import type { QueueItem_Schedule } from '@/api'
import type { Clock } from './clock'
import {
  dateFromDay,
  dayFromDate,
  isoFromMinute,
  minuteFromIso,
  slotMinute,
  withSlotMinute,
} from './configTime'
import { FILE_LANE, fileItemId } from './fileQueue'
import {
  ITEM_INFO,
  ITEM_SCHEDULE,
  QUEUE_CYCLE,
  QUEUE_INFO,
  readDays,
  SLOT_INFO,
  writeDays,
  type PausedTrigger,
  type QueueCycle,
  type QueueInfo,
  type QueueItemInfo,
  type StoredItem,
  type TimeSetInfo,
} from './queueFields'
import type {
  FileRole,
  StartupMode,
  TimelineItem,
  TimelineQueue,
  TimelineScript,
  TimelineSlot,
} from './types'

/**
 * 队列、定时、项和配置字段的逐个互换。
 *
 * 写的一侧都从 saved（读出来时的原样）出发，只覆盖含义变了的字段。时间轴只留时分、行这些
 * 换算过的值，全部重新生成的话，撤销回来的配置会和原来差一截。
 */

export const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b)

const near = (a: number | null, b: number | null) =>
  a === b || (a !== null && b !== null && Math.abs(a - b) < 1e-6)

/** 只在和原值（缺了就按默认）不同时覆盖；新建的对象因此只带必要的字段。 */
function put<T extends object, K extends keyof T>(
  target: T,
  defaults: T,
  key: K,
  value: T[K]
): void {
  if (!same(target[key] ?? defaults[key], value)) target[key] = value
}

export interface Triggers {
  paused: boolean
  time: boolean
  cycle: boolean
  startup: StartupMode
}

/**
 * 停用时三个开关都是关的，原来开着哪几个看 PausedTriggers。
 *
 * 旧页面不认识停用，直接打开了某一种的，那就是在用，不再看原来记着的。
 *
 * 接在别的队列后面的本来就没有触发，记着空的也是停用；它的循环是后端在前一条跑完时
 * 临时打开的，不是用户设的。
 */
export function readTriggers(info: QueueInfo): Triggers {
  const { TimeEnabled, CycleEnabled, StartUpMode, PausedTriggers, FollowQueueId } = info
  const on = {
    paused: false,
    time: !!TimeEnabled,
    cycle: !!CycleEnabled && !FollowQueueId,
    startup: StartUpMode ?? 'Never',
  }
  if (on.time || on.cycle || on.startup !== 'Never') return on
  if (!PausedTriggers || (!PausedTriggers.length && !FollowQueueId)) return on
  return {
    paused: true,
    time: PausedTriggers.includes('Time'),
    cycle: PausedTriggers.includes('Cycle'),
    startup: PausedTriggers.find(key => key === 'Always' || key === 'DailyFirst') ?? 'Never',
  }
}

export const savedQueue = (queue: TimelineQueue) =>
  queue.saved?.uid === queue.id ? queue.saved : undefined

/** 前一条跑完了，后端替它临时打开了循环，在等到点。改接到别的后面就不算了。 */
export function isArmed(queue: TimelineQueue): boolean {
  const { FollowQueueId, CycleEnabled } = savedQueue(queue)?.Info ?? {}
  return !!CycleEnabled && !!queue.follow && queue.follow.queueId === FollowQueueId
}

/**
 * 定时总开关。旧队列关着它时，留下的定时项都读成没启用，不能因为写回就打开；
 * 但一种触发都不剩时要开着：全关的是只手动点的队列，会从时间轴上消失，也撤销不回来。
 * 接在别人后面的不会，留着几点没启用的照样关着。
 */
function timeOf(queue: TimelineQueue): boolean {
  const saved = savedQueue(queue)
  if (queue.slots.some(slot => slot.enabled)) return true
  if (queue.follow) return false
  if (!queue.loop && queue.startup === 'Never') return true
  return saved ? readTriggers(saved.Info).time : queue.slots.length > 0
}

function writeTriggers(queue: TimelineQueue): Partial<QueueInfo> {
  const time = timeOf(queue)
  if (!queue.paused) {
    return {
      TimeEnabled: time,
      // 后端已经排好它几点开的，改别的不能把这次关掉
      CycleEnabled: queue.follow ? isArmed(queue) : queue.loop !== null,
      StartUpMode: queue.startup,
      PausedTriggers: null,
    }
  }
  const held: PausedTrigger[] = []
  if (time) held.push('Time')
  if (queue.loop) held.push('Cycle')
  if (queue.startup !== 'Never') held.push(queue.startup)
  return {
    TimeEnabled: false,
    CycleEnabled: false,
    StartUpMode: 'Never',
    PausedTriggers: held,
  }
}

export function readLoop(info: QueueInfo, cycle: QueueCycle, clock: Clock): TimelineQueue['loop'] {
  if (!readTriggers(info).cycle) return null
  return {
    every: cycle.IntervalMinutes ?? QUEUE_CYCLE.IntervalMinutes,
    anchor: cycle.IntervalAnchor ?? QUEUE_CYCLE.IntervalAnchor,
    next: minuteFromIso(cycle.NextRunAtOverride, clock),
  }
}

/** 头上、尾上的脚本文件。去掉了只关开关，路径留着，旧页面里再打开还是它。 */
function writeFiles({ items }: TimelineQueue): Partial<QueueInfo> {
  const fileOf = (role: FileRole) => items.find(item => item.role === role)?.file
  const [before, after] = [fileOf('before'), fileOf('after')]
  return {
    IfScriptBeforeTask: !!before,
    ...(before && { ScriptBeforeTask: before }),
    IfScriptAfterTask: !!after,
    ...(after && { ScriptAfterTask: after }),
  }
}

export function writeQueue(
  queue: TimelineQueue,
  clock: Clock
): { Info: QueueInfo; Cycle: QueueCycle } {
  const saved = savedQueue(queue)
  const Info: QueueInfo = { ...saved?.Info }
  const Cycle: QueueCycle = { ...saved?.Cycle }
  const want: QueueInfo = {
    ...writeTriggers(queue),
    ...writeFiles(queue),
    FollowQueueId: queue.follow?.queueId ?? null,
    ...(queue.follow && { FollowMinutes: Math.round(queue.follow.minutes) }),
    Name: queue.name,
    AfterAccomplish: (queue.power ?? 'NoAction') as QueueInfo['AfterAccomplish'],
    AfterAccomplishDelay: Math.round(queue.powerDelay),
  }
  for (const key of Object.keys(want) as (keyof QueueInfo)[]) put(Info, QUEUE_INFO, key, want[key])
  if (queue.loop) {
    put(Cycle, QUEUE_CYCLE, 'IntervalMinutes', Math.round(queue.loop.every))
    put(Cycle, QUEUE_CYCLE, 'IntervalAnchor', queue.loop.anchor)
    const { next } = queue.loop
    if (!near(minuteFromIso(Cycle.NextRunAtOverride, clock), next)) {
      Cycle.NextRunAtOverride = next === null ? null : isoFromMinute(next, clock)
    }
  }
  return { Info, Cycle }
}

export const readSlot = (
  id: string,
  info: TimeSetInfo,
  timeOn: boolean,
  clock: Clock
): TimelineSlot => ({
  id,
  minute: slotMinute(info.Time) ?? 0,
  days: readDays(info.Days),
  once: dayFromDate(info.OnceDate, clock),
  enabled: timeOn && (info.Enabled ?? true),
  saved: info,
})

export function writeSlot(slot: TimelineSlot, queue: TimelineQueue, clock: Clock): TimeSetInfo {
  const info: TimeSetInfo = { ...slot.saved }
  const { once } = slot
  if (slotMinute(info.Time) !== slot.minute) info.Time = withSlotMinute(info.Time, slot.minute)
  // 定时器不认识日期，照星期触发：只跑一次的，星期只留那一天
  const days = once === null ? slot.days : slot.days.map((_, i) => i === clock.weekdayOf(once))
  if (!same(readDays(info.Days), days)) info.Days = writeDays(days)
  put(info, SLOT_INFO, 'OnceDate', once === null ? null : dateFromDay(once, clock))
  // 总开关关着时读出来的都是没启用，不是真的关了哪一个
  if (timeOf(queue)) put(info, SLOT_INFO, 'Enabled', slot.enabled)
  return info
}

/** 后台行只存第几条，第一条存成空的。 */
const FIRST_ROW = '1'
const backgroundLane = (row: string | null | undefined) => `bg:${row || FIRST_ROW}`

function sessionOfLane(lane: string): string | null {
  if (lane === 'main') return 'main'
  if (lane === 'desktop') return 'child_session'
  return lane.startsWith('user:') ? `local_user:${lane.slice('user:'.length)}` : null
}

export function readItem(
  id: string,
  stored: StoredItem,
  lane: string,
  queueId: string
): TimelineItem {
  const info = stored.Info ?? {}
  return {
    id,
    scriptId: info.ScriptId ?? null,
    file: null,
    role: null,
    lane,
    users: info.UserIds ?? null,
    days: readDays(stored.Schedule?.Days),
    estimate: info.ExpectedMinutes ?? null,
    saved: { Info: info, Schedule: stored.Schedule ?? {}, lane, queueId },
  }
}

/** 队列的运行前、运行后脚本各画成一块。 */
export const readFileItem = (queueId: string, role: FileRole, file: string): TimelineItem => ({
  id: fileItemId(queueId, role),
  scriptId: null,
  file,
  role,
  lane: FILE_LANE,
  users: null,
  days: readDays(null),
  estimate: null,
})

function sessionOfItem(item: TimelineItem, scripts: TimelineScript[]): string | null {
  const saved = item.saved
  // 行没动过就照原来的写：托管改了默认的地方，撤销别的编辑不该把会话钉死
  if (saved?.Info.ScriptId === item.scriptId && saved.lane === item.lane) return null
  const script = scripts.find(entry => entry.id === item.scriptId)
  return script?.lane === item.lane ? 'inherit' : sessionOfLane(item.lane)
}

export function writeItem(
  item: TimelineItem,
  scripts: TimelineScript[]
): { Info: QueueItemInfo; Schedule: QueueItem_Schedule } {
  const Info: QueueItemInfo = { ...item.saved?.Info }
  const Schedule: QueueItem_Schedule = { ...item.saved?.Schedule }
  put(Info, ITEM_INFO, 'ScriptId', item.scriptId ?? '-')
  put(Info, ITEM_INFO, 'UserIds', item.users)
  const estimate = item.estimate === null ? null : Math.max(1, Math.round(item.estimate))
  put(Info, ITEM_INFO, 'ExpectedMinutes', estimate)
  if (item.lane.startsWith('bg:')) {
    if (backgroundLane(Info.BackgroundRow) !== item.lane) {
      const row = item.lane.slice('bg:'.length)
      Info.BackgroundRow = row === FIRST_ROW ? '' : row
    }
  } else {
    const session = sessionOfItem(item, scripts)
    if (session !== null) put(Info, ITEM_INFO, 'ExecutionSession', session)
  }
  if (!same(readDays(Schedule.Days ?? ITEM_SCHEDULE.Days), item.days)) {
    Schedule.Days = writeDays(item.days)
  }
  return { Info, Schedule }
}
