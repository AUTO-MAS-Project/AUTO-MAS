import type { LaneView } from '../context'
import { DAY, dayOf } from '../model/clock'
import type { Minute, RunState, TimelineRun } from '../model/types'

const COMING: ReadonlySet<RunState> = new Set(['plan', 'next', 'waiting'])

/** 画块的地方有多高，底下还要留一行钟点 */
const AREA = 25

export interface MiniBlock {
  key: string
  color: string
  power: boolean
  state: RunState
  /** 占这一天的百分之几 */
  left: number
  width: number
  /** 像素 */
  top: number
  height: number
}

/** 今天 0 点到 24 点的安排，一行一道。 */
export function miniBlocks(lanes: LaneView[], now: Minute): MiniBlock[] {
  const from = dayOf(now) * DAY
  const percent = (minute: Minute) => (Math.min(DAY, Math.max(0, minute - from)) / DAY) * 100
  const row = Math.min(9, Math.floor(AREA / Math.max(1, lanes.length)))
  const first = 1 + (AREA - lanes.length * row) / 2
  return lanes.flatMap((lane, i) =>
    lane.runs.flatMap(run => {
      const end = run.end ?? now
      if (run.start == null || run.state === 'skipped') return []
      if (end <= from || run.start >= from + DAY) return []
      return {
        key: run.key,
        color: lane.color,
        power: !!run.power,
        state: run.state,
        left: percent(run.start),
        width: percent(end) - percent(run.start),
        top: first + i * row,
        height: Math.max(1, row - 1),
      }
    })
  )
}

/** 下一个要跑的；在跑的、完成后的动作不算。 */
export function nextRun(runs: TimelineRun[], now: Minute): TimelineRun | null {
  return runs
    .filter(run => !run.power && COMING.has(run.state) && run.start != null && run.start > now)
    .reduce<TimelineRun | null>(
      (best, run) => (best && best.start! <= run.start! ? best : run),
      null
    )
}
