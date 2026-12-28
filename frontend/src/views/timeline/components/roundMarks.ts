import { isDrawn } from '../model/runRules'
import type { Minute, TimelineRun } from '../model/types'

/** 画块之前先从头看一遍全部的块：谁和谁同时跑、谁和谁连着、哪一块代表这一轮。滚动时不用重算。 */

export const startOf = (run: TimelineRun): Minute => run.start ?? run.due
export const endOf = (run: TimelineRun): Minute => run.end ?? startOf(run) + run.estimate

/** 前一块收尾到后一块开跑差这么几分钟以内，还算粘着 */
export const GLUE = 0.5
/** 前后脚交接的几秒不算同时跑 */
const TOUCH = 0.1

/** 同一行里同时跑的几块上下错开：占第几层、一共几层。 */
export interface Seat {
  row: number
  rows: number
}

export const WHOLE: Seat = { row: 0, rows: 1 }

/** 只交回要错开的那几块。同一轮的尽量放在同一层，粘着的才连得上。 */
export function stackRuns(runs: readonly TimelineRun[]): Map<string, Seat> {
  const lanes = new Map<string, TimelineRun[]>()
  for (const run of runs) {
    if (run.power !== null || run.start === null || !isDrawn(run)) continue
    const own = lanes.get(run.lane)
    if (own) own.push(run)
    else lanes.set(run.lane, [run])
  }
  const seats = new Map<string, Seat>()
  for (const own of lanes.values()) {
    own.sort((a, b) => startOf(a) - startOf(b))
    /** 连在一片的几块，和这一片里每一层上最后那一块 */
    let group: Seat[] = []
    let last: TimelineRun[] = []
    const settle = () => {
      for (const seat of group) seat.rows = last.length
    }
    for (const run of own) {
      const isFree = (before: TimelineRun) => endOf(before) <= startOf(run) + TOUCH
      if (last.every(isFree)) {
        settle()
        ;[group, last] = [[], []]
      }
      const same = last.findIndex(before => before.round === run.round && isFree(before))
      const free = same < 0 ? last.findIndex(isFree) : same
      const seat = { row: free < 0 ? last.length : free, rows: 1 }
      last[seat.row] = run
      group.push(seat)
      seats.set(run.key, seat)
    }
    settle()
  }
  for (const [key, { rows }] of seats) if (rows === 1) seats.delete(key)
  return seats
}

/** 粘在一起的几块：left 里的左边接着前一块，right 里的右边接着后一块。 */
export interface Glue {
  left: ReadonlySet<string>
  right: ReadonlySet<string>
}

export function findGlue(runs: readonly TimelineRun[], seats: ReadonlyMap<string, Seat>): Glue {
  const [left, right] = [new Set<string>(), new Set<string>()]
  const last = new Map<string, TimelineRun>()
  for (const run of runs) {
    if (run.start === null || run.state === 'skipped') continue
    const before = last.get(run.round)
    if (
      before?.lane === run.lane &&
      Math.abs(run.start - endOf(before)) < GLUE &&
      seats.get(before.key)?.row === seats.get(run.key)?.row
    ) {
      left.add(run.key)
      right.add(before.key)
    }
    last.set(run.round, run)
  }
  return { left, right }
}

/** 前后接着、但不在同一行的两块。 */
export interface Jump {
  from: TimelineRun
  to: TimelineRun
  /** 是两条队列，后一条隔几分钟接在前一条后面 */
  follows: boolean
}

/** frontOf 交回它接在哪条队列后面。runs 要按开始的先后排。 */
export function findJumps(
  runs: readonly TimelineRun[],
  frontOf: (run: TimelineRun) => string | undefined
): Jump[] {
  const jumps: Jump[] = []
  const rounds = new Map<string, TimelineRun>()
  /** 每条队列最近画的那一块 */
  const queues = new Map<string, TimelineRun>()
  for (const run of runs) {
    if (run.power !== null || run.start === null || !isDrawn(run)) continue
    const before = rounds.get(run.round)
    if (before && before.lane !== run.lane) jumps.push({ from: before, to: run, follows: false })
    if (!before && run.followFrom !== null) {
      const front = queues.get(frontOf(run) ?? '')
      if (front && front.lane !== run.lane && Math.abs(endOf(front) - run.followFrom) < 1) {
        jumps.push({ from: front, to: run, follows: true })
      }
    }
    rounds.set(run.round, run)
    if (run.queueId !== null) queues.set(run.queueId, run)
  }
  return jumps
}

/** 一轮从哪来、由哪一块代表。 */
export interface RoundHead {
  /** 写隔多久的那一块：第一个托管，没有的是第一个脚本文件 */
  lead: TimelineRun
  /** 画出来的第一块，触发方式的图标画在它上面 */
  first: TimelineRun
  /** 整轮几点到点 */
  due: Minute
  loopFrom: Minute | null
  followFrom: Minute | null
  /** 等到它开跑的时候，同一条队列后面还攒着几轮 */
  piled: number
}

const rank = ({ power, file }: TimelineRun) => (power !== null ? 2 : file !== null ? 1 : 0)

const isAhead = (run: TimelineRun, than: TimelineRun): boolean =>
  (rank(run) - rank(than) || run.index - than.index) < 0

export function roundHeads(runs: readonly TimelineRun[]): Map<string, RoundHead> {
  const heads = new Map<string, RoundHead>()
  for (const run of runs) {
    const head = heads.get(run.round)
    if (!head) {
      const { due, loopFrom, followFrom } = run
      heads.set(run.round, { lead: run, first: run, due, loopFrom, followFrom, piled: 0 })
      continue
    }
    head.loopFrom ??= run.loopFrom
    head.followFrom ??= run.followFrom
    head.due = Math.min(head.due, run.due)
    if (!isDrawn(run)) continue
    if (!isDrawn(head.lead) || isAhead(run, head.lead)) head.lead = run
    if (!isDrawn(head.first) || run.index < head.first.index) head.first = run
  }
  countPiled(heads)
  return heads
}

/** 间隔比一轮短的循环，到点了前一轮还没完，一轮轮排着。 */
function countPiled(heads: ReadonlyMap<string, RoundHead>): void {
  const queues = new Map<string, RoundHead[]>()
  for (const head of heads.values()) {
    const { queueId, trigger } = head.lead
    if (queueId === null || trigger !== 'cycle') continue
    const own = queues.get(queueId)
    if (own) own.push(head)
    else queues.set(queueId, [head])
  }
  for (const own of queues.values()) {
    own.sort((a, b) => a.due - b.due)
    let next = 0
    own.forEach((head, at) => {
      const start = startOf(head.lead)
      if (start - head.lead.due < GLUE) return
      while (next < own.length && own[next].due <= start) next++
      head.piled = Math.max(0, next - at - 1)
    })
  }
}
