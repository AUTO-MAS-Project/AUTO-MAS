import { dayOf } from '../model/clock'
import type { Minute } from '../model/types'
import { accept, acceptWaiting, makeRound, newRoot, skipCycle, type Start } from './rounds'
import { blockerOf, makeRun } from './run'
import { EPS, emit } from './world'
import type { QueueState, Round, Step, Waiting, World } from './world'

/**
 * 前台和会话没有锁，要开的时候上面还有没跑完的，后端让整条先等着，跑完马上开（app/core/timeline/run_wait.py）。
 * 管定时、循环、紧接在别的后面的，和手动点的；启动时触发的照样一起跑。
 */

export const isDesk = (lane: string): boolean => !lane.startsWith('emu:') && !lane.startsWith('bg:')

const takesDesk = ({ scriptId, lane, days }: Step, weekday: number): boolean =>
  scriptId !== null && isDesk(lane) && (!days || days[weekday])

/** 这一条这天有哪几项要用桌面。 */
function desksOf({ queue, steps }: Pick<Waiting, 'queue' | 'steps'>, weekday: number): Step[] {
  const pick = (from: Step[]) => from.filter(step => takesDesk(step, weekday))
  if (steps || !queue) return pick(steps ?? [])
  return (queue.desks[weekday] ??= pick(queue.steps))
}

/** 紧接在后面的那一串要用的，先替它们占着，别的插不进中间。 */
function behindOf(queue: QueueState, weekday: number): Step[] {
  if (queue.behind[weekday]) return queue.behind[weekday]
  const chain = new Set(queue.glued)
  for (const next of chain) for (const other of next.glued) chain.add(other)
  chain.delete(queue)
  return (queue.behind[weekday] = [...chain].flatMap(next =>
    desksOf({ queue: next, steps: null }, weekday)
  ))
}

function hold({ desks }: World, step: Step): void {
  const held = desks.get(step.lane)
  if (held) held.push(step)
  else desks.set(step.lane, [step])
}

function letGo({ desks }: World, step: Step): void {
  const held = desks.get(step.lane)!
  held.splice(held.indexOf(step), 1)
}

/** 受理了就把后面几项要用的桌面都占上，没轮到的也算。 */
export function takeDesks(world: World, round: Round): void {
  const { queue, weekday } = round
  round.desks = round.steps.map(step => (takesDesk(step, weekday) ? step : null))
  round.behind = queue?.glued.length ? behindOf(queue, weekday) : []
  for (const step of [...round.desks, ...round.behind]) if (step) hold(world, step)
}

/** 轮到第 until 项了，前面几项才算收拾完；运行后脚本不算一项，跑着它的时候最后一个桌面还占着。 */
export function freeDesks(world: World, round: Round, until: number): void {
  for (let i = 0; i < until; i++) {
    const step = round.desks[i]
    if (!step) continue
    round.desks[i] = null
    letGo(world, step)
  }
}

/** 整条跑完了，替后面那一串占着的也放开，它们马上就排进来。 */
export function freeAll(world: World, round: Round): void {
  freeDesks(world, round, round.steps.length)
  for (const step of round.behind.splice(0)) letGo(world, step)
}

const weekdayAt = ({ options }: World, at: Minute) => options.weekdayOf(dayOf(at + EPS))

/** 一串开了头就一口气跑完，后面几条总排在最前；其余的按原定时刻，先到先开。 */
export function enqueue({ waiting }: World, one: Waiting): void {
  const goesFirst = (other: Waiting) =>
    (other.kind === 'follow') === (one.kind === 'follow')
      ? other.planned <= one.planned
      : other.kind === 'follow'
  let at = waiting.length
  while (at > 0 && !goesFirst(waiting[at - 1])) at--
  waiting.splice(at, 0, one)
}

/** 这条队列自己是不是已经在排着；手动点的另算。 */
export const isWaiting = ({ waiting }: World, queue: QueueState): boolean =>
  waiting.some(one => one.queue === queue && one.kind !== 'manual')

export interface Due extends Start {
  queue: QueueState
}

/** 同一刻到点的：桌面空着就受理，有人用、几条撞在一起的先排上，再一个一个开。 */
export function acceptDues(world: World, dues: Due[], at: Minute): void {
  const weekday = weekdayAt(world, at)
  const wanted = new Map<string, number>()
  const want = (one: Pick<Waiting, 'queue' | 'steps'>) => {
    for (const lane of new Set(desksOf(one, weekday).map(step => step.lane))) {
      wanted.set(lane, (wanted.get(lane) ?? 0) + 1)
    }
  }
  world.waiting.forEach(want)
  for (const queue of new Set(dues.map(due => due.queue))) want({ queue, steps: null })
  const clashing = dues.map(({ queue }) =>
    desksOf({ queue, steps: null }, weekday).some(
      ({ lane }) => world.desks.get(lane)?.length || wanted.get(lane)! > 1
    )
  )
  const timed = new Set(dues.flatMap(({ queue, trigger }) => (trigger === 'timed' ? queue : [])))
  dues.forEach((due, i) => {
    const { queue, trigger } = due
    const cycle = trigger === 'cycle'
    // 定时和循环一起到点、排着的时候又到点，都并成一次
    if (isWaiting(world, queue) || (cycle && timed.has(queue))) {
      if (cycle) skipCycle(world, queue, at)
    } else if (clashing[i]) {
      const kind = cycle ? 'cycle' : 'timed'
      const root = newRoot(queue, due, at)
      const rest = { steps: null, offset: 0, by: null, live: false }
      enqueue(world, { kind, root, queue, planned: at, ...rest })
      if (cycle) world.loopDue[queue.index] = Infinity
    } else accept(world, queue, due, at)
  })
}

/** 桌面空出来了，照先后开；先到的没开，后面的不能插到它前头。 */
export function releaseWaiting(world: World, at: Minute): void {
  const weekday = weekdayAt(world, at)
  let ahead = new Map<string, Step>()
  for (let i = 0; i < world.waiting.length;) {
    const one = world.waiting[i]
    const steps = desksOf(one, weekday)
    const holders = steps.flatMap(({ lane }) => world.desks.get(lane)?.[0] ?? ahead.get(lane) ?? [])
    if (holders.length) {
      one.by = blockerOf(holders[0])
      for (const step of steps) if (!ahead.has(step.lane)) ahead.set(step.lane, step)
      i++
      continue
    }
    world.waiting.splice(i, 1)
    acceptWaiting(world, one, at)
    // 这天一项都不跑的马上就完了，紧接着它的已经排到最前面
    i = 0
    ahead = new Map()
  }
}

/** 推到头还在排的，画出来但没有开始时刻。 */
export function emitWaiting(world: World): void {
  const weekday = weekdayAt(world, world.now)
  for (const { root, queue, steps, offset, planned, by, live } of world.waiting) {
    const round = makeRound(world, root, planned, { queue, steps, offset })
    round.queued = { by, live }
    for (const step of round.steps) {
      if (step.days && !step.days[weekday]) continue
      emit(world, firstQueued(round, makeRun(round, step, planned)))
    }
  }
}

/** 在谁后面排着，写在这一轮的第一块上。 */
export function firstQueued(round: Round, run: ReturnType<typeof makeRun>) {
  if (round.queued) {
    run.blockedBy = round.queued.by
    if (round.queued.live) run.state = 'waiting'
    round.queued = null
  }
  return run
}
