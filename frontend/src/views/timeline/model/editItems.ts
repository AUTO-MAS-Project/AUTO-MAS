import { DAY, dayOf, minuteOfDay } from './clock'
import {
  addQueue,
  clamp,
  copyItem,
  detachSlot,
  dropQueue,
  everyDay,
  isBehind,
  isScheduled,
  itemOf,
  moveDays,
  newQueue,
  newSlot,
  queueById,
  queueOf,
  refollow,
  slotAt,
  updateQueue,
  waysToRun,
  withItems,
} from './editBase'
import type { EditContext, Naming, Placed } from './editBase'
import { updateItem } from './editFields'
import { FILE_LANE, isFile, leadOf } from './fileQueue'
import type { Minute, TimelineItem, TimelinePlan, TimelineQueue, TimelineSlot } from './types'

/** 落点。at 的 minute 是基准日起的分钟数；gap 是跑完隔几分钟，不给就紧跟着。 */
export type DropTarget =
  | { kind: 'at'; lane: string; minute: Minute }
  | { kind: 'after'; itemId: string; gap?: number }
  | { kind: 'before'; itemId: string }

type AtTarget = Extract<DropTarget, { kind: 'at' }>
type JoinTarget = Exclude<DropTarget, AtTarget>

export interface NewItem {
  scriptId: string | null
  file: string | null
  users?: string[] | null
}

export interface MoveOptions {
  /** 复制一份，原来的不动 */
  copy?: boolean
  /** 拖的是哪个定时的那一场；有好几个时间的，换行、接到别人后面都只带走这一场 */
  slotId?: string | null
  /** 拖的那一场原来几点到点：挪到另一天的，只在某几天跑的星期一起挪；不给就不挪 */
  from?: Minute
}

/** 拿在手里的几块，带不带完成后的动作看最后一块在不在里面 */
type Block = Pick<TimelineQueue, 'items' | 'power' | 'powerDelay'>

const idsOf = (items: readonly TimelineItem[]) => items.map(item => item.id)

/** 拖这一块时一起走的：主角带着整条，别的只走自己。复制总是只复制自己。 */
export function dragGroup(plan: TimelinePlan, itemId: string): string[] {
  const items = queueOf(plan, itemId)?.items ?? []
  return leadOf(items)?.id === itemId ? idsOf(items) : [itemId]
}

/** 这一块和排在它后面的，在设置里改「接在后面 / 到点」时一起走。 */
export function tailGroup(plan: TimelinePlan, itemId: string): string[] {
  const ids = idsOf(queueOf(plan, itemId)?.items ?? [])
  return ids.slice(ids.indexOf(itemId))
}

/** 它前面那一块：同一条队列里的，或者它接着的那条的最后一块。 */
export function previousItem(plan: TimelinePlan, itemId: string): TimelineItem | null {
  const queue = queueOf(plan, itemId)
  if (!queue) return null
  const at = queue.items.findIndex(item => item.id === itemId)
  if (at > 0) return queue.items[at - 1]
  return (queue.follow && queueById(plan, queue.follow.queueId)?.items.at(-1)) ?? null
}

/** 和前面那一块隔几分钟；前面没有的为 null。 */
export function gapOf(plan: TimelinePlan, itemId: string): number | null {
  const queue = queueOf(plan, itemId)
  if (!queue) return null
  return queue.items[0].id === itemId ? (queue.follow?.minutes ?? null) : 0
}

/**
 * 设置里「接在后面」能选谁：同一行上别的块，脚本文件不占行，接谁、被谁接都行。
 *
 * 自己和跟着自己的不算；原来就跨行接着的那一块留着。
 */
export function joinTargets(plan: TimelinePlan, itemId: string): TimelineItem[] {
  const item = itemOf(plan, itemId)
  if (!item) return []
  const own = tailGroup(plan, itemId)
  const before = previousItem(plan, itemId)
  const near = (other: TimelineItem) =>
    isFile(item) || isFile(other) || other.lane === item.lane || other === before
  return plan.queues
    .flatMap(queue => queue.items)
    .filter(other => !own.includes(other.id) && near(other))
}

/** 和主角同一行的一起换行；旧队列里在别的行的留在原处，脚本文件没有别的行可去。 */
function onLane(items: TimelineItem[], lane: string): TimelineItem[] {
  const from = leadOf(items)?.lane
  if (from === lane || items.every(isFile)) return items
  return items.map(item => (item.lane === from && !isFile(item) ? { ...item, lane } : item))
}

/** 接在谁旁边就换到谁那一行；脚本文件那一行只有后台的能去，别的留在自己那一行。 */
function laneBeside(items: TimelineItem[], beside: TimelineItem): string {
  const own = leadOf(items)?.lane
  return own && isFile(beside) && !own.startsWith('bg:') ? own : beside.lane
}

/** 拿出几块：剩下的接着用原来的触发；最后一块带着完成后的动作走；拿空了队列就没了。 */
function takeOut(
  plan: TimelinePlan,
  queue: TimelineQueue,
  itemIds: readonly string[],
  ctx: Naming
): { plan: TimelinePlan; block: Block } {
  const items = queue.items.filter(item => itemIds.includes(item.id))
  const left = queue.items.filter(item => !itemIds.includes(item.id))
  // 只拿走运行后脚本的，动作还是这条的
  const last = !left.length || (items.at(-1) === queue.items.at(-1) && !items.every(isFile))
  const power = last ? queue.power : null
  return {
    plan: left.length
      ? updateQueue(plan, queue.id, old =>
          withItems({ ...old, power: last ? null : old.power }, left, ctx)
        )
      : dropQueue(plan, queue.id),
    block: { items, power, powerDelay: queue.powerDelay },
  }
}

/**
 * 整条要接到 itemId 那条里去了：接在它后面的改接到那条后面，隔的分钟不变。
 * 落点本来就在它后面的除外，那样会接成一圈，由后面的接着它的触发。
 */
function bringFollowers(plan: TimelinePlan, queueId: string, itemId: string): TimelinePlan {
  const to = queueOf(plan, itemId)
  return !to || isBehind(plan, to, queueId) ? plan : refollow(plan, queueId, to.id)
}

/** 从中间断开：后一半自成一条，等前一半跑完隔几分钟再跑；动作、接在后面的都跟着后一半。 */
function split(
  plan: TimelinePlan,
  queue: TimelineQueue,
  [front, back]: [TimelineItem[], TimelineItem[]],
  minutes: number,
  ctx: Naming
): Placed {
  const { id: queueId, paused, power, powerDelay } = queue
  const lead = leadOf(back)
  const follow = { queueId, minutes: clamp(minutes, 1, DAY) }
  const name = lead ? ctx.nameOf(lead) : ''
  const own = newQueue({ name, items: back, paused, power, powerDelay, follow }, ctx)
  const rest = updateQueue(refollow(plan, queueId, own.id), queueId, old =>
    withItems({ ...old, power: null }, front, ctx)
  )
  return { plan: addQueue(rest, own), itemIds: idsOf(own.items) }
}

/**
 * 接进别的队列，后面的顺着往后排；要接的那一块没了、就在自己手里的，原样交回。
 * 动作始终在整条最后；两边都有的，留刚放下的那个。
 */
function join(plan: TimelinePlan, block: Block, target: JoinTarget, ctx: Naming): Placed {
  const old = queueOf(plan, target.itemId)
  if (!old || block.items.some(item => item.id === target.itemId)) return { plan, itemIds: [] }
  const own = onLane(block.items, laneBeside(block.items, itemOf(plan, target.itemId)!))
  const power = block.power ? { power: block.power, powerDelay: block.powerDelay } : {}
  const queue = { ...old, ...power }
  const items = queue.items.filter(item => !own.some(({ id }) => id === item.id))
  const ref = items.findIndex(item => item.id === target.itemId)
  const at = target.kind === 'after' ? ref + 1 : ref
  const [front, back] = [items.slice(0, at), [...own, ...items.slice(at)]]
  if (target.kind === 'after' && target.gap) {
    const placed = split(plan, queue, [front, back], target.gap, ctx)
    return { ...placed, itemIds: placed.itemIds.slice(0, own.length) }
  }
  const next = withItems(queue, [...front, ...back], ctx)
  return {
    plan: updateQueue(plan, queue.id, () => next),
    itemIds: idsOf(next.items.slice(at, at + own.length)),
  }
}

/**
 * 和前面那一块隔几分钟。
 *
 * 队列里的几项一个接一个跑，中间存不下间隔：要隔就从那里断成两条，清成 0 再并回前一条。
 */
export function setGap(
  plan: TimelinePlan,
  itemId: string,
  minutes: number,
  ctx: Naming
): TimelinePlan {
  const queue = queueOf(plan, itemId)
  if (!queue) return plan
  const gap = clamp(minutes, 0, DAY)
  const at = queue.items.findIndex(item => item.id === itemId)
  if (at > 0) {
    if (!gap) return plan
    return split(plan, queue, [queue.items.slice(0, at), queue.items.slice(at)], gap, ctx).plan
  }
  const { follow } = queue
  if (!follow || gap === follow.minutes) return plan
  if (gap) {
    return updateQueue(plan, queue.id, old => ({ ...old, follow: { ...follow, minutes: gap } }))
  }
  const front = queueById(plan, follow.queueId)
  if (!front) return plan
  const items = [...front.items, ...queue.items]
  const power = queue.power ? { power: queue.power, powerDelay: queue.powerDelay } : {}
  const merged = updateQueue(refollow(plan, queue.id, front.id), front.id, old =>
    withItems({ ...old, ...power }, items, ctx)
  )
  return dropQueue(merged, queue.id)
}

const itemsLater = (items: TimelineItem[], by: number): TimelineItem[] =>
  by ? items.map(item => ({ ...item, days: moveDays(item.days, by) })) : items

const pickSlot = (queue: TimelineQueue, slotId?: string | null): TimelineSlot | undefined =>
  queue.slots.find(slot => slot.id === slotId) ?? queue.slots.find(slot => slot.enabled)

/** 整条挪到落点：只改拖着的那个时间，别的时间、循环、接在谁后面都不变。接在它后面的跟着走。 */
function moveWhole(
  queue: TimelineQueue,
  target: AtTarget,
  slotId: string | null | undefined,
  by: number,
  ctx: EditContext
): TimelineQueue {
  // 还有别的时间的，每一块在哪几天跑是大家共用的，不跟着这一场挪
  const items = waysToRun(queue) > 1 ? queue.items : itemsLater(queue.items, by)
  const moved = { ...queue, items: onLane(items, target.lane) }
  const held = queue.slots.find(slot => slot.id === slotId)
  const slot = held ?? (queue.follow ? undefined : pickSlot(queue))
  if (slot) {
    const slots = queue.slots.map(old => (old === slot ? slotAt(old, target.minute, by) : old))
    return { ...moved, slots }
  }
  // 拖的是接在别人后面、启动时跑的那一场，改成到点跑；这个时间本来就有的不再加
  const minute = minuteOfDay(target.minute)
  const has = queue.slots.some(old => old.enabled && old.once === null && old.minute === minute)
  const slots = has ? queue.slots : [...queue.slots, newSlot(minute, ctx.newId)]
  return { ...moved, slots, startup: 'Never', loop: null, follow: null }
}

const ownQueue = (
  block: Block,
  slot: TimelineSlot,
  target: AtTarget,
  ctx: EditContext
): TimelineQueue => {
  const items = onLane(block.items, target.lane)
  const lead = leadOf(items)
  return newQueue({ ...block, name: lead ? ctx.nameOf(lead) : '', items, slots: [slot] }, ctx)
}

const newItem = ({ scriptId, file, users }: NewItem, lane: string, ctx: Naming): TimelineItem => ({
  id: ctx.newId(),
  scriptId,
  file,
  role: file === null ? null : 'before',
  lane: file === null ? lane : FILE_LANE,
  users: users ?? null,
  days: everyDay(),
  estimate: null,
})

/** 只加进左上，先不排。 */
export function insertFile(plan: TimelinePlan, file: string, ctx: Naming): TimelinePlan {
  const item = newItem({ scriptId: null, file }, FILE_LANE, ctx)
  return addQueue(plan, newQueue({ name: ctx.nameOf(item), items: [item] }, ctx))
}

/** 从左上拖进来一块；还没排的脚本文件挪的是它自己那一条，不另加一份。 */
export function insertItem(
  plan: TimelinePlan,
  item: NewItem,
  target: DropTarget,
  ctx: EditContext
): Placed {
  const loose = plan.queues.find(
    queue => !isScheduled(queue) && queue.items.length === 1 && queue.items[0].file === item.file
  )
  if (item.file !== null && loose) return moveItems(plan, idsOf(loose.items), target, {}, ctx)
  const ref = target.kind === 'at' ? null : itemOf(plan, target.itemId)
  const lane = target.kind === 'at' ? target.lane : ref?.lane
  if (lane === undefined) return { plan, itemIds: [] }
  const fresh = newItem(item, lane, ctx)
  const block: Block = { items: [fresh], power: null, powerDelay: 1 }
  if (target.kind !== 'at') return join(plan, block, target, ctx)
  const own = ownQueue(block, newSlot(target.minute, ctx.newId), target, ctx)
  return { plan: addQueue(plan, own), itemIds: idsOf(own.items) }
}

function copyItems(
  plan: TimelinePlan,
  queue: TimelineQueue,
  itemIds: readonly string[],
  target: DropTarget,
  slotId: string | null | undefined,
  by: number,
  ctx: EditContext
): Placed {
  const picked = queue.items.filter(item => itemIds.includes(item.id))
  const items = itemsLater(picked, by).map(item => copyItem(item, ctx.newId))
  const block: Block = { items, power: null, powerDelay: 1 }
  if (target.kind !== 'at') {
    const placed = join(plan, block, target, ctx)
    return placed.plan === plan ? { plan, itemIds: [...itemIds] } : placed
  }
  // 复制主角的，沿用拖着的那一场在哪几天跑
  const like = picked.includes(leadOf(queue.items)!) ? pickSlot(queue, slotId) : undefined
  const slot = like
    ? { ...slotAt(like, target.minute, by), id: ctx.newId() }
    : newSlot(target.minute, ctx.newId)
  const own = ownQueue(block, slot, target, ctx)
  return { plan: addQueue(plan, own), itemIds: idsOf(own.items) }
}

function moveCut(
  plan: TimelinePlan,
  queue: TimelineQueue,
  itemIds: readonly string[],
  target: DropTarget,
  by: number,
  ctx: EditContext
): Placed {
  const whole = queue.items.every(item => itemIds.includes(item.id))
  const from = whole && target.kind !== 'at' ? bringFollowers(plan, queue.id, target.itemId) : plan
  const cut = takeOut(from, queue, itemIds, ctx)
  if (target.kind === 'at') {
    const block = { ...cut.block, items: itemsLater(cut.block.items, by) }
    const own = ownQueue(block, newSlot(target.minute, ctx.newId), target, ctx)
    return { plan: addQueue(cut.plan, own), itemIds: idsOf(own.items) }
  }
  const placed = join(cut.plan, cut.block, target, ctx)
  // 接不上就整个不动，不能只拿走不放下
  return placed.plan === cut.plan ? { plan, itemIds: [...itemIds] } : placed
}

/** 一条队列有好几个触发，只带走其中一场：别的留在原来那条。 */
function moveOccurrence(
  plan: TimelinePlan,
  queue: TimelineQueue,
  slot: TimelineSlot,
  target: DropTarget,
  by: number,
  ctx: EditContext
): Placed {
  const { plan: next, own } = detachSlot(plan, queue, slot, ctx)
  if (target.kind === 'at') {
    const moved = updateQueue(next, own.id, old => moveWhole(old, target, null, by, ctx))
    return { plan: moved, itemIds: idsOf(own.items) }
  }
  const rest = dropQueue(bringFollowers(next, own.id, target.itemId), own.id)
  const placed = join(rest, own, target, ctx)
  return placed.itemIds.length ? placed : { plan, itemIds: idsOf(queue.items) }
}

/**
 * 挪一块或者一段，itemIds 是同一条队列里的几块，一起走的用 dragGroup 取。
 *
 * 整条走、又是同一行挪时间的，还是原来那条队列；只拿走几块的，剩下的接管触发。
 */
export function moveItems(
  plan: TimelinePlan,
  itemIds: readonly string[],
  target: DropTarget,
  { copy = false, slotId = null, from }: MoveOptions,
  ctx: EditContext
): Placed {
  const still = { plan, itemIds: [...itemIds] }
  const queue = itemIds[0] === undefined ? null : queueOf(plan, itemIds[0])
  if (!queue) return still
  const by = target.kind === 'at' && from !== undefined ? dayOf(target.minute) - dayOf(from) : 0
  if (copy) return copyItems(plan, queue, itemIds, target, slotId, by, ctx)
  const whole = queue.items.every(item => itemIds.includes(item.id))
  const slot = queue.slots.find(old => old.id === slotId)
  const several = whole && slot && waysToRun(queue) > 1
  const inPlace = whole && target.kind === 'at'
  // 块自己挑着星期跑的，挪到另一天也得单独成一条，不然别的几场跟着变
  const picky = by % 7 !== 0 && queue.items.some(item => !item.days.every(Boolean))
  if (several && (picky || !(inPlace && target.lane === leadOf(queue.items)?.lane))) {
    return moveOccurrence(plan, queue, slot, target, by, ctx)
  }
  const next = inPlace
    ? {
        ...still,
        plan: updateQueue(plan, queue.id, old => moveWhole(old, target, slotId, by, ctx)),
      }
    : moveCut(plan, queue, itemIds, target, by, ctx)
  // 拖回原处等于没动，不记一步撤销
  return JSON.stringify(next.plan) === JSON.stringify(plan) ? still : next
}

/** 整条换一行，时间、循环都不变；旧队列里在别的行的那几块不动。 */
export const moveQueueToLane = (plan: TimelinePlan, queueId: string, lane: string): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const items = onLane(queue.items, lane)
    return items === queue.items ? queue : { ...queue, items }
  })

/**
 * 只把这一块换一行。
 *
 * 本来就跨行的旧队列照样连着；同一行粘着的换走就不粘了，自己成一条：
 * 主角照原来的触发，后面的从 start（它现在画在几点）开始。
 */
export function toLane(
  plan: TimelinePlan,
  itemId: string,
  lane: string,
  start: Minute,
  ctx: EditContext
): TimelinePlan {
  const queue = queueOf(plan, itemId)
  const item = itemOf(plan, itemId)
  if (!queue || !item || item.lane === lane || isFile(item)) return plan
  const tasks = queue.items.filter(other => !isFile(other))
  const glued = tasks.length > 1 && tasks.every(other => other.lane === item.lane)
  if (!glued) return updateItem(plan, itemId, old => ({ ...old, lane }))
  if (tasks[0] !== item) {
    return moveItems(plan, [itemId], { kind: 'at', lane, minute: start }, {}, ctx).plan
  }
  const cut = takeOut(plan, queue, [itemId], ctx)
  const own = newQueue(
    {
      slots: queue.slots.map(slot => ({ ...slot, id: ctx.newId() })),
      startup: queue.startup,
      loop: queue.loop,
      follow: queue.follow,
      name: ctx.nameOf(item),
      paused: queue.paused,
      items: [{ ...item, lane }],
    },
    ctx
  )
  return addQueue(cut.plan, own)
}

/** 去掉一块，后面的补上。它是最后一块的话，完成后的动作一起去掉。 */
export function removeItem(plan: TimelinePlan, itemId: string, ctx: Naming): TimelinePlan {
  const queue = queueOf(plan, itemId)
  return queue ? takeOut(plan, queue, [itemId], ctx).plan : plan
}

/** 换一个脚本文件；名字跟着它的一起换。 */
export function setFile(
  plan: TimelinePlan,
  itemId: string,
  file: string,
  ctx: Naming
): TimelinePlan {
  const queue = queueOf(plan, itemId)
  const old = itemOf(plan, itemId)
  if (!queue || !old || old.file === file) return plan
  const next = { ...old, file }
  const named = leadOf(queue.items) === old && queue.name === ctx.nameOf(old)
  const items = queue.items.map(item => (item === old ? next : item))
  const name = named ? ctx.nameOf(next) : queue.name
  return updateQueue(plan, queue.id, () => withItems({ ...queue, name }, items, ctx))
}

/** 复制一份紧跟在后面。 */
export function duplicateItem(plan: TimelinePlan, itemId: string, ctx: EditContext): Placed {
  const target: DropTarget = { kind: 'after', itemId }
  return moveItems(plan, [itemId], target, { copy: true }, ctx)
}
