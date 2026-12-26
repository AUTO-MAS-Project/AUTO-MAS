import type { SavedItem } from './queueFields'
import type { StoredPart, TimelineItem, TimelinePlan, TimelineQueue } from './types'

/**
 * 写回以后，新建的队列、定时、项在后端是新 id。
 *
 * after 是发出去的那份计划，fresh 是写完重新读出来的，created 是后端交回的 ref → 队列 id。
 * 交回旧 id → 新 id，撤销栈里存着的计划和当前选中都要跟着换，不然下一次撤销会把整条删了重建。
 */
export function matchIds(
  after: TimelinePlan,
  fresh: TimelinePlan,
  created: Record<string, string>
): Map<string, string> {
  // 夹着脚本文件的，后面几段也各是一条新建的
  const ids = new Map(Object.entries(created))
  const pair = (from: { id: string }[] = [], to: { id: string }[] = []) => {
    // 个数对不上说明别处同时改过，猜不出谁是谁
    if (from.length !== to.length) return
    from.forEach((entry, index) => {
      if (entry.id !== to[index].id) ids.set(entry.id, to[index].id)
    })
  }
  for (const queue of after.queues) {
    const id = created[queue.id] ?? queue.id
    const now = fresh.queues.find(other => other.id === id)
    if (!now) continue
    pair(queue.slots, now.slots)
    pair(queue.items, now.items)
    pair(queue.undrawn, now.undrawn)
  }
  return ids
}

export function renameIds(plan: TimelinePlan, ids: ReadonlyMap<string, string>): TimelinePlan {
  const to = (id: string) => ids.get(id) ?? id
  const rename = <T extends { id: string }>(entry: T): T => ({ ...entry, id: to(entry.id) })
  const renameItem = <T extends { id: string; saved?: SavedItem }>(entry: T): T => ({
    ...rename(entry),
    ...(entry.saved && { saved: { ...entry.saved, queueId: to(entry.saved.queueId) } }),
  })
  const renamePart = (part: StoredPart): StoredPart => ({
    ...rename(part),
    ...(part.saved && { saved: { ...part.saved, uid: to(part.saved.uid) } }),
  })
  const renameBlock = ({ split, ...item }: TimelineItem): TimelineItem => ({
    ...renameItem(item),
    ...(split && {
      split: { own: renamePart(split.own), next: split.next && renamePart(split.next) },
    }),
  })
  const renameQueue = (queue: TimelineQueue): TimelineQueue => ({
    ...rename(queue),
    slots: queue.slots.map(rename),
    items: queue.items.map(renameBlock),
    follow: queue.follow && { ...queue.follow, queueId: to(queue.follow.queueId) },
    ...(queue.undrawn && {
      undrawn: queue.undrawn.map(entry => ({ ...renameItem(entry), prior: entry.prior.map(to) })),
    }),
    ...(queue.saved && { saved: { ...queue.saved, uid: to(queue.saved.uid) } }),
  })
  return { ...plan, queues: plan.queues.map(renameQueue) }
}
