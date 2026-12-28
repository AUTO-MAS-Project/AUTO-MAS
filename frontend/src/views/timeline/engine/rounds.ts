import { dayOf } from '../model/clock'
import type { Minute } from '../model/types'
import { enqueue, firstQueued, freeAll, freeDesks, isWaiting, takeDesks } from './desks'
import { popEnd, pushEnd } from './heap'
import { registerPower } from './power'
import { blockerOf, makeRun, roundKey, skip } from './run'
import { EPS, emit } from './world'
import type { Entry, QueueState, Root, Round, Step, Waiting, World } from './world'

/** 循环最多推这么多轮，一条和全部各有上限，再往后的不画：间隔 1 分钟的推两周有两万轮。 */
export const MAX_ROUNDS = 600
export const MAX_LOOPS = 12_000

const hasRoom = (world: World, queue: QueueState) =>
  queue.rounds < MAX_ROUNDS && world.loops < MAX_LOOPS

/** 循环下一次什么时候到点，和上一轮跑没跑完没有关系。 */
export function scheduleLoop(world: World, queue: QueueState): void {
  world.loopDue[queue.index] =
    queue.every > 0 && hasRoom(world, queue)
      ? (queue.next ?? Math.floor(queue.base + queue.every + EPS))
      : Infinity
}

/** 循环到点了、和别的并成一次：这一次不跑，从现在重新数；接在别人后面的等前一条再跑完。 */
export function skipCycle(world: World, queue: QueueState, at: Minute): void {
  queue.next = null
  queue.base = at
  queue.followFrom = null
  scheduleLoop(world, queue)
}

export type Start = Pick<Root, 'trigger' | 'slotId'>

/** 从这条队列开头的一轮；occurrence 是原定时刻，排过队的比受理早。 */
export function newRoot(queue: QueueState, { trigger, slotId }: Start, occurrence: Minute): Root {
  const info = { queueId: queue.drawnAs, trigger, slotId, occurrence }
  return {
    ...info,
    key: roundKey({ ...info, taskId: null }),
    queue,
    waitingId: null,
    parts: 1,
  }
}

const isLoop = (root: Root, queue: QueueState | null): queue is QueueState =>
  queue !== null && root.queue === queue && root.trigger === 'cycle'

/** 受理时把清单抄下来。 */
export function makeRound(
  { options }: World,
  root: Root,
  at: Minute,
  { queue, steps, offset }: Pick<Waiting, 'queue' | 'steps' | 'offset'>
): Round {
  const list = steps ?? queue?.steps ?? []
  const looped = isLoop(root, queue)
  return {
    root,
    queue,
    partId: queue?.id ?? null,
    taskId: null,
    weekday: options.weekdayOf(dayOf(at + EPS)),
    steps: list,
    offset,
    size: list.length,
    count: offset + list.length + (queue?.rest ?? 0),
    power: queue?.power ?? null,
    powerDelay: queue?.powerDelay ?? 1,
    loopFrom: looped && queue.every && !queue.looping ? queue.lastEnd : null,
    followFrom: looped ? queue.followFrom : null,
    cancelled: false,
    queued: null,
    at: -1,
    desks: [],
    behind: [],
  }
}

/** 到点马上受理：清单从这一刻起固定。 */
export function accept(world: World, queue: QueueState, start: Start, at: Minute): void {
  const root = newRoot(queue, start, at)
  begin(world, makeRound(world, root, at, { queue, steps: null, offset: 0 }), at, at)
}

/** 排着的轮到了，这时才受理。 */
export function acceptWaiting(world: World, one: Waiting, at: Minute): void {
  const round = makeRound(world, one.root, at, one)
  round.queued = one
  begin(world, round, at, one.planned)
}

function begin(world: World, round: Round, at: Minute, due: Minute): void {
  const { queue, root } = round
  if (isLoop(root, queue)) {
    queue.next = null
    queue.base = at
    queue.followFrom = null
    queue.rounds++
    world.loops++
    scheduleLoop(world, queue)
  }
  open(world, round)
  forward(world, round, at, due)
}

export function open(world: World, round: Round): void {
  world.busy++
  takeDesks(world, round)
  const { queue, root } = round
  if (root.queue && root.trigger === 'cycle') root.queue.looping++
  if (!queue) return
  queue.active++
  const head = headOf(world, queue)
  if (head.fromFinish && !head.pinned) world.loopDue[head.index] = Infinity
}

function close(world: World, round: Round, at: Minute): void {
  world.busy--
  freeAll(world, round)
  const { root, queue } = round
  if (root.queue) {
    if (root.trigger === 'cycle') root.queue.looping--
    if (root.trigger === 'cycle' || root.queue.fromFinish) root.queue.lastEnd = at
  }
  const followers = round.cancelled ? [] : (world.followers.get(round.partId ?? '') ?? [])
  if (queue) {
    queue.active--
    // 后面还紧接着别的，等整串跑完再数
    if (followers.every(next => next.follow!.minutes))
      countFromFinish(world, headOf(world, queue), at)
  }
  if (round.cancelled) return
  world.ended = true
  registerPower(world, round, at)
  for (const next of followers) {
    if (next.follow!.minutes) follow(world, next, at)
    else glue(world, next, round, at)
  }
}

/** 紧接着的一串里头一条；自己就是头的交回自己。 */
export function headOf(world: World, queue: QueueState): QueueState {
  const seen = new Set([queue])
  for (;;) {
    const { follow } = queue
    const ahead = follow && !follow.minutes && world.queues.find(one => one.id === follow.queueId)
    if (!ahead || seen.has(ahead)) return queue
    seen.add(ahead)
    queue = ahead
  }
}

/** 从跑完算起的，这条队列怎么跑起来的都算；都跑完了才数，跑着的时候一直往后推。 */
function countFromFinish(world: World, queue: QueueState, at: Minute): void {
  if (!queue.fromFinish || queue.active) return
  if (!queue.pinned) queue.next = at + queue.every
  queue.pinned = false
  scheduleLoop(world, queue)
}

/** 前一条跑完了，把这一条排到几分钟后（app/core/timeline/run_follow.py）；原来排着还没跑的那次作废。 */
function follow(world: World, queue: QueueState, at: Minute): void {
  if (!hasRoom(world, queue)) return
  queue.followFrom = at
  world.loopDue[queue.index] = at + queue.follow!.minutes
  // 后面还有一条，隔着的这几分钟里不先关机，等它也跑完再说
  world.ended = false
  world.waiting = world.waiting.filter(one => one.queue !== queue || one.kind !== 'cycle')
}

/** 紧接着的，马上排到最前面；它要是已经排着，就不再排一次。同一条画的算同一轮。 */
function glue(world: World, queue: QueueState, front: Round, at: Minute): void {
  const parts = front.root.parts + 1
  if (parts > world.queues.length || isWaiting(world, queue)) return
  const same = queue.drawnAs === front.root.queueId
  const root = same ? front.root : newRoot(queue, { trigger: 'timed', slotId: null }, at)
  root.parts = parts
  const offset = same ? front.offset + front.size : 0
  const rest = { steps: null, by: null, live: false }
  enqueue(world, { kind: 'follow', root, queue, offset, planned: at, ...rest })
}

/** 轮到清单里的下一项，中间不隔时间；没有了这一轮就结束。 */
export function forward(world: World, round: Round, at: Minute, due: Minute = at): void {
  while (++round.at < round.steps.length) {
    if (round.steps[round.at].file === null) freeDesks(world, round, round.at)
    if (enter(world, round, due, at)) return
  }
  close(world, round, at)
}
/** 去等它要的那几样；这天不跑的跳过，交回 false。星期按受理那一刻算。 */
export function enter(world: World, round: Round, due: Minute, at: Minute): boolean {
  const step = round.steps[round.at]
  const run = makeRun(round, step, due)
  if (step.days && !step.days[round.weekday]) {
    skip(run, at)
    emit(world, run)
    return false
  }
  const entry = { round, step, run: firstQueued(round, run), end: Infinity, needs: needsOf(step) }
  advance(world, { ...entry, got: 0 }, at)
  return true
}

/** 没开「允许并行托管」的共用一个名额（app/core/game_manager.py 的 subscribe）。 */
const TURN = 'turn'

/**
 * 同一个托管同一刻只能跑一份，没开并行的一个个来，同一台模拟器只给一个用；
 * 后端也是照这个先后拿。前台、会话、后台自己没有锁，脚本文件什么都不用等。
 */
export function needsOf({ scriptId, lane, takesTurns }: Step): string[] {
  if (scriptId === null) return []
  return [
    `script:${scriptId}`,
    ...(takesTurns ? [TURN] : []),
    ...(lane.startsWith('emu:') ? [lane] : []),
  ]
}

export function lineOf(world: World, need: string): Entry[] {
  let line = world.lines.get(need)
  if (!line) world.lines.set(need, (line = []))
  return line
}

/** 一样样拿，拿不到就排在后面；拿齐了马上开跑。 */
function advance(world: World, entry: Entry, at: Minute): void {
  for (; entry.got < entry.needs.length; entry.got++) {
    const line = lineOf(world, entry.needs[entry.got])
    if (line[0] !== entry && line.push(entry) > 1) return
  }
  entry.run.start = at
  entry.run.end = entry.end = at + entry.step.estimate
  occupy(world, entry)
}

/** 开跑。 */
export function occupy(world: World, entry: Entry): void {
  pushEnd(world.running, entry)
  emit(world, entry.run)
}

/** 放手，后面等着的先来先得。 */
function release(world: World, entry: Entry, at: Minute): void {
  for (let i = entry.needs.length - 1; i >= 0; i--) {
    const line = lineOf(world, entry.needs[i])
    line.shift()
    const next = line[0]
    if (!next) continue
    if (at > next.run.due + EPS) next.run.blockedBy = blockerOf(entry.step)
    advance(world, next, at)
  }
}

/** 收掉到这一刻跑完的，轮到它们的下一项。 */
export function finishDue(world: World, at: Minute): void {
  while (world.running.length && world.running[0].end <= at + EPS) {
    const entry = popEnd(world.running)
    world.last = entry
    release(world, entry, at)
    forward(world, entry.round, at)
  }
}
