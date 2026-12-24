import { DAY, dayOf } from '../model/clock'
import { partsOf, storedQueues } from '../model/queueParts'
import type {
  LiveState,
  Minute,
  Projection,
  TimelineFollow,
  TimelineItem,
  TimelinePlan,
  TimelineQueue,
  TimelineRun,
} from '../model/types'
import { acceptDues, emitWaiting, releaseWaiting, type Due } from './desks'
import { seedLive, seedWaiting } from './live'
import { firePower, startCountdown } from './power'
import { finishDue, scheduleLoop } from './rounds'
import { blockerOf, makeRun } from './run'
import { EPS, emit, isTurn } from './world'
import type { ProjectOptions, QueueState, SlotHit, Step, World } from './world'

/**
 * 从现在往后推到 until：接下来谁几点在哪一行跑、什么时候睡着。
 *
 * 照后端的受理和等锁走一遍（app/core/timer.py、task_manager.py、app/task/script_expander.py、
 * app/core/power.py），加上旁边改队列设置的三个（run_wait.py、run_follow.py、once_slots.py）。
 * 只推算，不改 plan 和 live。循环推多少轮有上限，见 MAX_ROUNDS、MAX_LOOPS。
 */
export function projectTimeline(
  plan: TimelinePlan,
  live: LiveState,
  until: Minute,
  options: ProjectOptions
): Projection {
  const world = createWorld(plan, live, until, options)
  seedLive(world, live)
  seedWaiting(world, plan, live)
  settle(world, live.now)
  for (;;) {
    const at = nextAt(world)
    if (at === Infinity || at > until + EPS) break
    step(world, at)
  }
  emitLeft(world)
  emitWaiting(world)
  world.runs.sort((a, b) => (a.start ?? a.due) - (b.start ?? b.due))
  return { runs: world.runs, gaps: world.gaps }
}

function createWorld(
  plan: TimelinePlan,
  live: LiveState,
  until: Minute,
  options: ProjectOptions
): World {
  const shown = new Set(plan.lanes.map(({ id }) => id))
  const active = plan.queues.filter(queue => isActive(queue, shown))
  // 接在后面的都接在前一条的最后一段后面，前一条不推的也要认得出是哪一段
  const drawnAs = new Map(
    active.flatMap(queue => partsOf(queue).map((part): [string, string] => [part.id, queue.id]))
  )
  const queues = storedQueues(plan)
    .filter(({ id }) => drawnAs.has(id))
    .map((queue, index) => queueState(queue, index, drawnAs.get(queue.id)!, live, options))
  const world: World = {
    now: live.now,
    options,
    shown,
    queues,
    loopDue: new Float64Array(queues.length),
    followers: new Map(),
    loops: 0,
    slots: [],
    slotAt: 0,
    lines: new Map(),
    running: [],
    taken: [],
    desks: new Map(),
    waiting: [],
    busy: 0,
    ended: false,
    last: null,
    pending: null,
    pendingBy: { scriptId: null, file: null },
    countdown: null,
    asleepUntil: null,
    runs: [],
    gaps: [],
  }
  for (const queue of queues) {
    scheduleLoop(world, queue)
    if (queue.follow) seedFollower(world, queue, queue.follow, live.followDue[queue.id])
  }
  for (const queue of queues) {
    queue.glued = (world.followers.get(queue.id) ?? []).filter(next => !next.follow!.minutes)
  }
  // 后面几段总排在前一段后面，倒着加才加得全
  for (const queue of [...queues].reverse()) {
    const next = queue.glued.find(({ drawnAs: home }) => home === queue.drawnAs)
    queue.rest = next ? next.steps.length + next.rest : 0
  }
  world.slots = slotHits(plan, world, until)
  return world
}

/** 接在别的后面的；due = 前一条已经跑完，后端排好了它几点开。 */
function seedFollower(
  { followers, loopDue }: World,
  queue: QueueState,
  { queueId, minutes }: TimelineFollow,
  due: Minute | null | undefined
): void {
  followers.set(queueId, [...(followers.get(queueId) ?? []), queue])
  if (due == null) return
  loopDue[queue.index] = due
  queue.followFrom = due - minutes
}

/** 停用的不推；一项都不在现有的行里的也不推。没有项的是定时关机。 */
function isActive(queue: TimelineQueue, shown: Set<string>): boolean {
  if (queue.paused) return false
  if (!queue.items.length) return queue.power !== null
  return queue.items.some(({ lane }) => shown.has(lane))
}

function queueState(
  queue: TimelineQueue,
  index: number,
  drawnAs: string,
  live: LiveState,
  options: ProjectOptions
): QueueState {
  const { id } = queue
  const last = live.lastCycle[id] ?? null
  const next = queue.loop?.next ?? null
  const started = live.lastStartup[id] ?? null
  return {
    index,
    id,
    drawnAs,
    steps: queue.items.map((item, position) => stepOf(item, position, options)),
    startup: queue.startup,
    power: queue.power,
    // 存量配置里的 0 后端也按 1 分钟倒计时
    powerDelay: Math.max(1, queue.powerDelay),
    every: queue.loop?.every ?? 0,
    // 受理过就用掉了，只是配置还没读回来
    next: next !== null && last !== null && last >= next - EPS ? null : next,
    base: last ?? live.now,
    fromFinish: queue.loop?.anchor === 'finish',
    pinned: false,
    follow: queue.follow,
    followFrom: null,
    rounds: 0,
    active: 0,
    looping: 0,
    lastEnd: live.lastCycleEnd[id] ?? null,
    lastStartup: started === null ? null : dayOf(started),
    glued: [],
    rest: 0,
    desks: [],
    behind: [],
  }
}

function stepOf(item: TimelineItem, position: number, options: ProjectOptions): Step {
  return {
    position,
    itemId: item.id,
    scriptId: item.scriptId,
    file: item.file,
    lane: item.lane,
    takesTurns: isTurn(options, item),
    users: [...(item.users ?? options.usersOf?.(item) ?? [])],
    days: [...item.days],
    estimate: Math.max(0, options.estimateOf(item)),
    state: 'plan',
  }
}

/** 把 now 之后的定时都列出来。多列八天，睡着以后要知道下一个是几点。 */
function slotHits(plan: TimelinePlan, world: World, until: Minute): SlotHit[] {
  const { now, options } = world
  const from = dayOf(now)
  const to = dayOf(until) + 8
  const weekdays = Array.from({ length: Math.max(0, to - from + 1) }, (_, i) =>
    options.weekdayOf(from + i)
  )
  const states = new Map(world.queues.map(queue => [queue.id, queue]))
  const hits: SlotHit[] = []
  for (const { id, slots } of plan.queues) {
    const queue = states.get(id)
    if (!queue) continue
    for (const { id: slotId, minute, days, once, enabled } of slots) {
      if (!enabled) continue
      weekdays.forEach((weekday, i) => {
        const at = (from + i) * DAY + minute
        const runs = once === null ? days[weekday] : once === from + i
        if (runs && at > now + EPS) hits.push({ at, queue, slotId, dated: once !== null })
      })
    }
  }
  return hits.sort((a, b) => a.at - b.at)
}

/** 倒计时里、睡着的时候都不受理：到点的定时就错过了，循环等到能受理时补一轮。 */
const isClosed = ({ countdown, asleepUntil }: World): boolean =>
  countdown !== null || asleepUntil !== null

/** 下一件事什么时候发生。 */
function nextAt(world: World): Minute {
  let at = Math.min(world.countdown?.end ?? Infinity, world.asleepUntil ?? Infinity)
  if (world.running.length) at = Math.min(at, world.running[0].end)
  if (world.slotAt < world.slots.length) at = Math.min(at, world.slots[world.slotAt].at)
  if (!isClosed(world)) at = Math.min(at, nextLoop(world))
  return Math.max(at, world.now)
}

function nextLoop({ loopDue }: World): Minute {
  let at = Infinity
  for (let i = 0; i < loopDue.length; i++) if (loopDue[i] < at) at = loopDue[i]
  return at
}

function step(world: World, at: Minute): void {
  world.now = at
  if (world.asleepUntil !== null && at >= world.asleepUntil - EPS) world.asleepUntil = null
  finishDue(world, at)
  settle(world, at)
  if (world.countdown && world.countdown.end <= at + EPS) {
    firePower(world, world.countdown.run, at)
  }
  const hits = takeSlots(world, at)
  if (!isClosed(world)) acceptDue(world, at, hits)
  settle(world, at)
}

/** 有跑完的以后：排着队的先开，都跑完了才倒计时。 */
function settle(world: World, at: Minute): void {
  releaseWaiting(world, at)
  startCountdown(world, at)
}

/** 这一刻到点的定时；同一条队列有两个写成一样的，只算一次。 */
function takeSlots(world: World, at: Minute): Map<QueueState, string> | null {
  let hits: Map<QueueState, string> | null = null
  for (; world.slotAt < world.slots.length; world.slotAt++) {
    const hit = world.slots[world.slotAt]
    if (hit.at > at + EPS) break
    hits ??= new Map()
    hits.set(hit.queue, hit.slotId)
  }
  return hits
}

/** 同时到点的按队列的先后受理。 */
function acceptDue(world: World, at: Minute, hits: Map<QueueState, string> | null): void {
  const { queues, loopDue } = world
  const dues: Due[] = []
  for (let i = 0; i < queues.length; i++) {
    const [queue, slotId] = [queues[i], hits?.get(queues[i])]
    if (slotId !== undefined) dues.push({ queue, trigger: 'timed', slotId })
    if (loopDue[i] <= at + EPS) dues.push({ queue, trigger: 'cycle', slotId: null })
  }
  if (dues.length) acceptDues(world, dues, at)
}

/** 推到头还没开跑的：等着的、已经受理但没轮到的，都要看得见。 */
function emitLeft(world: World): void {
  for (const [holder, ...waiting] of world.lines.values()) {
    for (const { run } of waiting) {
      run.blockedBy = blockerOf(holder.step)
      emit(world, run)
    }
  }
  for (const round of world.taken) {
    for (const rest of round.steps.slice(round.at + 1)) {
      emit(world, makeRun(round, rest, world.now))
    }
  }
  if (world.pending) emit(world, waitingPower(world, world.pending))
}

function waitingPower(world: World, run: TimelineRun): TimelineRun {
  const [by] = world.running
  if (by) run.blockedBy = blockerOf(by.step)
  return run
}
