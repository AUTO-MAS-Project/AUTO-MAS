import { DAY, mod } from '../model/clock'
import { FILE_LANE, fileItemId } from '../model/fileQueue'
import type {
  FileRole,
  Lane,
  LiveItem,
  LiveState,
  LiveTask,
  LiveWaiting,
  Minute,
  TimelineItem,
  TimelineLoop,
  TimelinePlan,
  TimelineQueue,
  TimelineRun,
  TimelineSlot,
} from '../model/types'
import { idleLive } from './live'
import { projectTimeline } from './project'
import { roundKey } from './run'
import type { ProjectOptions } from './world'

/** 用例共用的造数据函数。今天当作周三。 */
export const at = (hour: number, minute = 0, day = 0): Minute => day * DAY + hour * 60 + minute

export const everyDay = (): boolean[] => Array.from({ length: 7 }, () => true)
export const except = (...off: number[]): boolean[] => everyDay().map((_, i) => !off.includes(i))

export const slot = (hour: number, minute = 0, more: Partial<TimelineSlot> = {}): TimelineSlot => ({
  id: `s${hour}:${minute}`,
  minute: hour * 60 + minute,
  days: everyDay(),
  once: null,
  enabled: true,
  ...more,
})

/** id 同时当托管 id 用 */
export const item = (
  id: string,
  lane: string,
  estimate: number,
  more: Partial<TimelineItem> = {}
): TimelineItem => ({
  id,
  scriptId: id,
  file: null,
  role: null,
  lane,
  users: ['u'],
  days: everyDay(),
  estimate,
  ...more,
})

/** 队列的运行前、运行后脚本 */
export const file = (queueId: string, role: FileRole, estimate = 5): TimelineItem =>
  item(fileItemId(queueId, role), FILE_LANE, estimate, {
    scriptId: null,
    file: `.bat`,
    role,
    users: null,
  })

export const queue = (
  id: string,
  items: TimelineItem[],
  more: Partial<TimelineQueue> = {}
): TimelineQueue => ({
  id,
  name: id,
  paused: false,
  slots: [],
  startup: 'Never',
  loop: null,
  follow: null,
  power: null,
  powerDelay: 1,
  items,
  ...more,
})

export const loop = (
  every: number,
  next: Minute | null = null,
  anchor: TimelineLoop['anchor'] = 'start'
): TimelineLoop => ({ every, anchor, next })

const LANES: Lane[] = ['main', 'emu:1', 'emu:2', 'emu:3', 'user:g', 'bg:1'].map(id => ({
  id,
  kind: 'background',
  name: id,
}))

export const plan = (...queues: TimelineQueue[]): TimelinePlan => ({ lanes: LANES, queues })

export const live = (now: Minute, more: Partial<LiveState> = {}): LiveState => ({
  ...idleLive(now),
  ...more,
})

export const liveItem = (
  id: string,
  lane: string,
  estimate: number,
  more: Partial<LiveItem> = {}
): LiveItem => ({
  itemId: id,
  scriptId: id,
  file: null,
  lane,
  users: ['u'],
  state: 'pending',
  due: null,
  start: null,
  end: null,
  estimate,
  ...more,
})

export const running = (id: string, lane: string, estimate: number, start: Minute): LiveItem =>
  liveItem(id, lane, estimate, { state: 'running', due: start, start })

export const task = (
  queueId: string | null,
  accepted: Minute,
  items: LiveItem[],
  more: Partial<LiveTask> = {}
): LiveTask => {
  const taskId = more.taskId ?? `t-${queueId}`
  const trigger = more.trigger ?? (queueId === null ? 'manual' : 'timed')
  const round = { trigger, slotId: null, occurrence: accepted }
  return {
    taskId,
    queueId,
    partId: queueId,
    name: '',
    trigger,
    accepted,
    round: { key: roundKey({ ...round, taskId, queueId }), ...round },
    offset: 0,
    count: items.length,
    items,
    power: null,
    powerDelay: 1,
    ...more,
  }
}

/** 接口说的在排队的 */
export const waiting = (
  partId: string | null,
  planned: Minute,
  more: Partial<LiveWaiting> = {}
): LiveWaiting => ({
  id: `w-${partId}`,
  kind: 'timed',
  partId,
  items: null,
  planned,
  after: null,
  ...more,
})

export function project(
  timeline: TimelinePlan,
  state: LiveState,
  until: Minute = at(24),
  more: Partial<ProjectOptions> = {}
) {
  const { runs, gaps } = projectTimeline(timeline, state, until, {
    estimateOf: one => one.estimate ?? 30,
    weekdayOf: day => mod(2 + day, 7),
    wakeEnabled: true,
    ...more,
  })
  const of = (id: string): TimelineRun[] => runs.filter(run => (run.itemId ?? run.power) === id)
  return { runs, gaps, of, starts: (id: string) => of(id).map(run => run.start) }
}
