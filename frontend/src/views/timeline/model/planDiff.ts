import type { TimelineItem, TimelinePlan, TimelineQueue } from './types'

type Entry = { id: string }
type Rows<T> = Map<string, T>

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b)

/** 过零点平移过的时刻会差一点点小数 */
const equal = (a: unknown, b: unknown): boolean =>
  typeof a === 'number' && typeof b === 'number' ? Math.abs(a - b) < 1e-6 : same(a, b)

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

const idsOf = (rows: readonly Entry[] = []): string[] => rows.map(row => row.id)
const byId = <T extends Entry>(rows: readonly T[] = []): Rows<T> =>
  new Map(rows.map(row => [row.id, row]))

type Loop = TimelineQueue['loop']

/** 开、关循环：「下次」是撤销时补的、后端写的，不拿它看别处改没改过。 */
function patchLoop(now: Loop, from: Loop, to: Loop): Loop {
  if (!from === !to) return patch(now, from, to)
  const bare = (loop: Loop) => loop && { ...loop, next: null }
  return same(bare(now), bare(from)) ? to : now
}

/** from → to 之间变了的字段换到 now 上；别处又改过的字段留着别处的。 */
function patch<T>(now: T, from: T, to: T): T {
  if (equal(from, to)) return now
  if (equal(now, from)) return to
  if (!isRecord(now) || !isRecord(from) || !isRecord(to)) return now
  const next: Record<string, unknown> = { ...now }
  for (const key of new Set([...Object.keys(from), ...Object.keys(to)])) {
    next[key] =
      key === 'loop'
        ? patchLoop(now[key] as Loop, from[key] as Loop, to[key] as Loop)
        : patch(now[key], from[key], to[key])
  }
  return next as T
}

/** 三份里都有的才有差别可换；现在就有的留着，没有的才照 to 的放回来。 */
const merged = <T>(now: T | undefined, from: T | undefined, to: T | undefined): T =>
  now && from && to ? patch(now, from, to) : (now ?? to)!

/**
 * from → to 之间的增减和先后换到 now 的清单上；别处加的、删的、排的都留着。
 *
 * isGone：to 里多出来、但别处已经删掉的，不再放回去。
 */
function mergeIds(
  now: string[],
  from: string[],
  to: string[],
  isGone: (id: string) => boolean = () => false
): string[] {
  const list = now.filter(id => to.includes(id) || !from.includes(id))
  const kept = to.filter(id => from.includes(id))
  if (
    !same(
      kept,
      from.filter(id => to.includes(id))
    )
  ) {
    const order = kept.filter(id => list.includes(id))
    list.forEach((id, index) => kept.includes(id) && (list[index] = order.shift()!))
  }
  to.forEach((id, index) => {
    if (list.includes(id) || from.includes(id) || isGone(id)) return
    const before = to.slice(0, index).reverse()
    const prior = before.find(other => list.includes(other))
    const next = to.slice(index + 1).find(other => list.includes(other))
    const at = prior ? list.indexOf(prior) + 1 : next ? list.indexOf(next) : list.length
    list.splice(at, 0, id)
  })
  return list
}

/** 一条队列里的定时，或者画不出来的项。 */
function mergeRows<T extends Entry>(now: T[] = [], from: T[] = [], to: T[] = []): T[] {
  const [current, old, wanted] = [byId(now), byId(from), byId(to)]
  return mergeIds(idsOf(now), idsOf(from), idsOf(to)).map(id =>
    merged(current.get(id), old.get(id), wanted.get(id))
  )
}

const itemsOf = (plan: TimelinePlan): Rows<TimelineItem> =>
  byId(plan.queues.flatMap(queue => queue.items))

/**
 * 把 from → to 之间动过的，换到 now 这份安排上，交回新的一份；没有变化交回 now。
 *
 * 撤销就是「改后 → 改前」，重做反过来。逐条队列、逐项、逐个定时、逐个字段算：这一步加的去掉，
 * 这一步去掉的放回原位，旧页面和后端在这期间新建的、改过的都不动。
 */
export function applyDiff(now: TimelinePlan, from: TimelinePlan, to: TimelinePlan): TimelinePlan {
  const [queuesNow, queuesFrom, queuesTo] = [now, from, to].map(plan => byId(plan.queues))
  const [itemsNow, itemsFrom, itemsTo] = [now, from, to].map(itemsOf)
  const isForeign = (item: TimelineItem) => !itemsFrom.has(item.id)
  const itemAt = (id: string): TimelineItem =>
    merged(itemsNow.get(id), itemsFrom.get(id), itemsTo.get(id))

  function queueAt(id: string): TimelineQueue[] {
    const current = queuesNow.get(id)
    const [old, wanted] = [queuesFrom.get(id), queuesTo.get(id)]
    if (current && !wanted) return [{ ...current, items: current.items.filter(isForeign) }]
    const base = merged(current, old, wanted)
    const items = mergeIds(
      idsOf(current?.items),
      idsOf(old?.items),
      idsOf(wanted!.items),
      item => itemsFrom.has(item) && !itemsNow.has(item)
    ).map(itemAt)
    // 该放回来的几块都在别处删掉了，这条队列也不用回来
    if (!current && !items.length && wanted!.items.length) return []
    const undrawn = mergeRows(current?.undrawn, old?.undrawn, wanted!.undrawn)
    return [
      {
        ...base,
        slots: mergeRows(current?.slots, old?.slots, wanted!.slots),
        items,
        ...(base.undrawn && { undrawn }),
      },
    ]
  }

  const untouched = (id: string) => !queuesFrom.has(id) && !queuesTo.has(id)
  const added = from.queues.filter(queue => !queuesTo.has(queue.id))
  // 这一步加的队列里，别处又往里放了东西的，队列留着
  const shared = added.filter(({ id }) => queuesNow.get(id)?.items.some(isForeign))
  const old = idsOf(from.queues).filter(id => !shared.some(queue => queue.id === id))
  const queues = mergeIds(idsOf(now.queues), old, idsOf(to.queues)).flatMap(id =>
    untouched(id) ? [queuesNow.get(id)!] : queueAt(id)
  )
  const lanes = mergeIds(idsOf(now.lanes), idsOf(from.lanes), idsOf(to.lanes)).map(id =>
    [now, to].flatMap(plan => plan.lanes).find(lane => lane.id === id)!
  )
  return same([lanes, queues], [now.lanes, now.queues]) ? now : { ...now, lanes, queues }
}
