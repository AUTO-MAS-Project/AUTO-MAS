import type { Entry } from './world'

/** 在跑的按收尾先后取。循环短、一轮长时同时在跑的有几百个，每一步都扫一遍太慢。 */
export function pushEnd(heap: Entry[], entry: Entry): void {
  let at = heap.length
  while (at > 0) {
    const up = (at - 1) >> 1
    if (heap[up].end <= entry.end) break
    heap[at] = heap[up]
    at = up
  }
  heap[at] = entry
}

export function popEnd(heap: Entry[]): Entry {
  const first = heap[0]
  const last = heap.pop()!
  const size = heap.length
  if (!size) return first
  let at = 0
  for (;;) {
    let down = 2 * at + 1
    if (down + 1 < size && heap[down + 1].end < heap[down].end) down++
    if (down >= size || heap[down].end >= last.end) break
    heap[at] = heap[down]
    at = down
  }
  heap[at] = last
  return first
}
