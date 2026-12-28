import { isFile } from './fileQueue'
import type { QueueSource, SavedItem } from './queueFields'
import type { TimelineItem, TimelinePlan, TimelineQueue, UndrawnItem } from './types'

/** 写回时队列里的一行：画着的带 item，画不出来的只有原样。 */
export interface QueueRow {
  id: string
  item: TimelineItem | null
  saved: SavedItem | null
}

const orderOf = (source: QueueSource, queueId: string): string[] =>
  source.data[queueId]?.QueueItem?.order.map(entry => entry.uid) ?? []

const idsOf = (plan: TimelinePlan): Set<string> =>
  new Set(
    plan.queues.flatMap(queue => [...queue.items, ...(queue.undrawn ?? [])].map(row => row.id))
  )

/** 后端有、两份计划都不知道的项（别处刚加的），也当画不出来的留住。 */
function strangers(source: QueueSource, queueId: string, known: Set<string>): UndrawnItem[] {
  const order = orderOf(source, queueId)
  return order.flatMap((id, index) => {
    if (known.has(id)) return []
    const stored = source.data[queueId].QueueItem!.data[id]
    if (!stored) return []
    const saved = { Info: stored.Info ?? {}, Schedule: stored.Schedule ?? {}, lane: null, queueId }
    return [{ id, prior: order.slice(0, index).reverse(), saved }]
  })
}

function insert(rows: QueueRow[], entry: UndrawnItem, next: string[] = []): void {
  const row = { id: entry.id, item: null, saved: entry.saved }
  const at = (id: string) => rows.findIndex(other => other.id === id)
  const prior = entry.prior.find(id => at(id) >= 0)
  const follow = next.find(id => at(id) >= 0)
  if (prior !== undefined) rows.splice(at(prior) + 1, 0, row)
  else rows.splice(follow === undefined ? 0 : at(follow), 0, row)
}

/**
 * 每条队列写回后有哪几行、什么顺序。
 *
 * 画不出来的项用户看不见，不能因为编辑就丢了：队列还在就留在原位；原来的队列没了，
 * 就跟着它前面（没有就后面）的那一块去新的队列；整条连块一起删掉的才跟着删。
 */
export function placeRows(
  before: TimelinePlan,
  after: TimelinePlan,
  source: QueueSource
): Map<string, QueueRow[]> {
  const known = new Set([...idsOf(before), ...idsOf(after)])
  const old = new Map(before.queues.map(queue => [queue.id, queue]))
  const kept = new Set(after.queues.map(queue => queue.id))
  const result = new Map<string, QueueRow[]>()
  for (const queue of after.queues) {
    result.set(
      queue.id,
      // 脚本文件是队列自己的字段，不占一行
      queue.items
        .filter(item => !isFile(item))
        .map(item => ({ id: item.id, item, saved: item.saved ?? null }))
    )
  }

  const placed = new Set(after.queues.flatMap(queue => queue.items.map(item => item.id)))
  const place = (queueId: string, entry: UndrawnItem, next?: string[]) => {
    if (placed.has(entry.id)) return
    placed.add(entry.id)
    insert(result.get(queueId)!, entry, next)
  }
  const listed = (queue: TimelineQueue) => queue.undrawn ?? old.get(queue.id)?.undrawn ?? []
  const isHome = (queue: TimelineQueue, id: string) =>
    !!source.data[queue.id]?.QueueItem?.data[id] ||
    !!old.get(queue.id)?.undrawn?.some(entry => entry.id === id)

  // 拆队列时两边可能都带着同一项：先归原来那条，剩下的归先列出它的
  for (const queue of after.queues)
    for (const entry of listed(queue)) if (isHome(queue, entry.id)) place(queue.id, entry)
  for (const queue of after.queues) {
    for (const entry of listed(queue)) place(queue.id, entry)
    for (const entry of strangers(source, queue.id, known)) place(queue.id, entry)
  }

  // 撤销换上的旧计划里，每一块都在读出来时的队列里，画不出来的也各有各的位置，不用跟
  const moved = (row: QueueRow, queueId: string) => row.saved?.queueId !== queueId
  for (const queue of before.queues) {
    if (kept.has(queue.id)) continue
    const items = queue.items.map(item => item.id)
    for (const entry of [...(queue.undrawn ?? []), ...strangers(source, queue.id, known)]) {
      if (placed.has(entry.id)) continue
      const next = items.filter(id => !entry.prior.includes(id))
      const anchor = [...entry.prior, ...next].find(id => placed.has(id))
      const target = after.queues.find(other =>
        result.get(other.id)!.some(row => row.id === anchor && moved(row, other.id))
      )
      if (target) place(target.id, entry, next)
    }
  }
  return result
}
