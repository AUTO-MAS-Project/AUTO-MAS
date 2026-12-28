import {
  addLane,
  dragGroup,
  insertItem,
  insertPower,
  moveItems,
  movePower,
  moveQueueToLane,
  onceDayOf,
  queueOf,
  removeItem,
  removeSlot,
  setLoop,
  setPower,
} from '../model/edit'
import type { DropResult, EditContext, NewItem, Placed } from '../model/edit'
import { isBehind, waysToRun } from '../model/editBase'
import type { DayIndex, Lane, TimelinePlan, TimelineRun } from '../model/types'

/** 拖着的是什么：从左上来的一项、一个动作，或者时间轴上的一块。 */
export type Dragged =
  | { kind: 'item'; item: NewItem }
  | { kind: 'power'; signal: string; name: string }
  | { kind: 'run'; run: TimelineRun; name: string }

/** 哪几项要画成拿在手里的样子；动作没有自己的项，记成 队列/power。 */
export const heldKey = (run: Pick<TimelineRun, 'itemId' | 'queueId'>): string =>
  run.itemId ?? `${run.queueId}/power`

/** 拖着的时候刚好存完，手里那几个 id 已经换了，松手前换成真的。 */
export function withRealIds(
  dragged: Dragged,
  result: DropResult,
  realId: (id: string) => string
): { dragged: Dragged; result: DropResult } {
  const held = dragged.kind === 'run' ? { ...dragged, run: realRun(dragged.run, realId) } : dragged
  if (result.kind === 'power') {
    return { dragged: held, result: { ...result, queueId: realId(result.queueId) } }
  }
  if (result.kind !== 'place' || result.target.kind === 'at') return { dragged: held, result }
  const target = { ...result.target, itemId: realId(result.target.itemId) }
  return { dragged: held, result: { ...result, target } }
}

export const realRun = (run: TimelineRun, realId: (id: string) => string): TimelineRun => ({
  ...run,
  queueId: run.queueId && realId(run.queueId),
  itemId: run.itemId && realId(run.itemId),
  slotId: run.slotId && realId(run.slotId),
})

/**
 * 拿走拖着的那几块以后的安排，落点按它判断：拿预览之后的来算，影子会跟着自己来回跳。
 *
 * 还有别的触发的，只拿走拖着的那一场；整条拿起来，一路接在后面的都跟着走。
 */
export function withoutDragged(
  plan: TimelinePlan,
  dragged: Dragged,
  ctx: EditContext
): TimelinePlan {
  if (dragged.kind !== 'run') return plan
  const { queueId, itemId, slotId, power } = dragged.run
  const queue = plan.queues.find(({ id }) => id === queueId)
  if (!queue) return plan
  if (power !== null && queue.items.length) return setPower(plan, queue.id, null)
  const held = itemId === null ? [] : dragGroup(plan, itemId)
  if (held.length < queue.items.length) {
    return held.reduce((next, id) => removeItem(next, id, ctx), plan)
  }
  return waysToRun(queue) > 1 && slotId !== null
    ? removeSlot(plan, queue.id, slotId)
    : { ...plan, queues: plan.queues.filter(other => !isBehind(plan, other, queue.id)) }
}

export interface DropOptions {
  copy: boolean
  /** 落在还没有的一行上，连这一行一起加上 */
  newLane: Lane | null
}

const powerPlaced = (plan: TimelinePlan, queueId: string | undefined): Placed => ({
  plan,
  itemIds: queueId === undefined ? [] : [`${queueId}/power`],
})

/** 接到只跑一次的队列里去的，跟着只在那天跑；本来就在那条里的不算。 */
export function joinedOnce(
  before: TimelinePlan,
  dragged: Dragged,
  result: DropResult
): { queueId: string; day: DayIndex } | null {
  if (result.kind !== 'place' || result.target.kind === 'at') return null
  const queue = queueOf(before, result.target.itemId)
  if (!queue || (dragged.kind === 'run' && dragged.run.queueId === queue.id)) return null
  const day = onceDayOf(before, queue)
  return day === null ? null : { queueId: queue.id, day }
}

/** 按落点改出新的安排。马上跑、放不了的不归它管，原样交回。 */
export function applyDrop(
  before: TimelinePlan,
  dragged: Dragged,
  result: DropResult,
  { copy, newLane }: DropOptions,
  ctx: EditContext
): Placed {
  const plan = newLane ? addLane(before, newLane) : before
  const last = (next: TimelinePlan) => next.queues.at(-1)?.id
  if (dragged.kind === 'power') {
    if (result.kind === 'power') {
      const next = setPower(plan, result.queueId, dragged.signal)
      return powerPlaced(next, result.queueId)
    }
    if (result.kind !== 'place' || result.target.kind !== 'at') return { plan, itemIds: [] }
    const next = insertPower(plan, dragged, result.target.minute, ctx)
    return powerPlaced(next, last(next))
  }
  if (dragged.kind === 'item') {
    return result.kind === 'place'
      ? insertItem(plan, dragged.item, result.target, ctx)
      : { plan, itemIds: [] }
  }
  const { itemId, queueId, slotId, power, occurrence: from } = dragged.run
  if (queueId === null) return { plan, itemIds: [] }
  if (power !== null) {
    const options = { slotId, from, name: dragged.name }
    if (result.kind === 'power') {
      const target = { kind: 'queue', queueId: result.queueId } as const
      return powerPlaced(movePower(plan, queueId, target, options, ctx), result.queueId)
    }
    if (result.kind !== 'place' || result.target.kind !== 'at') return { plan, itemIds: [] }
    const target = { kind: 'at', minute: result.target.minute } as const
    const next = movePower(plan, queueId, target, options, ctx)
    const alone = next.queues.length === plan.queues.length
    return powerPlaced(next, alone ? queueId : last(next))
  }
  if (itemId === null) return { plan, itemIds: [] }
  const held = copy ? [itemId] : dragGroup(plan, itemId)
  if (result.kind === 'lane') {
    return { plan: moveQueueToLane(plan, queueId, result.lane), itemIds: held }
  }
  if (result.kind === 'next') {
    return { plan: setLoop(plan, queueId, { next: result.next }, ctx), itemIds: held }
  }
  if (result.kind !== 'place') return { plan, itemIds: [] }
  return moveItems(plan, held, result.target, { copy, slotId, from }, ctx)
}
