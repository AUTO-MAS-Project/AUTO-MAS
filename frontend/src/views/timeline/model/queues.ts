import type { Clock } from './clock'
import { minuteFromIso } from './configTime'
import { readFileItem, readItem, readLoop, readSlot, readTriggers } from './queueCodec'
import { joinQueues } from './queueParts'
import { QUEUE_INFO } from './queueFields'
import type {
  QueueCycle,
  QueueInfo,
  QueueSource,
  StoredCollection,
  StoredQueue,
} from './queueFields'
import type { Lane, Minute, TimelineItem, TimelinePlan, TimelineQueue, UndrawnItem } from './types'

/**
 * 没放进时间轴的队列：
 * manual 只手动点的；undrawn 到点照样跑，但一块都画不出来；empty 什么都不做。
 */
export interface HiddenQueue {
  queueId: string
  name: string
  reason: 'manual' | 'undrawn' | 'empty'
}

export interface PlanInput extends QueueSource {
  lanes: Lane[]
  clock: Clock
}

const entries = <T>(list: StoredCollection<T> | null | undefined): [string, T][] =>
  (list?.order ?? []).flatMap(({ uid }) => (list!.data[uid] ? [[uid, list!.data[uid]]] : []))

function readItems(queueId: string, stored: StoredQueue) {
  const items: TimelineItem[] = []
  const undrawn: UndrawnItem[] = []
  const prior: string[] = []
  const { IfScriptBeforeTask, ScriptBeforeTask, IfScriptAfterTask, ScriptAfterTask } =
    stored.Info ?? {}
  if (IfScriptBeforeTask && ScriptBeforeTask) {
    items.push(readFileItem(queueId, 'before', ScriptBeforeTask))
  }
  for (const [id, item] of entries(stored.QueueItem)) {
    const info = item.Info ?? {}
    const { lane } = item
    if (lane === null) {
      const saved = { Info: info, Schedule: item.Schedule ?? {}, lane, queueId }
      undrawn.push({ id, prior: [...prior], saved })
    } else items.push(readItem(id, item, lane, queueId))
    prior.unshift(id)
  }
  if (IfScriptAfterTask && ScriptAfterTask) {
    items.push(readFileItem(queueId, 'after', ScriptAfterTask))
  }
  return { items, undrawn }
}

/** 接在哪条后面；那条已经不在了，当成没排时间。 */
function readFollow(
  { FollowQueueId, FollowMinutes }: QueueInfo,
  { data }: PlanInput
): TimelineQueue['follow'] {
  if (!FollowQueueId || !data[FollowQueueId]) return null
  return { queueId: FollowQueueId, minutes: FollowMinutes ?? QUEUE_INFO.FollowMinutes }
}

function readQueue(id: string, stored: StoredQueue, input: PlanInput): TimelineQueue {
  const info = stored.Info ?? {}
  const cycle = stored.Cycle ?? {}
  const triggers = readTriggers(info)
  const power = info.AfterAccomplish ?? 'NoAction'
  return {
    id,
    name: info.Name ?? '',
    paused: triggers.paused,
    slots: entries(stored.TimeSet).map(([slotId, slot]) =>
      readSlot(slotId, slot.Info ?? {}, triggers.time, input.clock)
    ),
    startup: triggers.startup,
    loop: readLoop(info, cycle, input.clock),
    follow: readFollow(info, input),
    power: power === 'NoAction' ? null : power,
    powerDelay: info.AfterAccomplishDelay ?? 1,
    ...readItems(id, stored),
    saved: { uid: id, fromTimeline: stored.fromTimeline, Info: info, Cycle: cycle },
  }
}

function hiddenReason(
  queue: TimelineQueue,
  all: ReadonlyMap<string, TimelineQueue>
): HiddenQueue['reason'] | null {
  const { time, cycle, startup } = readTriggers(queue.saved!.Info)
  if (!time && !cycle && startup === 'Never') {
    const front = queue.follow && all.get(queue.follow.queueId)
    if (!front) return 'manual'
    // 前一条不画，它几点跑也就画不出来
    const reason = hiddenReason(front, all)
    if (reason) return reason
  }
  if (queue.items.length) return null
  if (queue.undrawn!.length) return 'undrawn'
  return queue.power ? null : 'empty'
}

export function planFromQueues(input: PlanInput): { plan: TimelinePlan; hidden: HiddenQueue[] } {
  const stored = input.index.flatMap(({ uid }) =>
    input.data[uid] ? [readQueue(uid, input.data[uid], input)] : []
  )
  const all = new Map(joinQueues(stored).map(queue => [queue.id, queue]))
  const queues: TimelineQueue[] = []
  const hidden: HiddenQueue[] = []
  for (const queue of all.values()) {
    const reason = hiddenReason(queue, all)
    if (reason) hidden.push({ queueId: queue.id, name: queue.name, reason })
    else queues.push(queue)
  }
  return { plan: { lanes: input.lanes, queues }, hidden }
}

const everyQueue = (
  { data }: Pick<QueueSource, 'data'>,
  read: (info: QueueInfo, cycle: QueueCycle) => Minute | null
): Record<string, Minute | null> =>
  Object.fromEntries(
    Object.entries(data).map(([uid, { Info, Cycle }]) => [uid, read(Info ?? {}, Cycle ?? {})])
  )

/** 循环上次受理的时刻，给 LiveState.lastCycle 用。关着的不算：再打开时后端从那一刻重新数。 */
export const lastCycles = (source: Pick<QueueSource, 'data'>, clock: Clock) =>
  everyQueue(source, (info, { LastRunAt }) =>
    info.CycleEnabled && !info.FollowQueueId ? minuteFromIso(LastRunAt, clock) : null
  )

/** 接在后面的，前一条跑完以后后端排好的那一刻，给 LiveState.followDue 用。 */
export const followDues = (source: Pick<QueueSource, 'data'>, clock: Clock) =>
  everyQueue(source, (info, { NextRunAtOverride, NextRunAt }) =>
    info.CycleEnabled && info.FollowQueueId
      ? minuteFromIso(NextRunAtOverride ?? NextRunAt, clock)
      : null
  )
