import { roundKey, runKey } from '../engine/run'
import { partSeats, type PartSeat } from './queueParts'
import type { LiveTask, LiveWaiting, Minute, RoundInfo, TimelinePlan, TimelineRun } from './types'

/** 前一段收尾到后一段受理，后端每秒看一次，留足余量（分钟）。 */
const SLACK = 0.1

/** 一段在后端是一个任务。 */
interface PartTask {
  round: RoundInfo
  offset: number
  size: number
  /** 还在跑的为 null */
  end: Minute | null
  stopped: boolean
}

interface Input {
  past: readonly TimelineRun[]
  live: readonly LiveTask[]
  waiting: readonly LiveWaiting[]
  plan: TimelinePlan
  /** 刚跑完、下一段可能还没排进来的任务 */
  isFresh(taskId: string): boolean
}

interface Output {
  past: readonly TimelineRun[]
  live: readonly LiveTask[]
  waiting: readonly LiveWaiting[]
}

/**
 * 夹着脚本文件的一串，在后端是几条队列、几个任务，画面上是一条、一轮：后面几段跟着第一段算。
 *
 * 记录、在跑的、在排队的各自只说得出自己是哪一段，靠先后接起来：紧接着的都是前一段一跑完就受理。
 */
export function joinRounds({ past, live, waiting, plan, isFresh }: Input): Output {
  const seats = partSeats(plan)
  if (!seats.size) return { past, live, waiting }

  const inside = (id: string | null): id is string => id !== null && seats.has(id)
  const tasks = new Map<string, TimelineRun[]>()
  for (const run of past) {
    if (run.taskId === null || !inside(run.queueId)) continue
    const own = tasks.get(run.taskId)
    if (own) own.push(run)
    else tasks.set(run.taskId, [run])
  }
  const running = new Map(live.map(task => [task.taskId, task]))

  const done = new Map<string, PartTask[]>()
  const known = new Map<string, PartTask>()
  /** 前一段里，在这一刻之前最近跑完的那次 */
  const frontOf = ({ before }: PartSeat, at: Minute): PartTask | undefined =>
    done
      .get(before ?? '')
      ?.filter(({ end }) => end !== null && end <= at + SLACK)
      .at(-1)
  const after = ({ round, offset, size }: PartTask) => ({ round, offset: offset + size })

  const begun = [
    ...[...tasks].map(([taskId, [run]]) => ({
      taskId,
      partId: run.queueId!,
      accepted: run.occurrence,
      planned: run.planned,
      trigger: run.trigger,
    })),
    ...live.flatMap(({ taskId, partId, accepted, trigger, round: { planned } }) =>
      inside(partId) && !tasks.has(taskId) ? [{ taskId, partId, accepted, planned, trigger }] : []
    ),
  ].sort((a, b) => a.accepted - b.accepted)
  for (const { taskId, partId, accepted, planned, trigger } of begun) {
    // 只有紧接着跑起来的才跟着前一段；手动从中间跑的自己起头
    const front = trigger === 'timed' ? frontOf(seats.get(partId)!, accepted) : undefined
    const task = running.get(taskId)
    const runs = tasks.get(taskId) ?? []
    const info = { taskId, queueId: seats.get(partId)!.queue.id, trigger, occurrence: accepted }
    const own = { key: roundKey(info), trigger, slotId: null, occurrence: accepted, planned }
    const part: PartTask = {
      ...(front ? after(front) : { round: own, offset: 0 }),
      size: task?.items.length ?? runs.length,
      end: task ? null : Math.max(...runs.map(({ end, due }) => end ?? due)),
      stopped: runs.some(run => run.state === 'stopped'),
    }
    known.set(taskId, part)
    done.set(partId, [...(done.get(partId) ?? []), part])
  }

  const joined = past.map(run => {
    const part = run.taskId === null ? undefined : known.get(run.taskId)
    if (!part) return run
    const { id: queueId } = seats.get(run.queueId!)!.queue
    const { key, ...round } = part.round
    const index = part.offset + run.index
    const count = part.offset + part.size
    const next = { ...run, ...round, round: key, queueId, index, count }
    return { ...next, key: runKey(next) }
  })

  const queued = waiting.map(one => {
    if (one.kind !== 'follow' || !inside(one.partId)) return one
    const front = frontOf(seats.get(one.partId)!, one.planned)
    return front ? { ...one, after: after(front) } : one
  })
  // 前一段刚跑完，后端一两秒以后才说下一段排进来了；先照着排上，不然那几块会闪没一下
  for (const [taskId, part] of known) {
    const { round, end, stopped } = part
    const partId = seatOf(taskId)?.next
    if (!partId || end === null || stopped || !isFresh(taskId)) continue
    const begunNext = done.get(partId)?.some(other => other.round === round)
    if (begunNext || queued.some(one => one.partId === partId && one.kind !== 'manual')) continue
    const items = null
    queued.push({ id: null, kind: 'follow', partId, items, planned: end, after: after(part) })
  }

  function seatOf(taskId: string): PartSeat | undefined {
    return seats.get(tasks.get(taskId)?.[0].queueId ?? '')
  }

  return {
    past: joined,
    live: live.map(task => {
      const part = known.get(task.taskId)
      if (!part) return task
      const { queue, rest } = seats.get(task.partId!)!
      const { round, offset } = part
      const count = offset + part.size + rest
      return { ...task, queueId: queue.id, name: queue.name, round, offset, count }
    }),
    waiting: queued,
  }
}
