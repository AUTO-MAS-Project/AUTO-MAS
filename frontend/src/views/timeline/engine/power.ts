import { dayOf } from '../model/clock'
import type { Minute, TimelineRun } from '../model/types'
import { accept } from './rounds'
import { blockerOf, makePowerRun, skip } from './run'
import { EPS, emit } from './world'
import type { Round, World } from './world'

/** 定时唤醒提前几分钟叫醒电脑。 */
const WAKE_AHEAD = 5

/** 执行以后要等人开机、重新登录的。 */
const NEEDS_USER = new Set(['Shutdown', 'ShutdownForce', 'Logoff'])
/** 执行以后自己马上回来的。 */
const COMES_BACK = new Set(['Reboot', 'RestartSelf'])

/** 登记完成后的动作；已经有一个在等，先完成的算数，这次不做。 */
export function registerPower(world: World, round: Round, at: Minute): void {
  if (round.power === null) return
  const run = makePowerRun(round, round.power, powerLane(world, round), at)
  const first = world.pending ?? world.countdown?.run
  if (first) {
    skip(run, at, { ...world.pendingBy, lane: first.lane })
    emit(world, run)
    return
  }
  world.pending = run
  const last = round.steps.at(-1)
  world.pendingBy = { scriptId: last?.scriptId ?? null, file: last?.file ?? null }
}

/** 画在最后一项那一行；没有项的、那一行已经移除的放第一行。 */
function powerLane(world: World, round: Round): string {
  const lane = round.steps.at(-1)?.lane
  if (lane !== undefined && (round.taskId !== null || world.shown.has(lane))) return lane
  return firstLane(world)
}

export function firstLane(world: World): string {
  for (const id of world.shown) return id
  return ''
}

/** 有跑完的就看一眼：别的都跑完了就倒计时，还有就等下一轮跑完再看；排着队的先开，不算跑完。 */
export function startCountdown(world: World, at: Minute): void {
  const run = world.pending
  const { ended } = world
  world.ended = false
  if (!ended || !run || world.countdown || world.busy) return
  if (at > run.due + EPS && world.last) run.blockedBy = blockerOf(world.last.step)
  run.start = at
  run.end = at + run.estimate
  world.pending = null
  world.countdown = { run, end: run.end }
  emit(world, run)
}

/** 倒计时走完：睡下，或者重新起来。 */
export function firePower(world: World, run: TimelineRun, at: Minute): void {
  world.countdown = null
  const signal = run.power ?? ''
  if (COMES_BACK.has(signal)) {
    startUp(world, at)
    return
  }
  const manual = NEEDS_USER.has(signal) || !world.options.wakeEnabled
  const until = manual ? Infinity : nextWake(world, at)
  world.asleepUntil = until
  world.gaps.push({ from: at, until: until === Infinity ? null : until })
}

/** 睡着以后只有定时能叫醒，循环不能；系统按每周几登记，只跑一次的进了 7 天内才登记得上。 */
function nextWake(world: World, at: Minute): Minute {
  const today = dayOf(at + EPS)
  for (let i = world.slotAt; i < world.slots.length; i++) {
    const { at: due, dated } = world.slots[i]
    if (due <= at + WAKE_AHEAD + EPS || (dated && dayOf(due) - today >= 7)) continue
    return due - WAKE_AHEAD
  }
  return Infinity
}

/** 软件重新起来：设了「启动时」的各交一次。 */
function startUp(world: World, at: Minute): void {
  const today = dayOf(at + EPS)
  for (const queue of world.queues) {
    if (queue.startup === 'Never') continue
    if (queue.startup === 'DailyFirst' && queue.lastStartup === today) continue
    queue.lastStartup = today
    accept(world, queue, { trigger: 'startup', slotId: null }, at)
  }
}
