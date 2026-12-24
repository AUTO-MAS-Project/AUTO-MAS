import { DAY } from './clock'
import type { DropTarget } from './editItems'
import { FILE_LANE } from './fileQueue'
import type { Minute, TimelineRun } from './types'

/**
 * 鼠标指着哪一行。position 是从第一行顶上数的行数，带小数。
 *
 * 指到放不了的，落在最近一个能放的上；最下面那条是它自己的那一行，还没有就加上（isNew）。
 * 一行都放不了是 null。
 */
export function pickLane(
  lanes: readonly string[],
  allowed: readonly string[],
  home: string | null,
  position: number
): { lane: string; isNew: boolean } | null {
  const over = lanes[Math.floor(position)]
  if (over !== undefined && allowed.includes(over)) return { lane: over, isNew: false }
  if (home !== null && !lanes.includes(home) && (over === undefined || !allowed.length)) {
    return { lane: home, isNew: true }
  }
  if (over === undefined && home !== null && allowed.includes(home)) {
    return { lane: home, isNew: false }
  }
  const far = (lane: string) => Math.abs(lanes.indexOf(lane) + 0.5 - position)
  const [first, ...rest] = allowed
  if (first === undefined) return null
  return { lane: rest.reduce((a, b) => (far(b) < far(a) ? b : a), first), isNew: false }
}

/** 拖着的是什么。grab 是鼠标离那一块左边几分钟，从左上拖进来的为 null。 */
export type DragSource =
  | { kind: 'item'; grab: number | null }
  | { kind: 'power'; grab: number | null }
  /** 循环到点的那一轮：start 是它几点到点，first 是还没受理的最近一轮几点 */
  | { kind: 'loop'; grab: number; lane: string; start: Minute; first: Minute }

export interface DropInput {
  source: DragSource
  /** 鼠标所在的行，已经用 pickLane 挑成能放的 */
  lane: string
  /** 拖着的托管自己在哪一行跑；马上跑只能在那儿。脚本文件、动作没有 */
  home?: string | null
  /** 拖的是脚本文件：单独放只能在后台那一行，别的行上只能粘在别的块旁边 */
  isFile?: boolean
  /** 拖起来之前画在哪；从左上拖进来的没有 */
  origin?: { lane: string; at: Minute }
  /** 鼠标所在的时刻 */
  minute: Minute
  now: Minute
  /** 一分钟几个像素，吸附的松紧按像素算 */
  pxPerMinute: number
  /** 吸附开着没有 */
  snap: boolean
  /** 按着 Shift：不管隔多远都接在前一块后面，记下隔了几分钟 */
  shift: boolean
  /** 按着 Alt：复制 */
  alt: boolean
  /**
   * 按「去掉拖着的那几块」以后推算的全部行的块；复制时不用去掉。
   * 拿预览之后的来算，落点会跟着自己来回跳。
   */
  runs: readonly TimelineRun[]
  /** 新用户第一块的虚框，框里哪儿松手都是它那个时间 */
  hint?: { lane: string; minute: Minute; length: number } | null
}

/** guide 是竖线画在哪一刻。 */
export type DropResult =
  /** 又放回原处 */
  | { kind: 'still'; guide: Minute }
  | { kind: 'place'; target: DropTarget; guide: Minute }
  /** 马上跑；拖着动作的是「都跑完就执行，只这一次」 */
  | { kind: 'now'; guide: Minute }
  /** 只换行，时间不变，用 moveQueueToLane */
  | { kind: 'lane'; lane: string; guide: Minute }
  /** 循环挪下次，间隔不变，用 setLoop */
  | { kind: 'next'; next: Minute; guide: Minute }
  /** 拖着动作：这条队列跑完以后 */
  | { kind: 'power'; queueId: string; guide: Minute }
  /** past 过去的时间；row 马上跑、单独放只能在它自己那一行 */
  | { kind: 'refused'; reason: 'past' | 'row' }

/** 贴住的松紧、从左上拖进来时影子左边离鼠标多远、动作放在块后面多远还算它的 */
const NEAR_PX = 9
const NEW_PX = 8
const AFTER_PX = 20
const MIN_HINT_PX = 100

const endOf = (run: TimelineRun): Minute => run.end ?? (run.start ?? run.due) + run.estimate

const accepted = (run: TimelineRun): boolean => run.taskId !== null

/** 能接、能插的：画在这一行、还没开跑的那几轮；手动点了在排队的，跑哪几项已经定了 */
const openRuns = ({ runs, lane, now }: DropInput): (TimelineRun & { start: Minute })[] =>
  runs
    .filter(
      (run): run is TimelineRun & { start: Minute } =>
        run.lane === lane &&
        run.itemId !== null &&
        run.start !== null &&
        run.power === null &&
        !accepted(run) &&
        run.trigger !== 'manual' &&
        run.state !== 'skipped' &&
        endOf(run) >= now
    )
    .sort((a, b) => a.start - b.start)

/** 凑整，不早于现在 */
const roundTo = (minute: Minute, step: number, now: Minute): Minute =>
  Math.max(Math.ceil((now + 0.5) / step) * step, Math.round(minute / step) * step)

/** 画得越小，一格越大 */
const stepOf = ({ snap, pxPerMinute }: DropInput): number => {
  if (!snap) return 1
  if (pxPerMinute > 1.4) return 5
  return pxPerMinute > 0.5 ? 15 : 30
}

const joinAfter = (run: TimelineRun): DropResult => ({
  kind: 'place',
  target: { kind: 'after', itemId: run.itemId ?? '' },
  guide: endOf(run),
})

/** 影子的左边贴着现在线 */
const isNow = ({ now, minute, pxPerMinute }: DropInput, left: Minute): boolean => {
  const near = NEAR_PX / pxPerMinute
  return left - now < near && now - minute < near
}

function dropPower(input: DropInput, left: Minute): DropResult {
  const { runs, source, lane, minute, now, pxPerMinute } = input
  const [near, tail] = [NEAR_PX / pxPerMinute, AFTER_PX / pxPerMinute]
  const busy = runs.filter(run => accepted(run) && endOf(run) > now)
  // 在跑的那一轮清单已经固定，放在它上面就是都跑完再执行；
  // 现在线上也是，但要真有在跑的：没有的话后端会一直等到下一次有任务跑完
  const onNow = source.grab === null && isNow(input, left)
  if (busy.some(run => onNow || (run.lane === lane && minute < endOf(run) + tail))) {
    return { kind: 'now', guide: now }
  }
  const hit = openRuns(input).find(run => minute > run.start - near && minute < endOf(run) + tail)
  if (!hit?.queueId) {
    const at = roundTo(left, stepOf(input), now)
    return { kind: 'place', target: { kind: 'at', lane, minute: at }, guide: at }
  }
  // 放在队列的哪一块上，都是整条跑完以后；旧队列最后一块可能在别的行
  const ends = runs
    .filter(
      run =>
        run.queueId === hit.queueId &&
        run.occurrence === hit.occurrence &&
        run.power === null &&
        run.start !== null
    )
    .map(endOf)
  return { kind: 'power', queueId: hit.queueId, guide: Math.max(...ends) }
}

function dropLoop(
  { lane, now, snap }: DropInput,
  source: Extract<DragSource, { kind: 'loop' }>,
  left: Minute
): DropResult {
  if (lane !== source.lane) return { kind: 'lane', lane, guide: source.start }
  // 拖后面哪一轮都是挪下次，前面几轮跟着
  const behind = source.start - source.first
  const next = roundTo(left - behind, snap ? 5 : 1, now)
  return { kind: 'next', next, guide: next + behind }
}

function dropItem(input: DropInput, left: Minute): DropResult {
  const { lane, minute, now, pxPerMinute, snap, shift, isFile } = input
  const runs = openRuns(input)
  const off = (run: TimelineRun) => Math.abs(left - endOf(run))
  const [near] = runs
    .filter(run => off(run) <= NEAR_PX / pxPerMinute)
    .sort((a, b) => off(a) - off(b))
  if (snap && near) return joinAfter(near)
  const hit = runs.find(run => minute > run.start && minute < endOf(run))
  if (hit?.itemId) {
    if (hit.start > now && minute < (hit.start + endOf(hit)) / 2) {
      return { kind: 'place', target: { kind: 'before', itemId: hit.itemId }, guide: hit.start }
    }
    return joinAfter(hit)
  }
  const last = runs.filter(run => endOf(run) <= left).at(-1)
  // 间隔最多存一天
  if (shift && last && left - endOf(last) <= DAY) {
    const gap = Math.max(1, Math.round(left - endOf(last)))
    return { kind: 'place', target: { kind: 'after', itemId: last.itemId ?? '', gap }, guide: left }
  }
  if (isFile && lane !== FILE_LANE) return { kind: 'refused', reason: 'row' }
  const at = roundTo(left, stepOf(input), now)
  return { kind: 'place', target: { kind: 'at', lane, minute: at }, guide: at }
}

/** 落点判定：松手会怎样。鼠标不在时间轴上的不用问它。 */
export function resolveDrop(input: DropInput): DropResult {
  const { source, lane, home, isFile, origin, minute, now, pxPerMinute, alt, hint } = input
  const near = NEAR_PX / pxPerMinute
  const fresh = source.grab === null
  const left = minute - (source.grab ?? NEW_PX / pxPerMinute)
  const onNow = fresh && isNow(input, left)
  // 脚本文件只能排上再跑，动作要看有没有在跑的，都不是马上开始
  if (onNow && source.kind === 'item' && !isFile) {
    return lane === home ? { kind: 'now', guide: now } : { kind: 'refused', reason: 'row' }
  }
  if (!alt && origin?.lane === lane && Math.abs(left - origin.at) <= near) {
    return { kind: 'still', guide: origin.at }
  }
  if (minute < now && !onNow) return { kind: 'refused', reason: 'past' }
  if (source.kind === 'power') return dropPower(input, left)
  const width = Math.max(hint?.length ?? 0, MIN_HINT_PX / pxPerMinute)
  if (
    fresh &&
    hint?.lane === lane &&
    minute >= hint.minute - near &&
    minute <= hint.minute + width
  ) {
    const target: DropTarget = { kind: 'at', lane, minute: hint.minute }
    return { kind: 'place', target, guide: hint.minute }
  }
  if (source.kind === 'loop' && !alt) return dropLoop(input, source, left)
  return dropItem(input, left)
}
