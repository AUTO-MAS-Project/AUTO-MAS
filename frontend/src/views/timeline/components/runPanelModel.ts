import { DAY, dayOf, minuteOfDay, mod } from '../model/clock'
import { isScheduled } from '../model/edit'
import { enabledUsers, estimateFor, isAccepted, isBusy, isOver, isPlanned } from '../model/runRules'
import type {
  LiveTask,
  Minute,
  TimelineItem,
  TimelineQueue,
  TimelineRun,
  TimelineScript,
} from '../model/types'

/** 右上显示什么。只算词条和参数，翻译留给组件，切语言时才跟着变。 */
export interface Phrase {
  key: string
  named?: Record<string, string | number>
}

/** 时刻、行名这些怎么写成字，由组件给。 */
export interface PanelWords {
  /** 08:05 */
  time(minute: Minute): string
  /** 今天的只写时刻，别的日子带上哪天 */
  when(minute: Minute): string
  length(minutes: number): string
  lane(id: string): string
  /** 托管名、文件名 */
  target(of: { scriptId: string | null; file: string | null }): string
  power(signal: string): string
}

const P = 'core.timeline.panel.'
const phrase = (key: string, named?: Phrase['named']): Phrase => ({ key: P + key, named })

const FINISHED = new Set(['done', 'failed', 'stopped', 'skipped'])

/** 跑到第几项；只有一项的不写。 */
export function stepOf(task: LiveTask): string {
  const { count: total, offset, items } = task
  if (total < 2) return ''
  const done = offset + items.filter(item => FINISHED.has(item.state)).length
  return `${Math.min(done + 1, total)}/${total}`
}

/** 一个任务里现在看哪一项：在跑的，没有就看下一个要跑的。 */
export function focusRun(taskId: string, runs: readonly TimelineRun[]): TimelineRun | null {
  const own = runs.filter(run => run.taskId === taskId)
  return (
    own.find(run => run.state === 'running') ??
    own.find(run => run.state === 'waiting') ??
    own.find(run => run.state === 'next') ??
    own.at(-1) ??
    null
  )
}

/** 这一块在跑的那次，没有就是下一次。 */
export const upcomingRun = (
  itemId: string | null,
  runs: readonly TimelineRun[]
): TimelineRun | null => {
  const own = itemId === null ? [] : runs.filter(run => run.itemId === itemId)
  return own.find(isBusy) ?? own.find(run => run.state === 'plan') ?? null
}

interface PanelTabView {
  key: string
  run: TimelineRun
  /** 有好几项的写队列名；一项的为空，写托管名 */
  queueName: string
  step: string
  on: boolean
}

/** 在跑的一条一个页签，等着执行的关机也算一个；还在排队的点到了才有。 */
export function busyTabs(
  live: readonly LiveTask[],
  runs: readonly TimelineRun[],
  current: TimelineRun | null
): PanelTabView[] {
  const tasks = live.flatMap(task => {
    const run = focusRun(task.taskId, runs)
    if (!run) return []
    const step = stepOf(task)
    const on = current?.taskId === task.taskId
    return [{ key: task.taskId, run, queueName: step ? task.name : '', step, on }]
  })
  const powers = runs.filter(
    run =>
      run.power !== null &&
      (run.state === 'running' || run.state === 'waiting') &&
      !live.some(task => task.taskId === run.taskId)
  )
  return [
    ...tasks,
    ...powers.map(run => ({
      key: run.key,
      run,
      queueName: '',
      step: '',
      on: current?.key === run.key,
    })),
  ]
}

/** 这一轮里的每一项，最后是完成后的动作。 */
export function roundOf(run: TimelineRun, runs: readonly TimelineRun[]): TimelineRun[] {
  const round = runs.filter(other => other.round === run.round)
  return round.length ? round.sort((a, b) => a.index - b.index) : [run]
}

interface StateTag {
  text: Phrase
  color: 'processing' | 'success' | 'error' | 'warning' | 'default'
}

/** 状态标签。时刻已经过了的计划不会有，所以计划总是写几点。 */
export function stateTag(run: TimelineRun, now: Minute, words: PanelWords): StateTag {
  const start = run.start ?? run.due
  const tag = (color: StateTag['color'], key: string, named?: Phrase['named']): StateTag => ({
    text: phrase('state.' + key, named),
    color,
  })
  if (isPlanned(run)) {
    if (run.state === 'skipped') return tag('default', 'skipped')
    return dayOf(start) === dayOf(now)
      ? tag('default', 'plan', { time: words.time(start) })
      : tag('default', 'at', { time: words.when(start) })
  }
  if (run.power !== null) {
    if (run.state === 'running') return tag('processing', 'countdown')
    if (run.state === 'waiting') return tag('warning', 'waitAll')
    if (run.state === 'done') return tag('success', 'executed')
    if (run.state === 'stopped') return tag('default', 'cancelled')
  }
  switch (run.state) {
    case 'running':
      return tag('processing', 'running')
    case 'waiting':
      return tag('warning', 'queued')
    case 'next':
      return tag('default', 'next', { time: words.time(start) })
    case 'done':
      return tag('success', 'done')
    case 'failed':
      return tag('error', 'failed')
    case 'stopped':
      return tag('default', 'stopped')
    default:
      return tag('error', 'skipped')
  }
}

/** 眼下没有可画的一次：为什么没有。waitBoot = 后面关着机，等人开。 */
export function idleNote(queue: TimelineQueue | null, waitBoot: boolean): Phrase {
  if (!queue || !isScheduled(queue)) return phrase('idle.loose')
  if (queue.paused) return phrase('idle.paused')
  const timed = queue.loop !== null || queue.slots.some(slot => slot.enabled)
  if (timed && waitBoot) return { key: 'core.timeline.lane.waitBoot' }
  return phrase(!timed && queue.startup !== 'Never' ? 'idle.startup' : 'idle.none')
}

/** 到点了没能马上跑，是在等谁；或者怎么没跑完。没开并行的、整条一起等的，占着的可能是别的行。 */
export function waitReason(run: TimelineRun, words: PanelWords): Phrase | null {
  if (run.interrupted) return phrase('why.interrupted')
  const by = run.blockedBy
  if (!by) return null
  const start = run.start === null ? '' : words.time(run.start)
  const named = {
    name: words.target(by),
    lane: words.lane(by.lane),
    power: run.power === null ? '' : words.power(run.power),
    due: words.time(run.due),
    start,
  }
  const pick = (key: string) => phrase('why.' + key, named)
  if (run.power !== null) return pick(start ? 'powerAt' : 'power')
  if (run.state === 'waiting') {
    if (by.lane !== run.lane) return pick(start ? 'elsewhereAt' : 'elsewhere')
    return pick(start ? 'waitingAt' : 'waiting')
  }
  if (run.start === null || run.state === 'skipped') return pick('kept')
  return pick(isOver(run) || run.state === 'running' ? 'waited' : 'willWait')
}

export interface AccountRow {
  id: string
  name: string
  tag: StateTag | null
  /** 用了几分钟；没开始的为 null */
  minutes: number | null
}

const USER_TAGS: Record<string, StateTag['color']> = {
  等待: 'default',
  运行: 'processing',
  完成: 'success',
  异常: 'error',
  已取消: 'default',
  跳过: 'default',
}
const USER_KEYS: Record<string, string> = {
  等待: 'pending',
  运行: 'running',
  完成: 'done',
  异常: 'failed',
  已取消: 'stopped',
  跳过: 'skipped',
}

/** 停下一个任务时，没轮到的账号停在「等待」，正在跑的有的停在原地、有的记成异常，得看这一项的结果改口。 */
function userTag(status: string, run: TimelineRun): StateTag | null {
  const over = isOver(run)
  if (over && status === '等待') return { text: phrase('state.notRun'), color: 'default' }
  if (over && (status === '运行' || (run.state === 'stopped' && status === '异常')))
    return { text: phrase('state.stopped'), color: 'default' }
  const key = USER_KEYS[status]
  return key ? { text: phrase('state.' + key), color: USER_TAGS[status] } : null
}

/** 这一项的账号，各自跑到哪了、用了多久；还没受理的只列名字。 */
export function accountRows(
  run: TimelineRun,
  script: TimelineScript | undefined,
  now: Minute
): AccountRow[] {
  if (run.accounts) {
    const until = isOver(run) ? (run.end ?? now) : now
    return run.accounts.map(({ id, name, status, start, end }) => ({
      id,
      name,
      tag: userTag(status, run),
      minutes: start === null ? null : Math.max(0, (end ?? until) - start),
    }))
  }
  const tag: StateTag = {
    text: phrase(run.state === 'skipped' ? 'state.notRun' : 'state.pending'),
    color: 'default',
  }
  return run.users.map(id => ({
    id,
    name: script?.users.find(user => user.id === id)?.name ?? id,
    tag,
    minutes: null,
  }))
}

/** 勾上、去掉一个；全勾上存成 null。 */
export function togglePick(
  picks: readonly string[] | null,
  id: string,
  script: TimelineScript
): string[] | null {
  const all = enabledUsers(script)
  const next = all.filter(user => (picks === null || picks.includes(user)) !== (user === id))
  return next.length === all.length ? null : next
}

interface Fact {
  label: Phrase
  /** 字符串照写，词条再翻译 */
  value: string | Phrase
  /** 行的颜色块 */
  lane?: string
}

const fact = (label: string, value: Fact['value'], lane?: string): Fact => ({
  label: phrase('fact.' + label),
  value,
  lane,
})

function triggerFact(run: TimelineRun, follow: RunFactsInput['follow'], words: PanelWords): Fact {
  if (run.trigger === 'cycle' && follow) return fact('trigger', phrase('trigger.follow', follow))
  if (run.trigger !== 'timed') return fact('trigger', phrase('trigger.' + run.trigger))
  return fact(
    'trigger',
    phrase('trigger.timed', { time: words.time(run.planned ?? run.occurrence) })
  )
}

function timeFacts(run: TimelineRun, now: Minute, words: PanelWords): Fact[] {
  const { start, end } = run
  const over = isOver(run)
  const began = over || run.state === 'running'
  const facts: Fact[] = []
  if (start === null) facts.push(fact('due', words.when(run.due)))
  // 准点开始的，和「触发」是同一个时间，不写两遍
  else if (began || run.trigger !== 'timed' || Math.floor(start) !== Math.floor(run.occurrence))
    facts.push(fact(began ? 'started' : 'startAt', words.when(start)))
  if (over && end !== null) facts.push(fact('ended', words.time(end)))
  else if (start !== null)
    facts.push(fact('endAt', words.time(Math.max(start + run.estimate, now))))
  return facts
}

interface RunFactsInput {
  now: Minute
  queue: TimelineQueue | null
  /** 接在谁后面、隔几分钟；不是接着跑的为 null */
  follow: { name: string; minutes: number } | null
  runs: readonly TimelineRun[]
  /** 有历史用时；没有的不写预计结束 */
  estimated: boolean
}

/** 账号下面那几行：在哪跑、怎么触发、几点到几点。 */
export function runFacts(
  run: TimelineRun,
  { now, queue, follow, runs, estimated }: RunFactsInput,
  words: PanelWords
): Fact[] {
  const next =
    queue?.loop &&
    runs.find(
      other => other.itemId === run.itemId && isPlanned(other) && other.occurrence > run.occurrence
    )
  return [
    ...(run.file ? [fact('file', run.file)] : []),
    ...(run.power === null
      ? [fact('lane', words.lane(run.lane), run.lane), triggerFact(run, follow, words)]
      : []),
    ...(run.state === 'skipped' && isPlanned(run) ? [] : timeFacts(run, now, words)).filter(
      entry => estimated || entry.label.key !== P + 'fact.endAt'
    ),
    ...(next ? [fact('nextRound', words.when(next.start ?? next.due))] : []),
  ]
}

/** 正在挑账号：在哪跑、要多久、下次什么时候。 */
export function pickFacts(
  script: TimelineScript,
  picks: readonly string[] | null,
  next: string | Phrase | null,
  words: PanelWords
): Fact[] {
  const minutes = estimateFor(script, picks)
  const estimate =
    picks?.length === 0 ? '—' : minutes === null ? phrase('neverRan') : words.length(minutes)
  return [
    script.lane === null
      ? fact('lane', phrase('noDevice'))
      : fact('lane', words.lane(script.lane), script.lane),
    fact('estimate', estimate),
    ...(next === null ? [] : [fact('next', next)]),
  ]
}

/** 选中了脚本文件，眼下没有哪一次可看。 */
export const fileFacts = (
  { file, lane }: TimelineItem,
  estimate: number | null,
  words: PanelWords
): Fact[] => [
  fact('file', file ?? ''),
  fact('lane', words.lane(lane), lane),
  fact('estimate', estimate === null ? phrase('neverRan') : words.length(estimate)),
]

/** 日志看哪一次：选中的这一次；还没跑的、还在排队的看它上次跑的。 */
export function logRun(
  run: TimelineRun | null,
  target: { itemId: string | null; scriptId: string | null },
  runs: readonly TimelineRun[]
): TimelineRun | null {
  if (run && !isPlanned(run) && (isAccepted(run) || run.power !== null)) return run
  const over = runs.filter(other => isOver(other) && other.start !== null && other.power === null)
  return (
    over.filter(other => target.itemId !== null && other.itemId === target.itemId).at(-1) ??
    over.filter(other => target.scriptId !== null && other.scriptId === target.scriptId).at(-1) ??
    null
  )
}

/** 日志每行开头的时刻，前面最多有日期和级别；正文里写的用时不算。 */
const LINE_TIME = /^[ -~]{0,40}?(?<![\d:.])([01]\d|2[0-3]):([0-5]\d):([0-5]\d)/

/** 那一刻写到日志的第几行；日志里没有时刻就从头看。 */
export function lineAt(log: string, start: Minute, at: Minute): number {
  let found = 1
  for (const [index, line] of log.split('\n').entries()) {
    const time = LINE_TIME.exec(line)
    if (!time) continue
    const [hour, minute, second] = time.slice(1).map(Number)
    const written = hour * 60 + minute + second / 60
    // 跨过零点的，离开始近的那一天才对
    const gap = mod(written - minuteOfDay(start) + DAY / 2, DAY) - DAY / 2
    if (start + gap > at) break
    found = index + 1
  }
  return found
}

/** 加一个时间：离现在至少二十分钟的半点。 */
export const nextHalfHour = (now: Minute): Minute => Math.ceil((now + 20) / 30) * 30

/** 默认接在谁后面：同一行里画在它前面最近的那一块。 */
export function defaultJoin(
  item: TimelineItem,
  start: Minute,
  targets: readonly TimelineItem[],
  runs: readonly TimelineRun[]
): TimelineItem | null {
  const before = runs
    .filter(run => run.lane === item.lane && run.start !== null && run.start < start)
    .sort((a, b) => (b.start ?? 0) - (a.start ?? 0))
  for (const run of before) {
    const target = targets.find(other => other.id === run.itemId)
    if (target) return target
  }
  return targets[0] ?? null
}
