import { dayOf, minuteOfDay } from '../model/clock'
import { isHeld } from '../model/runRules'
import type {
  LiveItem,
  LiveState,
  LiveTask,
  LiveWaiting,
  Minute,
  RunState,
  TimelinePlan,
} from '../model/types'
import { enqueue } from './desks'
import { firstLane } from './power'
import { enter, forward, headOf, lineOf, makeRound, needsOf, newRoot, occupy, open } from './rounds'
import { makePowerRun, makeRun } from './run'
import { emit, isTurn } from './world'
import type { Entry, QueueState, Root, Round, Step, World } from './world'

/** 过了预计还没完的，按再这么久就完推。 */
const OVERRUN = 1

const FINISHED: ReadonlySet<LiveItem['state']> = new Set(['done', 'failed', 'stopped', 'skipped'])

const STATES: Record<LiveItem['state'], RunState> = {
  pending: 'next',
  waiting: 'waiting',
  running: 'running',
  done: 'done',
  failed: 'failed',
  stopped: 'stopped',
  skipped: 'skipped',
}

/** 什么都没在跑、也没有记录的起点。 */
export const idleLive = (now: Minute): LiveState => ({
  now,
  tasks: [],
  lastCycle: {},
  lastCycleEnd: {},
  lastStartup: {},
  followDue: {},
  waiting: [],
  power: null,
})

/** 把已经受理的任务摆好，接着往后推。跑完的几项归起止记录画，这里不管。 */
export function seedLive(world: World, live: LiveState): void {
  const { now } = world
  seedPower(world, live)
  const queues = new Map(world.queues.map(queue => [queue.id, queue]))
  // 全部登记完再往下走，不然前一个任务一结束就以为都跑完了
  const seeds = live.tasks.map(task => {
    const items = task.items.map((item, position) => ({ item, position }))
    const left = items.filter(({ item }) => !FINISHED.has(item.state))
    // 只剩运行后脚本了，最后一个托管的桌面还占着
    const over = left.every(({ item }) => item.file) ? items.filter(({ item }) => !item.file) : []
    const kept = left.length ? [...over.slice(-1), ...left] : left
    const steps = kept.map(({ item, position }) => stepOf(world, item, position))
    const queue = queues.get(task.partId ?? '') ?? null
    const head = queues.get(task.queueId ?? '') ?? null
    const round = roundOf(world, task, { queue, head, steps }, live)
    // 循环受理时会清掉手动指定的下次，正跑着又有、还不是后端推的那个，就是用户刚挪的
    const first = queue && headOf(world, queue)
    const looped = task.trigger === 'cycle' || first !== queue
    if (first?.fromFinish && looped && first.next !== null) {
      first.pinned = !isHeld(first.next, now)
    }
    world.taken.push(round)
    open(world, round)
    return { round, at: kept.length - left.length, current: left[0]?.item }
  })
  // 在跑的已经拿着托管和模拟器，等着的按先来后到
  for (const { round, at, current } of seeds) {
    round.at = at
    if (current?.state === 'running') seedRunning(world, round, current)
  }
  const waiting = seeds
    .filter(({ current }) => current?.state !== 'running')
    .map(({ round, current }) => ({ round, due: Math.min(current?.due ?? now, now) }))
    .sort((a, b) => a.due - b.due)
  for (const { round, due } of waiting) {
    if (!round.steps.length || !enter(world, round, due, now)) forward(world, round, now)
  }
}

/** 现在就在排队的。接口不说是哪个定时，照安排认。 */
export function seedWaiting(world: World, plan: TimelinePlan, live: LiveState): void {
  const queues = new Map(world.queues.map(queue => [queue.id, queue]))
  for (const one of live.waiting) {
    const { id, kind, partId, planned, items, after } = one
    const queue = queues.get(partId ?? '') ?? null
    if (!queue && !items) continue
    const slot = kind === 'timed' ? slotAt(world, plan, partId, planned) : null
    const trigger = kind === 'follow' ? 'timed' : kind
    const own: Root = queue
      ? newRoot(queue, { trigger, slotId: slot?.id ?? null }, planned)
      : { ...loose(trigger, planned), key: '' }
    const root: Root = { ...own, ...after?.round, waitingId: id }
    // 手动点的可能一分钟里点了好几次
    if (kind === 'manual') root.key = `waiting/${id}`
    if (after && queue) root.queue = queues.get(queue.drawnAs) ?? null
    if (kind === 'cycle' && queue) world.loopDue[queue.index] = Infinity
    enqueue(world, {
      kind,
      root,
      queue,
      steps: items?.map((item, position) => stepOf(world, item, position)) ?? null,
      offset: after?.offset ?? 0,
      planned,
      by: null,
      live: id !== null,
    })
  }
}

/** 同一钟点可能排了几个不同的日子，要那天也响的那个 */
function slotAt(
  { options }: World,
  { queues }: TimelinePlan,
  queueId: string | null,
  planned: Minute
) {
  const day = dayOf(planned)
  const weekday = options.weekdayOf(day)
  return queues
    .find(({ id }) => id === queueId)
    ?.slots.find(
      ({ enabled, minute, days, once }) =>
        enabled &&
        minute === Math.floor(minuteOfDay(planned)) &&
        (once === null ? days[weekday] : once === day)
    )
}

/** 不走队列、直接跑托管的 */
const loose = (trigger: LiveWaiting['kind'] & Root['trigger'], occurrence: Minute) => ({
  queueId: null,
  queue: null,
  trigger,
  slotId: null,
  occurrence,
  waitingId: null,
  parts: 1,
})

function roundOf(
  world: World,
  task: LiveTask,
  { queue, head, steps }: { queue: QueueState | null; head: QueueState | null; steps: Step[] },
  live: LiveState
): Round {
  const { taskId, queueId, partId, offset, count, accepted, items, power } = task
  const root: Root = { ...task.round, queueId, queue: head, waitingId: null, parts: 1 }
  const looped = root.trigger === 'cycle' && offset === 0 && queueId !== null
  return {
    ...makeRound(world, root, accepted, { queue, steps, offset }),
    partId,
    taskId,
    size: items.length,
    count,
    power,
    powerDelay: Math.max(1, task.powerDelay),
    loopFrom: looped ? (live.lastCycleEnd[queueId] ?? null) : null,
    followFrom: null,
    cancelled: items.some(item => item.state === 'stopped'),
  }
}
function stepOf(world: World, item: LiveItem, position: number): Step {
  return {
    position,
    itemId: item.itemId,
    scriptId: item.scriptId,
    file: item.file,
    lane: item.lane,
    takesTurns: isTurn(world.options, item),
    users: [...item.users],
    accounts: item.accounts,
    days: item.days ? [...item.days] : null,
    estimate: Math.max(0, world.options.estimateOf(item)),
    state: STATES[item.state],
  }
}

function seedRunning(world: World, round: Round, item: LiveItem): void {
  const { now } = world
  const step = round.steps[round.at]
  const start = item.start ?? now
  const run = makeRun(round, step, item.due ?? start)
  const end = Math.max(start + step.estimate, now + OVERRUN)
  Object.assign(run, { start, end })
  // 状态晚到一拍时会有两个都说拿着同一样，只认先来的
  const needs = needsOf(step).filter(need => !lineOf(world, need).length)
  const entry: Entry = { round, step, run, end, needs, got: needs.length }
  for (const need of needs) lineOf(world, need).push(entry)
  occupy(world, entry)
}

/** 已经登记的动作。只知道是什么动作、几点执行，不知道是哪条队列登记的。 */
function seedPower(world: World, { power, now }: LiveState): void {
  if (!power) return
  const end: Minute | null = power.fireAt === null ? null : Math.max(power.fireAt, now)
  const root: Root = { ...loose('manual', now), key: `power/${power.signal}` }
  const powerDelay = end === null ? 1 : end - now
  const run = makePowerRun(
    { root, taskId: null, count: 0, powerDelay },
    power.signal,
    firstLane(world),
    now
  )
  run.key = `power/${power.signal}`
  if (end === null) {
    run.state = 'waiting'
    world.pending = run
    return
  }
  run.state = 'running'
  run.start = now
  run.end = end
  world.countdown = { run, end }
  emit(world, run)
}
