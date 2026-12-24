import { DAY, dayOf, minuteOfDay } from './clock'
import {
  clamp,
  detachSlot,
  everyDay,
  MAX_MINUTES,
  newSlot,
  queueById,
  slotAt,
  triggerCount,
  updateQueue,
  waysToRun,
} from './editBase'
import type { EditContext, Placed } from './editBase'
import { isFile } from './fileQueue'
import { savedQueue } from './queueCodec'
import { isHeld } from './runRules'
import type {
  DayIndex,
  Minute,
  StartupMode,
  TimelineLoop,
  TimelinePlan,
  TimelineQueue,
  TimelineSlot,
} from './types'

const DEFAULT_EVERY = 120

/** 没有别的时间可用时，从现在起半小时后，凑到整五分钟 */
const soonMinute = (now: Minute): number => minuteOfDay(Math.ceil(now / 5) * 5 + 30)

/** 从现在起，下一次到这个钟点是哪天。 */
const nextDayAt = (minute: number, now: Minute): DayIndex =>
  dayOf(now) + (minute > minuteOfDay(now) ? 0 : 1)

/** 只跑这一次的，那一刻已经过去了，就算到下一次到这个钟点的那天。 */
const notPast = (slot: TimelineSlot, now: Minute): TimelineSlot =>
  slot.once !== null && slot.once * DAY + slot.minute <= now
    ? { ...slot, once: nextDayAt(slot.minute, now) }
    : slot

/** 改一个定时；change 交回原对象就当没改。 */
const updateSlot = (
  plan: TimelinePlan,
  queueId: string,
  slotId: string,
  change: (slot: TimelineSlot) => TimelineSlot
): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const slot = queue.slots.find(old => old.id === slotId)
    const next = slot && change(slot)
    if (!next || next === slot) return queue
    return { ...queue, slots: queue.slots.map(old => (old === slot ? next : old)) }
  })

/** 「8」「8:30」「0830」认成当天第几分钟，认不出是 null。 */
export function parseMinute(text: string): number | null {
  const match = /^(\d{1,2})(?::?(\d{2}))?$/.exec(text.trim().replace('：', ':'))
  if (!match) return null
  const [hour, minute] = [Number(match[1]), Number(match[2] ?? 0)]
  return hour < 24 && minute < 60 ? hour * 60 + minute : null
}

/** 一个框里写了几个时间：「8 12，18:30」。认不出的跳过。 */
export const parseMinutes = (text: string): number[] => [
  ...new Set(
    text
      .split(/[\s,，、;；]+/)
      .map(parseMinute)
      .filter(minute => minute !== null)
  ),
]

/** 把一个定时从 from 挪到 minute，都是基准日起的分钟数；挪过零点，哪几天跑跟着挪。 */
export const moveSlot = (
  plan: TimelinePlan,
  queueId: string,
  slotId: string,
  minute: Minute,
  from: Minute = minute
): TimelinePlan =>
  updateSlot(plan, queueId, slotId, slot => slotAt(slot, minute, dayOf(minute) - dayOf(from)))

/** 一次写几个时间：第一个改自己，其余的挨着加在后面，哪几天跑照自己的。 */
export const setSlots = (
  plan: TimelinePlan,
  queueId: string,
  slotId: string,
  minutes: readonly number[],
  { now, newId }: Pick<EditContext, 'now' | 'newId'>
): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const slot = queue.slots.find(old => old.id === slotId)
    const [first, ...rest] = new Set(minutes.map(minuteOfDay))
    if (!slot || first === undefined) return queue
    const taken = queue.slots.filter(old => old !== slot).map(old => old.minute)
    const more = rest.filter(minute => !taken.includes(minute))
    if (first === slot.minute && !more.length) return queue
    const next = [
      notPast({ ...slot, minute: first }, now),
      ...more.map(minute => notPast({ ...slot, id: newId(), minute }, now)),
    ]
    return { ...queue, slots: queue.slots.flatMap(old => (old === slot ? next : [old])) }
  })

/** 加一个时间：比最后一个晚 12 小时；一个都没有就比 base（它现在画在几点）晚 12 小时。接在别人后面的就不接了。 */
export const addSlot = (
  plan: TimelinePlan,
  queueId: string,
  ctx: Pick<EditContext, 'now' | 'newId'>,
  base: Minute = ctx.now
): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const used = queue.slots.map(slot => slot.minute)
    const from = (used.at(-1) ?? Math.round(base / 5) * 5) + DAY / 2
    // 撞上已有的往后让一小时；二十四个钟点都有了，再错开一分钟
    const free = Array.from({ length: DAY }, (_, i) =>
      minuteOfDay(from + i * 60 + Math.floor(i / 24))
    ).find(minute => !used.includes(minute))
    if (free === undefined) return queue
    return { ...queue, slots: [...queue.slots, newSlot(free, ctx.newId)], follow: null }
  })

export const removeSlot = (plan: TimelinePlan, queueId: string, slotId: string): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const slots = queue.slots.filter(slot => slot.id !== slotId)
    return slots.length === queue.slots.length ? queue : { ...queue, slots }
  })

/** 这个时间在哪几天跑，至少留一天；原来只跑一次的，改成按星期。 */
export const setSlotDays = (
  plan: TimelinePlan,
  queueId: string,
  slotId: string,
  days: boolean[]
): TimelinePlan =>
  updateSlot(plan, queueId, slotId, slot => {
    const kept = slot.once === null && String(days) === String(slot.days)
    return kept || !days.some(Boolean) ? slot : { ...slot, days: [...days], once: null }
  })

/** 只在 day 那天跑一次，那一刻过了就往后顺延一天；null = 改回每天跑。 */
export const setSlotOnce = (
  plan: TimelinePlan,
  queueId: string,
  slotId: string,
  day: DayIndex | null,
  { now }: Pick<EditContext, 'now'>
): TimelinePlan =>
  updateSlot(plan, queueId, slotId, slot => {
    if (day === slot.once) return slot
    // 存成一次的，星期只剩那一天，改回来不能还是只有那一天
    if (day === null) return { ...slot, once: null, days: everyDay() }
    return notPast({ ...slot, once: day }, now)
  })

/** 只在哪一天跑一次，没有别的触发；接在别的后面的看最前面那条。不是只跑一次的为 null。 */
export function onceDayOf(plan: TimelinePlan, queue: TimelineQueue): DayIndex | null {
  if (queue.loop || waysToRun(queue) !== 1) return null
  const front = queue.follow && queueById(plan, queue.follow.queueId)
  if (front) return onceDayOf(plan, front)
  return queue.slots.find(slot => slot.enabled)?.once ?? null
}

/**
 * 只跑一次的跑完以后（once_slots.py）：在时间轴上建的单独一块连队列删掉；别处配好的、
 * 好几块的、后面接着别的的，后端只去掉时间，留成手动的，时间轴上就看不见了。
 * 还有别的触发的照样在。
 */
export function staysManual({ queues }: TimelinePlan, queue: TimelineQueue): boolean {
  if (queue.loop || waysToRun(queue) > 1) return false
  if (savedQueue(queue)?.fromTimeline === false) return true
  const tasks = queue.items.filter(item => !isFile(item))
  const linked = queue.items.some(item => item.split)
  return tasks.length > 1 || linked || queues.some(({ follow }) => follow?.queueId === queue.id)
}

export const setStartup = (
  plan: TimelinePlan,
  queueId: string,
  startup: StartupMode
): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    if (queue.startup === startup) return queue
    // 本来就有这个触发的，只是换一种，不影响它接在谁后面
    const keeps = startup === 'Never' || queue.startup !== 'Never'
    return { ...queue, startup, follow: keeps ? queue.follow : null }
  })

/** 一个触发都没有了，留一个定时，不然这条队列就从时间轴上消失了。 */
const withFallback = (
  queue: TimelineQueue,
  minute: Minute,
  { newId }: Pick<EditContext, 'newId'>
): TimelineQueue =>
  triggerCount(queue) || queue.loop
    ? queue
    : { ...queue, slots: [...queue.slots, newSlot(Math.floor(minute), newId)] }

/** 只改间隔、只改从哪算起的，手动指定的下次怎么办。 */
function keptNext({ every, anchor, next }: TimelineLoop, to: TimelineLoop, now: Minute) {
  if (next === null) return null
  // 从跑完算起的，下次是后端写的，不清掉就还按它来一轮
  if (anchor === 'finish' && to.anchor === 'start') return null
  if (anchor === 'start' || to.every === every) return next
  // 正跑着的不动：跑完后端自己会按新间隔重写，写了反而当成用户指定的
  return isHeld(next, now) ? next : Math.max(next + to.every - every, now + 1)
}

/**
 * 按间隔循环：开、改间隔、改从哪算起、改下次；null = 关。
 *
 * 循环和定时各管各的：刚打开的从现在起等一个间隔，要对齐到哪一刻就指定下次。
 * 关掉时一个定时都没有的，留下原来的下次（due）当定时。接在别人后面的打开循环，就不接了。
 */
export const setLoop = (
  plan: TimelinePlan,
  queueId: string,
  change: Partial<TimelineLoop> | null,
  ctx: Pick<EditContext, 'now' | 'newId'>,
  due: Minute | null = null
): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const { loop } = queue
    if (!change) {
      if (!loop) return queue
      return withFallback({ ...queue, loop: null }, due ?? soonMinute(ctx.now), ctx)
    }
    const every = clamp(change.every ?? loop?.every ?? DEFAULT_EVERY, 1, MAX_MINUTES)
    const anchor = change.anchor ?? loop?.anchor ?? 'start'
    const to = { every, anchor, next: change.next ?? null }
    if (loop && change.next === undefined) to.next = keptNext(loop, to, ctx.now)
    if (loop && every === loop.every && anchor === loop.anchor && to.next === loop.next) {
      return queue
    }
    return { ...queue, loop: to, follow: null }
  })

/** 把某一个时间单独拆成一条，接在后面的也来一份，改它不影响别的时间；只有这一个的不用拆。 */
export function splitSlot(
  plan: TimelinePlan,
  queueId: string,
  slotId: string,
  ctx: EditContext
): Placed {
  const queue = queueById(plan, queueId)
  const slot = queue?.slots.find(old => old.id === slotId)
  if (!queue || !slot || waysToRun(queue) < 2) return { plan, itemIds: [] }
  const { plan: next, own } = detachSlot(plan, queue, slot, ctx)
  return { plan: next, itemIds: own.items.map(item => item.id) }
}
