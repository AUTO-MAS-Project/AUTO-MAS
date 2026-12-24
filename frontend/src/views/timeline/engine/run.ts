import type { Minute, TimelineRun } from '../model/types'
import { EPS } from './world'
import type { Blocker, Round, Step } from './world'

/**
 * 同一轮里的几块都一样。受理时刻只取到分钟：计划写的是整分，后端每秒扫一次，真受理会晚几秒。
 *
 * 三种触发各自受理，同一刻都到就是几轮，要分得开。
 */
export function roundKey({
  taskId,
  queueId,
  trigger,
  occurrence,
}: Pick<TimelineRun, 'taskId' | 'queueId' | 'trigger' | 'occurrence'>): string {
  if (taskId !== null && (trigger === 'manual' || queueId === null)) return taskId
  return `${queueId}@${Math.floor(occurrence + EPS)}/${trigger}`
}

/** 同一次运行从计划到跑完都用同一个 key，跑过的记录也按它算。 */
export const runKey = ({
  round,
  itemId,
  power,
  index,
}: Pick<TimelineRun, 'round' | 'itemId' | 'power' | 'index'>): string =>
  `${round}/${power === null ? (itemId ?? index) : 'power'}`

export function makeRun(round: Round, step: Step, due: Minute): TimelineRun {
  const { root, offset } = round
  const index = offset + step.position
  const run: TimelineRun = {
    key: '',
    round: root.key,
    taskId: round.taskId,
    waitingId: root.waitingId,
    recordId: null,
    recorded: false,
    queueId: root.queueId,
    itemId: step.itemId,
    scriptId: step.scriptId,
    file: step.file,
    power: null,
    lane: step.lane,
    users: step.users,
    ...(step.accounts && { accounts: step.accounts }),
    trigger: root.trigger,
    slotId: root.slotId,
    occurrence: root.occurrence,
    planned: root.planned,
    index,
    count: round.count,
    due,
    start: null,
    end: null,
    estimate: step.estimate,
    state: step.state,
    blockedBy: null,
    loopFrom: index === 0 ? round.loopFrom : null,
    followFrom: index === 0 ? round.followFrom : null,
  }
  run.key = runKey(run)
  return run
}

/** 完成后的动作排在一轮的最后。 */
export function makePowerRun(
  { root, taskId, count, powerDelay }: Pick<Round, 'root' | 'taskId' | 'count' | 'powerDelay'>,
  signal: string,
  lane: string,
  due: Minute
): TimelineRun {
  const run: TimelineRun = {
    key: '',
    round: root.key,
    taskId,
    waitingId: root.waitingId,
    recordId: null,
    recorded: false,
    queueId: root.queueId,
    itemId: null,
    scriptId: null,
    file: null,
    power: signal,
    lane,
    users: [],
    trigger: root.trigger,
    slotId: root.slotId,
    occurrence: root.occurrence,
    index: count,
    count,
    due,
    start: null,
    end: null,
    estimate: powerDelay,
    state: taskId === null ? 'plan' : 'next',
    blockedBy: null,
    loopFrom: null,
    followFrom: null,
  }
  run.key = runKey(run)
  return run
}

/** 这次不跑，不占时间。 */
export function skip(run: TimelineRun, at: Minute, by: TimelineRun['blockedBy'] = null): void {
  run.state = 'skipped'
  run.start = run.end = at
  run.blockedBy = by
}

export const blockerOf = ({ scriptId, file, lane }: Blocker): Blocker => ({ scriptId, file, lane })
