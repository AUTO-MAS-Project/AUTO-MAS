import type { Clock } from './clock'
import { hostWall, minuteFromIso } from './configTime'
import { isArmed, same, savedQueue, writeItem, writeQueue, writeSlot } from './queueCodec'
import {
  ITEM_INFO,
  ITEM_SCHEDULE,
  QUEUE_CYCLE,
  QUEUE_INFO,
  SLOT_INFO,
  type CyclePayload,
  type ItemPayload,
  type QueueInfo,
  type QueuePayload,
  type QueueSource,
  type QueueWrite,
  type SlotPayload,
  type StoredItem,
} from './queueFields'
import { storedQueues } from './queueParts'
import { placeRows, type QueueRow } from './queueRows'
import type { Minute, TimelineItem, TimelinePlan, TimelineQueue } from './types'

/** 只挑表里有的字段里变了的；一边没有这个字段时按默认值比。 */
function changed<T extends object>(from: T, to: T, defaults: T): T {
  const patch = {} as T
  for (const key of Object.keys(defaults) as (keyof T)[]) {
    const value = to[key] ?? defaults[key]
    if (!same(from[key] ?? defaults[key], value)) patch[key] = value
  }
  return patch
}

/** 时间轴不认识的字段换成后端现在的值。 */
function withCurrent<T extends object>(info: T, current: T | null | undefined, known: object): T {
  const rest = Object.entries(current ?? {}).filter(([key]) => !(key in known))
  return { ...info, ...Object.fromEntries(rest) }
}

const isEmpty = (value: object) => Object.keys(value).length === 0

/** 循环开着，或者停用前开着 */
const hasCycle = ({ CycleEnabled, PausedTriggers }: QueueInfo) =>
  !!CycleEnabled || !!PausedTriggers?.includes('Cycle')

interface Context {
  before: TimelinePlan
  source: QueueSource
  clock: Clock
  now: Minute
  rows: Map<string, QueueRow[]>
  /** 改之前的每一块，不管在哪条队列里 */
  items: Map<string, TimelineItem>
  /** 后端现在的每一项，不管在哪条队列里 */
  stored: Map<string, StoredItem>
}

function newItem(row: QueueRow, ctx: Context): ItemPayload {
  const { Info, Schedule } = row.item ? writeItem(row.item, ctx.source.scripts) : row.saved!
  const current = ctx.stored.get(row.id)
  return {
    uid: null,
    Info: withCurrent(Info, current?.Info, ITEM_INFO),
    Schedule: withCurrent(Schedule, current?.Schedule, ITEM_SCHEDULE),
  }
}

function itemPatch(row: QueueRow, ctx: Context): ItemPayload {
  const untouched = { uid: row.id, Info: {}, Schedule: {} }
  const item = row.item
  if (!item) return untouched
  // 托管已经不在了：旧计划里还记着它，写回去也没有意义
  if (item.scriptId && !ctx.source.scripts.some(script => script.id === item.scriptId)) {
    return untouched
  }
  const old = ctx.items.get(row.id)
  const from = old ? writeItem(old, ctx.source.scripts) : ctx.stored.get(row.id)!
  const to = writeItem(item, ctx.source.scripts)
  return {
    uid: row.id,
    Info: changed(from.Info ?? {}, to.Info, ITEM_INFO),
    Schedule: changed(from.Schedule ?? {}, to.Schedule, ITEM_SCHEDULE),
  }
}

/** 顺序、多少、字段都没变就不发这一组。 */
function groupChanged(
  group: { uid: string | null; Info: object; Schedule?: object }[],
  order: { uid: string }[] | undefined
): boolean {
  const uids = group.map(entry => entry.uid)
  if (!same(uids, order?.map(entry => entry.uid) ?? [])) return true
  return group.some(entry => !isEmpty(entry.Info) || !isEmpty(entry.Schedule ?? {}))
}

function itemGroup(queue: TimelineQueue, ctx: Context): ItemPayload[] {
  const stored = ctx.source.data[queue.id]?.QueueItem?.data ?? {}
  return ctx.rows
    .get(queue.id)!
    .map(row => (stored[row.id] ? itemPatch(row, ctx) : newItem(row, ctx)))
}

function slotGroup(queue: TimelineQueue, ctx: Context): SlotPayload[] {
  const list = ctx.source.data[queue.id]?.TimeSet
  const old = ctx.before.queues.find(other => other.id === queue.id)
  const group = queue.slots.map((slot): SlotPayload => {
    const Info = writeSlot(slot, queue, ctx.clock)
    const stored = list?.data[slot.id]
    if (!stored) return { uid: null, Info }
    const oldSlot = old?.slots.find(other => other.id === slot.id)
    const from = old && oldSlot ? writeSlot(oldSlot, old, ctx.clock) : (stored.Info ?? {})
    const patch = changed(from, Info, SLOT_INFO)
    // 那天还远的，后端把星期清空了（once_slots.py）；不再只跑一次，就算是同一天也要说回来
    if (from.OnceDate && !Info.OnceDate) patch.Days = Info.Days ?? SLOT_INFO.Days
    return { uid: slot.id, Info: patch }
  })
  // 别处刚加的定时，两份计划都不知道，留住
  const known = new Set([...queue.slots, ...(old?.slots ?? [])].map(slot => slot.id))
  const others = (list?.order ?? []).filter(({ uid }) => list!.data[uid] && !known.has(uid))
  return [...group, ...others.map(({ uid }) => ({ uid, Info: {} }))]
}

/**
 * 「下次」用过一次后端就清掉了。撤销时旧计划里还留着那个已经过去的时刻，写回去会马上多跑一轮。
 *
 * 接在别人后面的，那一刻过了、或者整条重新建的，排好的那一次就不算了，等前一条再跑完。
 */
function withoutUsedNext(queue: TimelineQueue, ctx: Context): TimelineQueue {
  const old = ctx.before.queues.find(other => other.id === queue.id)
  if (isArmed(queue)) {
    const { Info, Cycle, ...saved } = queue.saved!
    const next = Cycle.NextRunAtOverride
    const due = minuteFromIso(next, ctx.clock)
    // 现在就排着的不动，刚过点的定时器马上会受理
    const unchanged = old && isArmed(old) && old.saved!.Cycle.NextRunAtOverride === next
    if (ctx.source.data[queue.id] && (unchanged || (due !== null && due >= ctx.now))) return queue
    return {
      ...queue,
      saved: {
        ...saved,
        Info: { ...Info, CycleEnabled: false },
        Cycle: { ...Cycle, NextRunAtOverride: null },
      },
    }
  }
  const next = queue.loop?.next ?? null
  if (!queue.loop || next === null || next >= ctx.now || old?.loop?.next === next) return queue
  return { ...queue, loop: { ...queue.loop, next: null } }
}

/**
 * 接在同一批新建的后面时，那条还没有 id，单独用 ref 说；info 是要写的字段，跟着改掉。
 * 哪边都没有它的，是别处刚删掉，写进去也没有意义。
 */
function followRef(info: QueueInfo, after: TimelinePlan, ctx: Context): { followRef?: string } {
  const id = info.FollowQueueId
  if (!id || ctx.source.data[id]) return {}
  if (!after.queues.some(queue => queue.id === id)) {
    info.FollowQueueId = null
    return {}
  }
  delete info.FollowQueueId
  return { followRef: id }
}

function createQueue(queue: TimelineQueue, after: TimelinePlan, ctx: Context): QueueWrite {
  const { Info, Cycle } = writeQueue(withoutUsedNext(queue, ctx), ctx.clock)
  // 其余的循环字段是后端自己记的，不能写
  const cycle: CyclePayload = {}
  if (Cycle.IntervalMinutes != null) cycle.IntervalMinutes = Cycle.IntervalMinutes
  if (Cycle.IntervalAnchor != null) cycle.IntervalAnchor = Cycle.IntervalAnchor
  if (Cycle.NextRunAtOverride != null) cycle.NextRunAtOverride = Cycle.NextRunAtOverride
  const front = followRef(Info, after, ctx)
  const payload: QueuePayload = { Info }
  if (!isEmpty(cycle)) payload.Cycle = cycle
  const slots = slotGroup(queue, ctx)
  if (slots.length) payload.TimeSet = slots
  const items = itemGroup(queue, ctx)
  if (items.length) payload.QueueItem = items
  // 撤销放回来的要回到原来的先后，同时到点时先后决定谁先跑
  const next = after.queues
    .slice(after.queues.indexOf(queue) + 1)
    .find(other => ctx.source.data[other.id])
  const place = next && { before: next.id }
  const old = savedQueue(queue)?.fromTimeline === false && { fromTimeline: false as const }
  return { op: 'create', ref: queue.id, ...place, ...front, ...old, queue: payload }
}

function updateQueue(queue: TimelineQueue, after: TimelinePlan, ctx: Context): QueueWrite | null {
  const stored = ctx.source.data[queue.id]
  const old = ctx.before.queues.find(other => other.id === queue.id)
  const from = old ? writeQueue(old, ctx.clock) : stored
  const to = writeQueue(withoutUsedNext(queue, ctx), ctx.clock)
  const payload: Partial<QueuePayload> = {}
  const Info = changed<QueueInfo>(from.Info ?? {}, to.Info, QUEUE_INFO)
  // 接的换了，后端会顺手关掉替它临时打开的循环；目标和现在一样也要说
  if ('FollowQueueId' in Info) Info.CycleEnabled = !!to.Info.CycleEnabled
  const front = followRef(Info, after, ctx)
  if (!isEmpty(Info)) payload.Info = Info
  const Cycle = changed<CyclePayload>(from.Cycle ?? {}, to.Cycle, QUEUE_CYCLE)
  // 循环从关到开，后端会从头计时；手动挪过的下次没变也要再说一遍
  const { NextRunAtOverride } = to.Cycle
  if (Info.CycleEnabled && NextRunAtOverride) Object.assign(Cycle, { NextRunAtOverride })
  // 循环改前改后都关着，后端一个字段都不收，连清掉用过的「下次」也不行，整批都会退回
  const loops = [stored.Info ?? {}, to.Info].some(hasCycle)
  if (loops && !isEmpty(Cycle)) payload.Cycle = Cycle
  const slots = slotGroup(queue, ctx)
  if (groupChanged(slots, stored.TimeSet?.order)) payload.TimeSet = slots
  const items = itemGroup(queue, ctx)
  if (groupChanged(items, stored.QueueItem?.order)) payload.QueueItem = items
  if (isEmpty(payload) && isEmpty(front)) return null
  // 旧页面打开过触发的，停用时记的那几个已经没用；留着的话，触发再全关上又会变成停用
  if (stored.Info?.PausedTriggers && !to.Info.PausedTriggers) {
    payload.Info = { ...payload.Info, PausedTriggers: null }
  }
  return { op: 'update', queueId: queue.id, ...front, queue: payload }
}

/**
 * 从 before 改到 after 要发给后端的内容；before 是照 source 读出来的那一份。
 *
 * 两份计划里的时刻都从基准日算起，必须用同一个 clock。
 */
export function planChanges(
  from: TimelinePlan,
  to: TimelinePlan,
  source: QueueSource,
  clock: Clock,
  now: Minute = clock.toMinute(hostWall(new Date()))
): QueueWrite[] {
  const [before, after] = [from, to].map(plan => ({ ...plan, queues: storedQueues(plan) }))
  const ctx: Context = {
    before,
    source,
    clock,
    now,
    rows: placeRows(before, after, source),
    items: new Map(before.queues.flatMap(queue => queue.items.map(item => [item.id, item]))),
    stored: new Map(
      Object.values(source.data).flatMap(queue => Object.entries(queue.QueueItem?.data ?? {}))
    ),
  }
  const writes = after.queues.flatMap(queue => {
    const change = source.data[queue.id] ? updateQueue : createQueue
    return change(queue, after, ctx) ?? []
  })
  const kept = new Set(after.queues.map(queue => queue.id))
  const gone = before.queues.filter(queue => !kept.has(queue.id) && source.data[queue.id])
  return [...writes, ...gone.map(queue => ({ op: 'delete' as const, queueId: queue.id }))]
}
