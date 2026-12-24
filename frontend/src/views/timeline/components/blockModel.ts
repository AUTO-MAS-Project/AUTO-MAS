import { DAY, wholeMinutes } from '../model/clock'
import { isAccepted, isBlocked, isBusy, isDrawn, isOver } from '../model/runRules'
import type { Minute, SleepGap, TimelineLoop, TimelineQueue, TimelineRun } from '../model/types'
import { endOf, GLUE, startOf, WHOLE } from './roundMarks'
import type { Glue, RoundHead, Seat } from './roundMarks'

type Translate = (key: string, named?: Record<string, unknown>) => string

const NAME_PX = 13.5
const NOTE_PX = 12

/** 块上面留的空、上下一共留的空、同时跑的两层之间的缝 */
const TOP = 5
const MARGIN = 13
const SPLIT = 2
/** 一层矮过这么多放不下字；再高一些才放得下图标 */
const TEXT_LEAST = 13
const PICTURE_LEAST = 20
/** 再窄图标也看不清了，只剩一条；五分钟的脚本文件还看得到 */
const ICON_LEAST = 15

/** 斜纹露出来这么宽才放得下沙漏 */
const GLASS_LEAST = 34

/** 间隔那几个字两边一共留多少，循环的前面还有图标 */
const LINK_PAD = { loop: 50, gap: 26 } as const

/** 估一段字有多宽，决定块里放得下什么：量真实宽度要先画出来，块一多就卡。 */
const textWidth = (text: string, px: number): number =>
  [...text].reduce((sum, char) => {
    if (char > '\u2e80') return sum + px
    return sum + (' ·:'.includes(char) ? px * 0.32 : px * 0.57)
  }, 0)

export type BlockIcon =
  | 'clock'
  | 'link'
  | 'sync'
  | 'startup'
  | 'once'
  | 'play'
  | 'wait'
  | 'done'
  | 'stopped'
  | 'failed'

export interface BlockLink {
  /** 两轮循环之间，还是隔几分钟接在另一条后面 */
  kind: 'loop' | 'gap'
  x: number
  width: number
  text: string
  /** 字放在哪，0 = 放不下 */
  label: number
}

export interface BlockView {
  /** 同一项的第几次：改了时间还是同一块，才能滑过去 */
  id: string
  run: TimelineRun
  shape: 'run' | 'power'
  /** 画在几点 */
  at: Minute
  x: number
  width: number
  /** 同一行里同时跑的几块上下错开 */
  y: number
  height: number
  /** 左边滚出去的那一截，字往右让 */
  pad: number
  name: string
  note: string
  noteIcon: BlockIcon | null
  picture: boolean
  /** 右边的结果图标 */
  mark: BlockIcon | null
  /** 从左边填到现在的宽度 */
  filled: number | null
  /** 预计的账号分段 */
  cuts: number[]
  link: BlockLink | null
  /** 到点没能开跑，从到点那一刻占着的斜纹 */
  ghost: { x: number; width: number; label: number } | null
  /** 块后面的字：睡到几点 */
  tail: string
  classes: string[]
  /** 循环越攒越多，后面还排着几轮 */
  piled: boolean
  /** 已经受理、在排队的这一轮，改不了 */
  sealed: boolean
  draggable: boolean
  resizable: boolean
  /** 窄到只剩一条：不算字，画一个空元素就行，读屏念的等焦点到了再算 */
  bare: boolean
  label: string
}

export interface BlockEnv {
  t: Translate
  /** 08:05；when 不是今天的带上哪天 */
  time(minute: Minute): string
  when(minute: Minute): string
  stateOf(run: TimelineRun): string
  now: Minute
  scale: number
  laneHeight: number
  /** 看得见的那一段，相对这一周的开头 */
  left: number
  width: number
  weekEnd: Minute
  x(minute: Minute): number
  nameOf(run: Pick<TimelineRun, 'scriptId' | 'file'>): string
  /** 没跑过的，几点完不知道 */
  isFresh(run: TimelineRun): boolean
  /** 停用的队列也画，淡一些 */
  isPaused(run: TimelineRun): boolean
  queueOf(run: TimelineRun): TimelineQueue | undefined
  headOf(run: TimelineRun): RoundHead | undefined
  idOf(run: TimelineRun): string
  /** 圈着的那一块 */
  selectedKey: string | null
  selectedItemId: string | null
  dragging: ReadonlySet<string>
  glued: Glue
  /** 同一行里和别的同时跑的，占哪一层 */
  seats: ReadonlyMap<string, Seat>
  gaps: readonly SleepGap[]
}

/** 每隔多久一次：从上次开始算，还是从上次跑完算。 */
export const everyText = ({ every, anchor }: TimelineLoop, t: Translate): string =>
  t(`core.timeline.block.${anchor === 'finish' ? 'everyAfter' : 'every'}`, { n: every })

const seatOf = (run: TimelineRun, env: BlockEnv): Seat => env.seats.get(run.key) ?? WHOLE

/** 一层有多高；只有一层的就是整行。 */
const heightOf = ({ rows }: Seat, { laneHeight }: BlockEnv): number =>
  Math.floor((laneHeight - MARGIN + SPLIT) / rows) - SPLIT

function baseView(run: TimelineRun, env: BlockEnv): BlockView {
  const seat = seatOf(run, env)
  const height = heightOf(seat, env)
  return {
    id: env.idOf(run),
    run,
    shape: 'run',
    at: startOf(run),
    x: 0,
    width: 0,
    y: TOP + seat.row * (height + SPLIT),
    height,
    pad: 0,
    name: '',
    note: '',
    noteIcon: null,
    picture: false,
    mark: null,
    filled: null,
    cuts: [],
    link: linkOf(run, env),
    ghost: ghostOf(run),
    tail: '',
    classes: [run.state],
    piled: pileOf(run, env) > 0,
    sealed: isBusy(run),
    draggable: run.state === 'plan',
    resizable: false,
    bare: false,
    label: '',
  }
}

/** 读屏念的：叫什么、什么状态、几点到几点。 */
export function blockLabel(run: TimelineRun, env: BlockEnv): string {
  const open = run.power !== null || (env.isFresh(run) && !isOver(run))
  const until = open ? '' : ` – ${env.time(endOf(run))}`
  return [env.nameOf(run), env.stateOf(run), env.time(startOf(run)) + until].join(', ')
}

/** 这一轮开跑的时候，后面还攒着几轮，写在代表它的那一块上。 */
function pileOf(run: TimelineRun, env: BlockEnv): number {
  const head = env.headOf(run)
  return head?.lead === run && !isOver(run) ? head.piled : 0
}

function flags(run: TimelineRun, env: BlockEnv): string[] {
  const selected = env.selectedKey === run.key
  const peer = !selected && run.itemId !== null && env.selectedItemId === run.itemId
  const held = run.itemId ?? `${run.queueId}/power`
  return [
    selected && 'selected',
    peer && 'peer',
    env.dragging.has(held) && !isAccepted(run) && 'moving',
    env.isPaused(run) && 'dim',
    env.glued.left.has(run.key) && 'glue-left',
    env.glued.right.has(run.key) && 'glue-right',
  ].filter(value => value !== false)
}

/** 两轮循环之间，从上一轮跑完画到这一轮到点；隔几分钟接上的，从前一条跑完画起。 */
function linkOf(run: TimelineRun, env: BlockEnv): BlockLink | null {
  const head = env.headOf(run)
  const queue = env.queueOf(run)
  if (!queue || head?.lead !== run || head.due <= env.now) return null
  const { loop, follow } = queue
  let from: Minute
  if (follow && head.followFrom !== null) from = head.followFrom
  else if (loop && head.loopFrom !== null) {
    from = head.loopFrom
    // 睡着顺延的那一轮不画，那段已经压暗了
    if (head.due - from > loop.every + 1) return null
    for (const { until } of env.gaps)
      if (until !== null && until < run.due) from = Math.max(from, until)
  } else return null
  const width = (run.due - from) * env.scale
  if (width < 6) return null
  const kind = follow ? 'gap' : 'loop'
  const words = () =>
    follow ? env.t('core.timeline.block.gap', { n: follow.minutes }) : everyText(loop!, env.t)
  // 放不下字的不算
  const text = width < LINK_PAD[kind] ? '' : words()
  return { kind, x: env.x(from), width: width - 2, text, label: 0 }
}

/** 到点了没能马上跑。 */
const isLate = (run: TimelineRun): boolean =>
  run.blockedBy !== null &&
  (run.state === 'waiting' || (run.start !== null && run.start - run.due >= GLUE))

/**
 * 占着它的在别的行，这一行上看不出它在等，从到点那一刻起用斜纹占住；
 * 在同一行的，前面那块就在旁边，写等到几点就行。多宽在 placeGhost 里定。
 */
function ghostOf(run: TimelineRun): BlockView['ghost'] {
  if (!isLate(run) || run.start === null) return null
  if (run.power === null && run.blockedBy?.lane === run.lane) return null
  return { x: 0, width: 0, label: 0 }
}

function powerBlock(run: TimelineRun, env: BlockEnv): BlockView {
  const view = baseView(run, env)
  const { scale } = env
  const name = env.nameOf(run)
  const wide = powerWidth(name, env.time(view.at))
  const drawn = (endOf(run) - view.at) * scale - 2
  return {
    ...view,
    shape: 'power',
    x: env.x(view.at),
    width: scale >= 1 ? Math.max(wide, drawn) : scale >= 0.45 ? 26 : 5,
    name,
    note: env.time(view.at),
    classes: ['power', run.state, isBlocked(run) ? 'dim' : '', ...flags(run, env)].filter(Boolean),
    label: blockLabel(run, env),
  }
}

/** 动作那一块要写全名字和时刻的宽度。 */
const powerWidth = (name: string, time: string) =>
  Math.max(textWidth(name, NAME_PX) + 20, textWidth(time, NOTE_PX)) + 22

const MARKS: Partial<Record<TimelineRun['state'], BlockIcon>> = {
  done: 'done',
  stopped: 'stopped',
  failed: 'failed',
  skipped: 'failed',
}

function triggerIcon(run: TimelineRun, late: boolean, env: BlockEnv): BlockIcon {
  const isFirst = env.headOf(run)?.first === run
  if (run.trigger === 'manual' && isFirst) return 'play'
  if (late) return 'wait'
  const queue = env.queueOf(run)
  // 接在别的后面、又自己有定时的，到点来的那一场照样画定时
  if (!isFirst || (queue?.follow && run.slotId === null)) return 'link'
  if (run.trigger === 'cycle') return 'sync'
  if (run.trigger === 'startup') return 'startup'
  const slot = queue?.slots.find(({ id }) => id === run.slotId)
  return slot && slot.once !== null ? 'once' : 'clock'
}

/** 块上那行小字，从长到短，放得下哪个用哪个。 */
function notesOf(run: TimelineRun, late: boolean, env: BlockEnv): string[] {
  const { t, now } = env
  const at = startOf(run)
  const fresh = env.isFresh(run)
  const start = env.time(at)
  const minutes = (n: number) =>
    t('core.timeline.panel.length.minutes', { minutes: wholeMinutes(n) })
  if (run.state === 'running') {
    const ran = wholeMinutes(now - at)
    const over = Math.round(now - at - run.estimate)
    if (fresh) return [t('core.timeline.block.ran', { n: ran }), minutes(ran), start]
    if (over > 0) return [t('core.timeline.block.over', { n: over }), start]
    return [t('core.timeline.block.progress', { n: ran, total: run.estimate }), start]
  }
  if (run.state === 'failed' || run.state === 'stopped') {
    return [`${start} · ${env.stateOf(run)}`, start]
  }
  if (late && !isOver(run)) return lateNotes(run, env)
  if (run.state === 'done') return [`${start} · ${minutes(endOf(run) - at)}`, start]
  if (fresh) return [`${start} · ${t('core.timeline.block.neverRun')}`, start]
  return [`${start} · ${minutes(run.estimate)}`, start]
}

/** 已经在等的写等谁，还没到点的写会等到几点；循环一轮轮攒着的，写后面还有几轮。 */
function lateNotes(run: TimelineRun, env: BlockEnv): string[] {
  const { t } = env
  const start = env.time(startOf(run))
  const until = t('core.timeline.block.until', { time: start })
  const piled = pileOf(run, env)
  const more = piled ? t('core.timeline.block.piled', { n: piled }) : ''
  const by = run.state === 'waiting' ? run.blockedBy : null
  const who = by ? t('core.timeline.block.waitFor', { name: env.nameOf(by) }) : ''
  const first = who || more
  const notes = [[who, until, more], [first, until], [first], [until], [start]]
  return notes.map(parts => parts.filter(Boolean).join(' · ')).filter(Boolean)
}

/** gap 是到后面那一块还有多宽 */
function taskBlock(run: TimelineRun, env: BlockEnv, gap: number): BlockView {
  const view = baseView(run, env)
  const { scale, now, left } = env
  const { state } = run
  const { at, height } = view
  const end = endOf(run)
  const x = env.x(at)
  // 几秒就报错的，照真实长度画看不见；画宽了也不盖住后面的，马上又跑的那次才点得到
  const least = state === 'failed' ? Math.min(26, 30 * scale, Math.max(3, gap)) : 3
  const width = Math.max(least, (end - at) * scale - (env.glued.right.has(run.key) ? 1 : 2))
  const pad = x < left && x + width > left + 40 ? left - x : 0
  const place = {
    x,
    // 没开跑就失败的也要看得见
    width: run.start === null && state !== 'failed' ? 0 : width,
    pad,
    draggable: state === 'plan' && run.itemId !== null,
  }
  const half = seatOf(run, env).rows > 1
  const looks = [
    state,
    ...flags(run, env),
    half && 'half',
    height < PICTURE_LEAST && 'thin',
  ].filter(value => value !== false)
  if (width - pad < ICON_LEAST && state !== 'running') {
    return { ...view, ...place, classes: [...looks, 'tiny'], bare: true }
  }
  const name = env.nameOf(run)
  const late = isLate(run)
  const fresh = env.isFresh(run)
  const upcoming = state === 'plan' || state === 'next'
  const within = state === 'running' && run.start !== null && now < run.start + run.estimate
  const guess = fresh && width > 70 && (upcoming || within)

  // 放得下图标加名字就都放，放不下留名字，再窄只留图标；和别的错开着的只够写一行
  const iconWidth = !half ? 40 : height >= PICTURE_LEAST ? 26 : 0
  const visible = width - pad - (guess ? 8 : 0)
  const nameWidth = textWidth(name, NAME_PX)
  const tall = height >= TEXT_LEAST
  const full = visible >= nameWidth + 20 + iconWidth + (state === 'running' && fresh ? 20 : 0)
  const titled = tall && (full || visible >= nameWidth + 20)
  const mark = tall && full && visible >= nameWidth + 96 ? (MARKS[state] ?? null) : null
  const room = visible - 20 - (full ? iconWidth : 0) - (mark ? 24 : 0) - (half ? nameWidth + 9 : 0)
  const notes = notesOf(run, late, env)
  const withIcon = notes.find(note => textWidth(note, NOTE_PX) + 17 <= room)
  const bare = notes.at(-1) ?? ''
  const note = withIcon ?? (textWidth(bare, NOTE_PX) <= room ? bare : '')

  const users = run.users.length
  const cuts =
    width > 84 && users > 1 && !isOver(run) && run.start !== null
      ? run.users.slice(1).map((_, i) => ((i + 1) * run.estimate * scale) / users)
      : []
  return {
    ...view,
    ...place,
    name: titled ? name : '',
    note: titled ? note : '',
    noteIcon: titled && withIcon !== undefined ? triggerIcon(run, late, env) : null,
    picture: height >= PICTURE_LEAST && (full || (!titled && visible >= ICON_LEAST)),
    mark,
    filled: state === 'running' ? Math.min(width, (now - at) * scale) : null,
    cuts,
    classes: [
      ...looks,
      guess ? 'guess' : '',
      !titled && visible >= ICON_LEAST ? 'small' : '',
      visible < ICON_LEAST ? 'tiny' : '',
    ].filter(Boolean),
    // 脚本文件没有地方存预计
    resizable: place.draggable && run.file === null,
    label: blockLabel(run, env),
  }
}

type Span = readonly [number, number]

/** 从 low 到 high 没被块盖住的几段。 */
function holes(low: number, high: number, blocks: readonly BlockView[]): Span[] {
  const taken = blocks
    .filter(block => block.width > 0 && block.x < high && block.x + block.width > low)
    .map((block): Span => [block.x, block.x + block.width])
    .sort((a, b) => a[0] - b[0])
  const out: Span[] = []
  let at = low
  for (const [a, b] of [...taken, [high, high] as const]) {
    if (a > at) out.push([at, a])
    at = Math.max(at, b)
  }
  return out
}

const widest = (spans: Span[]): Span =>
  spans.reduce((a, b) => (b[1] - b[0] > a[1] - a[0] ? b : a), [0, 0] as Span)

/** 动作后面要是挤，先去掉字，再缩成一条；空着就写睡到几点。 */
function fitPower(block: BlockView, others: readonly BlockView[], env: BlockEnv): void {
  const next = others.filter(other => other !== block && other.x > block.x + 1)
  const room = Math.min(Infinity, ...next.map(other => other.x - block.x - 3))
  const wide = powerWidth(block.name, block.note)
  const most = room >= wide ? block.width : room >= 26 ? 26 : room
  block.width = Math.max(3, Math.min(block.width, most))
  if (block.width < wide) {
    block.name = block.note = ''
    block.classes.push(block.width >= 20 ? 'small' : 'tiny')
  }
  const gap = env.gaps.find(({ from }) => Math.abs(from - endOf(block.run)) < GLUE)
  if (!gap) return
  const text =
    gap.until === null
      ? env.t('core.timeline.block.asleepUntilBoot')
      : env.t('core.timeline.block.asleepUntil', {
          time: gap.until - gap.from < DAY ? env.time(gap.until) : env.when(gap.until),
        })
  if (room >= block.width + textWidth(text, NOTE_PX) + 24) block.tail = text
}

/** 间隔的字放在露出来的最宽那一段正中，放不下就不写。 */
function placeLink(
  link: BlockLink,
  { y, height }: BlockView,
  blocks: readonly BlockView[],
  env: BlockEnv
): void {
  const low = Math.max(link.x, env.left)
  const high = Math.min(link.x + link.width, env.left + env.width)
  const level = blocks.filter(other => other.y < y + height && y < other.y + other.height)
  const [a, b] = height < PICTURE_LEAST ? [0, 0] : widest(holes(low, high, level))
  const need = textWidth(link.text, NOTE_PX) + LINK_PAD[link.kind]
  link.label = link.text && b - a >= need ? (a + b) / 2 - link.x : 0
}

/** 斜纹从到点那一刻、同一层上前一块跑完（clear）画起，沙漏放在露出来的那一段正中。 */
function placeGhost(
  { run, y, at }: BlockView,
  clear: Minute,
  others: readonly BlockView[],
  env: BlockEnv
): BlockView['ghost'] {
  const from = Math.max(run.due, clear)
  const [x, width] = [env.x(from), (at - from) * env.scale]
  if (width < 3) return null
  // 伸到块的圆角底下
  const ghost = { x, width: width + 10, label: 0 }
  if (width < GLASS_LEAST) return ghost
  // 别的队列这次不做的动作也画在这一段里
  const level = others.filter(other => other.y === y)
  const [a, b] = widest(holes(x, x + width, level))
  return b - a < GLASS_LEAST ? ghost : { ...ghost, label: (a + b) / 2 - x }
}

function gapAfter(run: TimelineRun, later: readonly TimelineRun[], env: BlockEnv): number {
  const { row } = seatOf(run, env)
  const next = later.find(
    one => isDrawn(one) && startOf(one) > startOf(run) && seatOf(one, env).row === row
  )
  return next ? (startOf(next) - startOf(run)) * env.scale - 1 : Infinity
}

/** 一行上看得见的块。 */
export function laneBlocks(runs: readonly TimelineRun[], env: BlockEnv): BlockView[] {
  const margin = 40 / env.scale
  const from = env.weekEnd - 7 * DAY + env.left / env.scale - margin
  const to = from + env.width / env.scale + margin * 2
  const blocks: BlockView[] = []
  for (const [i, run] of runs.entries()) {
    if (!isDrawn(run)) continue
    const head = env.headOf(run)
    const starts = Math.min(run.due, head?.loopFrom ?? Infinity, head?.followFrom ?? Infinity)
    const ends = Math.max(run.due, endOf(run))
    const wide = run.power === null ? 0 : 90 / env.scale
    if (ends + wide < from || starts > to) continue
    const gap = run.state === 'failed' ? gapAfter(run, runs.slice(i + 1), env) : Infinity
    blocks.push(run.power === null ? taskBlock(run, env, gap) : powerBlock(run, env))
  }
  for (const block of blocks) if (block.shape === 'power') fitPower(block, blocks, env)
  for (const { x, width, tail } of blocks) {
    if (!tail) continue
    // 虚线让开「到几点」那几个字
    const end = x + width + 16 + textWidth(tail, NOTE_PX)
    for (const { link } of blocks) {
      if (!link || link.x >= end || link.x + link.width <= x + width) continue
      link.width = Math.max(0, link.x + link.width - end)
      link.x = end
    }
  }
  // 块是按开跑的先后排的，每一层上前面的跑到几点，一路往后记
  const clear = new Map<number, Minute>()
  let passed = 0
  for (const block of blocks) {
    for (; blocks[passed].at < block.at; passed++) {
      const { y, run } = blocks[passed]
      clear.set(y, Math.max(clear.get(y) ?? -Infinity, endOf(run)))
    }
    if (block.link) placeLink(block.link, block, blocks, env)
    if (block.ghost) {
      block.ghost = placeGhost(block, clear.get(block.y) ?? -Infinity, blocks, env)
    }
  }
  return blocks
}
