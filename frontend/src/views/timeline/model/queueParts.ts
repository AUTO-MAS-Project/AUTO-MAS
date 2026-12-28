import { fileItemId, isFile } from './fileQueue'
import type { StoredPart, TimelineItem, TimelinePlan, TimelineQueue } from './types'

/**
 * 一条队列的运行前、运行后脚本只有一头一尾两个地方。中间夹着脚本文件的，从那里拆开存：
 * 前半条 → 只有那个文件的队列 → 后半条，后一条都紧接（0 分钟）在前一条后面。
 *
 * 时间轴里始终是一条。这里管排好先后以后各归哪一段，和写回、推算时的拆，读的时候的并。
 */

type Queue = Pick<TimelineQueue, 'id' | 'undrawn'>

/** 还有画不出来的任务：受理时照样算，运行后脚本不能当成单独一块。 */
const hasHiddenTask = ({ undrawn }: Queue): boolean =>
  !!undrawn?.some(({ saved }) => (saved.Info.ScriptId ?? '-') !== '-')

/** 第 at 块脚本文件放哪：头上、尾上，还是夹在中间自成一条。 */
function seatOf(items: readonly TimelineItem[], at: number, queue: Queue) {
  if (items.length === 1) return (hasHiddenTask(queue) && items[0].role) || 'before'
  if (at === 0) return 'before'
  return at === items.length - 1 && !isFile(items[at - 1]) ? 'after' : 'middle'
}

/** 没变的字段不动，整块没变就交回原来那一块。 */
function settled(item: TimelineItem, id: string, role: TimelineItem['role']): TimelineItem {
  if (item.id === id && item.role === role && !item.split) return item
  const { split: _split, ...rest } = item
  return { ...rest, id, role }
}

/** 先后排好以后，脚本文件是哪一头的、编号是什么重新定；夹在中间的补上它和后面那段各存成哪条。 */
export function arrangeFiles(
  items: readonly TimelineItem[],
  queue: Queue,
  { newId, nameOf }: { newId(): string; nameOf(item: TimelineItem): string }
): TimelineItem[] {
  let part = queue.id
  const partFor = (item: TimelineItem, old: StoredPart | null | undefined): StoredPart => {
    const name = nameOf(item) || old?.name || ''
    if (!old) return { id: newId(), name }
    return old.name === name ? old : { ...old, name }
  }
  return items.map((item, at) => {
    if (!isFile(item)) return item
    const seat = seatOf(items, at, queue)
    if (seat !== 'middle') return settled(item, fileItemId(part, seat), seat)
    const following = items[at + 1]
    const own = partFor(item, item.split?.own)
    const next = following && !isFile(following) ? partFor(following, item.split?.next) : null
    part = next?.id ?? own.id
    if (item.split?.own === own && item.split.next === next) return item
    return { ...item, id: fileItemId(own.id, 'before'), role: 'before', split: { own, next } }
  })
}

/** 一段都没有拆的，就是它自己。后面几段没有触发，紧接着前一段。 */
export function partsOf(queue: TimelineQueue): TimelineQueue[] {
  if (!queue.items.some(item => item.split)) return [queue]
  const groups: { part: StoredPart; items: TimelineItem[] }[] = [{ part: queue, items: [] }]
  queue.items.forEach((item, at) => {
    const front = queue.items[at - 1]?.split
    if (item.split) groups.push({ part: item.split.own, items: [item] })
    else if (front) {
      // 撤销把几处改动合在一起，后面那段存成哪条可能没跟着来，补一个
      const next = front.next ?? { id: `${front.own.id}+`, name: front.own.name }
      groups.push({ part: next, items: [item] })
    } else groups.at(-1)!.items.push(item)
  })
  const ids = groups.map(({ part }) => part.id)
  return groups.map(({ part, items }, at): TimelineQueue => {
    const last = at === groups.length - 1
    // 动作跟着最后一段；前面几段的延时照原样，不然并回去的时候看不出变过
    const power = last
      ? { power: queue.power, powerDelay: queue.powerDelay }
      : { power: null, powerDelay: part.saved?.Info.AfterAccomplishDelay ?? 1 }
    const undrawn = queue.undrawn?.filter(({ saved }) => {
      const home = ids.indexOf(saved.queueId)
      return (home < 0 ? 0 : home) === at
    })
    if (at === 0) return { ...queue, ...power, items, ...(undrawn && { undrawn }) }
    return {
      id: part.id,
      name: part.name,
      paused: false,
      slots: [],
      startup: 'Never',
      loop: null,
      follow: { queueId: ids[at - 1], minutes: 0 },
      ...power,
      items,
      ...(undrawn && { undrawn }),
      ...(part.saved && { saved: part.saved }),
    }
  })
}

/** 后端看到的几条队列：整条跑完是最后一段跑完，接在它后面的都接在最后一段后面。 */
export function storedQueues({ queues }: Pick<TimelinePlan, 'queues'>): TimelineQueue[] {
  const ends = new Map(queues.map(queue => [queue.id, partsOf(queue).at(-1)!.id]))
  return queues.flatMap(queue => {
    const { follow } = queue
    const end = follow && ends.get(follow.queueId)
    if (!end || end === follow.queueId) return partsOf(queue)
    return partsOf({ ...queue, follow: { ...follow, queueId: end } })
  })
}

/** 几条紧接着的并成一条；不是按上面那样拆开的，并不起来，交回 null。 */
function joined(parts: readonly TimelineQueue[]): TimelineQueue | null {
  const [head, ...rest] = parts
  const items = [...head.items]
  for (const { id, name, saved, items: own } of rest) {
    const part: StoredPart = { id, name, ...(saved && { saved }) }
    const [first] = own
    if (own.length === 1 && first.role === 'before') {
      items.push({ ...first, split: { own: part, next: null } })
      continue
    }
    const file = items.at(-1)
    if (!own.length || first.role || !file?.split) return null
    items[items.length - 1] = { ...file, split: { ...file.split, next: part } }
    items.push(...own)
  }
  const { power, powerDelay } = parts.at(-1)!
  const undrawn = parts.flatMap(part => part.undrawn ?? [])
  const whole = { ...head, items, power, powerDelay, ...(head.undrawn && { undrawn }) }
  const fits = items.every((item, at) => {
    if (!isFile(item)) return true
    const seat = seatOf(items, at, whole)
    if (seat !== 'middle') return item.role === seat && !item.split
    const following = items[at + 1]
    return !!item.split && !!item.split.next === (!!following && !isFile(following))
  })
  return fits ? whole : null
}

/** 自己没有触发、紧接着前一条的，才可能是拆出来的一段。 */
const isPart = ({ follow, paused, slots, startup, loop }: TimelineQueue): boolean =>
  follow?.minutes === 0 && !paused && !slots.length && startup === 'Never' && !loop

/** 读出来的几条里，拆开存的并回一条。 */
export function joinQueues(stored: readonly TimelineQueue[]): TimelineQueue[] {
  const behind = new Map<string, TimelineQueue[]>()
  for (const queue of stored) {
    const front = queue.follow?.queueId
    if (front) behind.set(front, [...(behind.get(front) ?? []), queue])
  }
  /** 紧接在它后面的那一段；后面接着好几条的，它就是最后一段。 */
  const partAfter = ({ id, power }: TimelineQueue): TimelineQueue | null => {
    const [next, other] = behind.get(id) ?? []
    return next && !other && power === null && isPart(next) ? next : null
  }
  const inner = new Set(stored.flatMap(queue => partAfter(queue)?.id ?? []))
  /** 并进来的那几条 → 并成了哪条 */
  const homes = new Map<string, string>()
  const whole = new Map<string, TimelineQueue>()
  for (const head of stored) {
    if (inner.has(head.id)) continue
    const chain: TimelineQueue[] = []
    for (let part: TimelineQueue | null = head; part; part = partAfter(part)) chain.push(part)
    // 从头起能并几段并几段，剩下的再从那里起
    while (chain.length > 1) {
      let size = chain.length
      let queue: TimelineQueue | null = null
      while (size > 1 && !(queue = joined(chain.slice(0, size)))) size--
      const [first, ...rest] = chain.splice(0, size)
      if (!queue) continue
      whole.set(first.id, queue)
      for (const { id } of rest) homes.set(id, first.id)
    }
  }
  const queues = stored
    .filter(({ id }) => !homes.has(id))
    .map(old => {
      const queue = whole.get(old.id) ?? old
      const home = queue.follow && homes.get(queue.follow.queueId)
      return home ? { ...queue, follow: { ...queue.follow!, queueId: home } } : queue
    })
  const fronts = new Map(queues.map(({ id, follow }) => [id, follow?.queueId]))
  // 别处建的能接成一圈，顺着往前找就没有头了
  const circles = (id: string) => {
    const seen = new Set<string>()
    for (let at = fronts.get(id); at && !seen.has(at); at = fronts.get(at)) {
      if (at === id) return true
      seen.add(at)
    }
    return false
  }
  return queues.map(queue =>
    queue.follow && circles(queue.id) ? { ...queue, follow: null } : queue
  )
}
export interface PartSeat {
  queue: TimelineQueue
  /** 紧接在哪一段后面，第一段为 null */
  before: string | null
  /** 后面紧接着哪一段，最后一段为 null */
  next: string | null
  /** 后面几段一共几块 */
  rest: number
}

/** 拆成几段存的，每一段在哪；键是后端的队列 id。 */
export function partSeats({ queues }: Pick<TimelinePlan, 'queues'>): Map<string, PartSeat> {
  const seats = new Map<string, PartSeat>()
  for (const queue of queues) {
    const parts = partsOf(queue)
    if (parts.length === 1) continue
    parts.forEach(({ id }, at) => {
      const rest = parts.slice(at + 1).reduce((sum, { items }) => sum + items.length, 0)
      seats.set(id, {
        queue,
        before: parts[at - 1]?.id ?? null,
        next: parts[at + 1]?.id ?? null,
        rest,
      })
    })
  }
  return seats
}
