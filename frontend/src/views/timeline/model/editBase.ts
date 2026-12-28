import { DAY, dayOf, minuteOfDay, mod } from './clock'
import { leadOf } from './fileQueue'
import { arrangeFiles } from './queueParts'
import type {
  DayIndex,
  Minute,
  TimelineItem,
  TimelinePlan,
  TimelineQueue,
  TimelineSlot,
} from './types'

/** 间隔、预计后端最多存一周 */
export const MAX_MINUTES = 7 * DAY

/** 编辑时要用到的外部信息，界面每次编辑前拼一份。 */
export interface EditContext {
  now: Minute
  /** 队列、项、定时各要一个，写回时后端会换成真的 uid */
  newId(): string
  /** 这一项的托管名或脚本文件名；没起名的队列用第一项的 */
  nameOf(item: TimelineItem): string
}

/** 建队列、排先后要用的 */
export type Naming = Pick<EditContext, 'newId' | 'nameOf'>

/** 交回新的安排和动过的那几项，界面拿它去高亮、选中。 */
export interface Placed {
  plan: TimelinePlan
  itemIds: string[]
}

export const everyDay = (): boolean[] => Array.from({ length: 7 }, () => true)

/** 整体往后挪几天，负的往前：周三挪一天是周四。 */
export const moveDays = (days: boolean[], by: number): boolean[] =>
  by % 7 ? days.map((_, i) => days[mod(i - by, 7)]) : days

export const clamp = (value: number, low: number, high: number): number =>
  Math.min(high, Math.max(low, Math.round(value)))

export const queueById = (plan: TimelinePlan, queueId: string): TimelineQueue | null =>
  plan.queues.find(queue => queue.id === queueId) ?? null

export const queueOf = (plan: TimelinePlan, itemId: string): TimelineQueue | null =>
  plan.queues.find(queue => queue.items.some(item => item.id === itemId)) ?? null

export const itemOf = (plan: TimelinePlan, itemId: string): TimelineItem | null =>
  queueOf(plan, itemId)?.items.find(item => item.id === itemId) ?? null

/** 改一条队列；change 交回原对象就当没改。 */
export function updateQueue(
  plan: TimelinePlan,
  queueId: string,
  change: (queue: TimelineQueue) => TimelineQueue
): TimelinePlan {
  const queue = queueById(plan, queueId)
  const next = queue && change(queue)
  if (!next || next === queue) return plan
  return { ...plan, queues: plan.queues.map(old => (old === queue ? next : old)) }
}

const sameTime = (a: TimelineSlot, b: TimelineSlot): boolean =>
  a.minute === b.minute &&
  a.enabled === b.enabled &&
  String(a.once ?? a.days) === String(b.once ?? b.days)

/**
 * 前一条没了，接在它后面的继承它的触发，自己在旧页面里加的留着；
 * 它要是停用着，也跟着停用，不能就此自己跑起来。
 */
const inherit = (queue: TimelineQueue, gone: TimelineQueue): TimelineQueue => {
  // 没启用的不是触发；自己定时关着时，后端也不收
  const more = gone.slots.filter(
    slot => slot.enabled && !queue.slots.some(own => sameTime(own, slot))
  )
  return {
    ...queue,
    paused: queue.paused || gone.paused,
    // 接在它后面的可能有几条，定时的 id 不能一样
    slots: [...queue.slots, ...more.map(slot => ({ ...slot, id: `${queue.id}/${slot.id}` }))],
    startup: queue.startup === 'Never' ? gone.startup : queue.startup,
    loop: gone.loop,
    follow: gone.follow,
  }
}

/** 去掉整条队列，只有动作的定时队列也用它。 */
export function dropQueue(plan: TimelinePlan, queueId: string): TimelinePlan {
  const gone = queueById(plan, queueId)
  if (!gone) return plan
  const queues = plan.queues
    .filter(queue => queue !== gone)
    .map(queue => (queue.follow?.queueId === queueId ? inherit(queue, gone) : queue))
  return { ...plan, queues }
}

/** 接在 from 后面的改成接在 to 后面。 */
export const refollow = (plan: TimelinePlan, from: string, to: string): TimelinePlan => ({
  ...plan,
  queues: plan.queues.map(queue =>
    queue.follow?.queueId === from ? { ...queue, follow: { ...queue.follow, queueId: to } } : queue
  ),
})

/** 就是这条，或者一路接在它后面的。 */
export const isBehind = (plan: TimelinePlan, queue: TimelineQueue, headId: string): boolean => {
  if (queue.id === headId) return true
  const front = queue.follow && queueById(plan, queue.follow.queueId)
  return !!front && isBehind(plan, front, headId)
}

/**
 * 停用的，和接在停用的后面、跟着不跑的，连同算它们几点跑要用到的前几条，都照开着的样子。
 * 界面拿它另推一遍，淡一些画出来。
 */
export function dormantQueues(plan: TimelinePlan): {
  ids: ReadonlySet<string>
  queues: TimelineQueue[]
} {
  const byId = new Map(plan.queues.map(queue => [queue.id, queue]))
  const chainOf = (queue: TimelineQueue | undefined): TimelineQueue[] =>
    queue ? [queue, ...chainOf(byId.get(queue.follow?.queueId ?? ''))] : []
  const chains = plan.queues.map(chainOf).filter(chain => chain.some(({ paused }) => paused))
  const queues = new Set(chains.flat())
  return {
    ids: new Set(chains.map(([queue]) => queue.id)),
    queues: [...queues].map(queue => ({ ...queue, paused: false })),
  }
}

export const addQueue = (plan: TimelinePlan, queue: TimelineQueue): TimelinePlan => ({
  ...plan,
  queues: [...plan.queues, queue],
})

/** 换掉一条队列里的块。名字原本跟着主角的，主角换了人也跟着换。 */
export function withItems(queue: TimelineQueue, items: TimelineItem[], ctx: Naming): TimelineQueue {
  const [old, lead] = [leadOf(queue.items), leadOf(items)]
  const renamed = old && lead && lead.id !== old.id && queue.name === ctx.nameOf(old)
  return {
    ...queue,
    name: renamed ? ctx.nameOf(lead) : queue.name,
    items: arrangeFiles(items, queue, ctx),
  }
}

/** 建一条队列，没给的都是新建时的默认值。 */
export function newQueue(
  part: Omit<Partial<TimelineQueue>, 'id'> & Pick<TimelineQueue, 'name' | 'items'>,
  ctx: Naming
): TimelineQueue {
  const id = ctx.newId()
  return {
    paused: false,
    slots: [],
    startup: 'Never',
    loop: null,
    follow: null,
    power: null,
    powerDelay: 1,
    ...part,
    id,
    items: arrangeFiles(part.items, { id }, ctx),
  }
}

/** 照样子再来一块；夹在中间的脚本文件存成哪几条，放下的时候重新给。 */
export const copyItem = (
  { split: _split, ...item }: TimelineItem,
  newId: EditContext['newId']
): TimelineItem => ({ ...item, id: newId() })
export const newSlot = (minute: Minute, newId: EditContext['newId']): TimelineSlot => ({
  id: newId(),
  minute: minuteOfDay(minute),
  days: everyDay(),
  once: null,
  enabled: true,
})

/** 挪到哪一刻；by = 往后挪了几天，只在某几天跑的，星期跟着挪。 */
export const slotAt = (slot: TimelineSlot, minute: Minute, by: number): TimelineSlot => ({
  ...slot,
  minute: minuteOfDay(minute),
  days: moveDays(slot.days, by),
  once: slot.once === null ? null : dayOf(minute),
})

/** 旧队列里有关着的定时，它们不算「一天跑几次」。 */
export const triggerCount = (queue: TimelineQueue): number =>
  queue.slots.filter(slot => slot.enabled).length + (queue.startup === 'Never' ? 0 : 1)

/** 除了循环，一共几种会让它跑起来的：自己的几个触发，加上接在别的后面。 */
export const waysToRun = (queue: TimelineQueue): number =>
  triggerCount(queue) + (queue.follow ? 1 : 0)

/** 有东西能让它跑起来。一样都没有的，是加进来还没排的脚本文件。 */
export const isScheduled = (queue: TimelineQueue): boolean =>
  triggerCount(queue) > 0 || queue.loop !== null || queue.follow !== null

/** 这几个定时下一次到点的时刻，八天内没有就是 null。 */
export function nextSlotAt(
  slots: TimelineSlot[],
  now: Minute,
  weekdayOf: (day: DayIndex) => number
): Minute | null {
  const today = dayOf(now)
  const times = slots
    .filter(slot => slot.enabled)
    .flatMap(slot =>
      Array.from({ length: 9 }, (_, i) => today + i)
        .filter(day => (slot.once === null ? slot.days[weekdayOf(day)] : slot.once === day))
        .map(day => day * DAY + slot.minute)
    )
    .filter(time => time > now)
  return times.length ? Math.min(...times) : null
}

/** 照样子再来一条，只带给的那几个触发；名字用主角的。 */
function copyQueue(
  { paused, power, powerDelay, items, name }: TimelineQueue,
  triggers: Pick<Partial<TimelineQueue>, 'slots' | 'follow'>,
  ctx: Naming
): TimelineQueue {
  const lead = leadOf(items)
  const copies = items.map(item => copyItem(item, ctx.newId))
  return newQueue(
    { paused, power, powerDelay, name: lead ? ctx.nameOf(lead) : name, items: copies, ...triggers },
    ctx
  )
}

/** 接在后面的也照样来一份，拆出来的那一场才还是一整串。 */
function copyFollowers(plan: TimelinePlan, from: string, to: string, ctx: Naming): TimelinePlan {
  return plan.queues.reduce((next, queue) => {
    if (queue.follow?.queueId !== from) return next
    const own = copyQueue(queue, { follow: { ...queue.follow, queueId: to } }, ctx)
    return copyFollowers(addQueue(next, own), queue.id, own.id, ctx)
  }, plan)
}

/** 把一个定时单独拆成一条，连着接在后面的；own 是拆出来的那条。 */
export function detachSlot(
  plan: TimelinePlan,
  queue: TimelineQueue,
  slot: TimelineSlot,
  ctx: Naming
): { plan: TimelinePlan; own: TimelineQueue } {
  const own = copyQueue(queue, { slots: [{ ...slot, id: ctx.newId() }] }, ctx)
  const rest = updateQueue(plan, queue.id, old => ({
    ...old,
    slots: old.slots.filter(other => other !== slot),
  }))
  return { plan: copyFollowers(addQueue(rest, own), queue.id, own.id, ctx), own }
}
