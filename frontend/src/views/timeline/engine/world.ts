import type {
  DayIndex,
  LiveItem,
  LiveWaiting,
  Minute,
  RunAccount,
  RoundInfo,
  RunState,
  SleepGap,
  StartupMode,
  TimelineFollow,
  TimelineItem,
  TimelineRun,
} from '../model/types'

/** 相差这么一点算同一时刻，时刻是小数，一路加下来会有误差。 */
export const EPS = 1e-6

export type Blocker = NonNullable<TimelineRun['blockedBy']>

export interface ProjectOptions {
  /** 预计跑几分钟 */
  estimateOf(item: TimelineItem | LiveItem): number
  /** 0 = 周一 */
  weekdayOf(day: DayIndex): number
  /** 有没有打开「定时唤醒」 */
  wakeEnabled: boolean
  /** 没指定账号的那几项实际跑哪些账号；不给就交回空数组 */
  usersOf?(item: TimelineItem): string[]
  /** 没开「允许并行托管」的；不给就当都开着 */
  takesTurns?(scriptId: string): boolean
}

export const isTurn = (
  { takesTurns }: ProjectOptions,
  { scriptId }: Pick<LiveItem, 'scriptId'>
): boolean => scriptId !== null && (takesTurns?.(scriptId) ?? false)

/** 受理时抄下来的一项。 */
export interface Step {
  /** 在这一轮里排第几 */
  position: number
  itemId: string | null
  scriptId: string | null
  file: string | null
  lane: string
  users: string[]
  accounts?: RunAccount[]
  /** 没开「允许并行托管」，和别的同样没开的一个个来 */
  takesTurns: boolean
  /** null = 每天都跑 */
  days: boolean[] | null
  estimate: number
  /** 还没开跑时写成什么 */
  state: RunState
}

/** 一条要往后推的队列，和后端的一一对应：夹着脚本文件的是好几条。停用的、行已经移除的不在里面。 */
export interface QueueState {
  index: number
  id: string
  /** 画面上是哪条；夹着脚本文件的都是第一段的 id */
  drawnAs: string
  steps: Step[]
  startup: StartupMode
  power: string | null
  powerDelay: number
  /** 循环间隔，0 = 不循环 */
  every: number
  /** 手动指定的下次，用掉以后是 null */
  next: Minute | null
  /** 循环上次受理的时刻，从它往后数 */
  base: Minute
  /** 间隔从跑完算起：跑着的时候不到点，跑完再数 */
  fromFinish: boolean
  /** 正跑着，用户又自己指定了下次：跑完不重新数 */
  pinned: boolean
  /** 接在哪条后面、隔几分钟 */
  follow: TimelineFollow | null
  /** 前一条是几点跑完的，这一次照它排的 */
  followFrom: Minute | null
  /** 循环和接在后面的一共推了几轮 */
  rounds: number
  /** 受理了、还没跑完的有几轮 */
  active: number
  /** 其中循环的有几轮 */
  looping: number
  lastEnd: Minute | null
  lastStartup: DayIndex | null
  /** 紧接在后面的几条，照后端的先后 */
  glued: QueueState[]
  /** 后面几段一共几块 */
  rest: number
  /** 每个星期几有哪几项要用桌面：自己的，和紧接在后面那一串的；用到了才算 */
  desks: Step[][]
  behind: Step[][]
}

/** 从第一段受理到最后一段跑完是一轮，几段共用一个。 */
export interface Root extends RoundInfo {
  /** 画面上是哪条队列，单独跑的为 null */
  queueId: string | null
  /** 第一段；单独跑的、队列已经不推了的为 null */
  queue: QueueState | null
  /** 在排队的那一次，取消时用 */
  waitingId: string | null
  /** 接了几段；别处建的能接成一圈，不能没完没了 */
  parts: number
}

/** 受理一次，就是后端的一个任务。 */
export interface Round {
  root: Root
  /** 单独跑的、队列已经不推了的为 null */
  queue: QueueState | null
  /** 后端是哪条队列，接在后面的看它 */
  partId: string | null
  taskId: string | null
  /** 受理那一刻是星期几，跑过零点也不变 */
  weekday: number
  steps: Step[]
  /** 整轮里，前面几段一共几块、这一段几块、全部几块 */
  offset: number
  size: number
  count: number
  power: string | null
  powerDelay: number
  loopFrom: Minute | null
  followFrom: Minute | null
  /** 手动停掉的：动作不做，接在后面的也不跑 */
  cancelled: boolean
  /** 受理之前排在谁后面，写在第一块上；live = 现在就在排着 */
  queued: Pick<Waiting, 'by' | 'live'> | null
  /** 轮到 steps 里的第几个 */
  at: number
  /** 占着桌面的那几项，和 steps 一一对应，不占的、放掉的为 null */
  desks: (Step | null)[]
  /** 替紧接在后面的那一串占着的 */
  behind: Step[]
}

export interface Entry {
  round: Round
  step: Step
  run: TimelineRun
  end: Minute
  /** 开跑前要依次拿到的：先是托管，再是轮流跑的那个名额、模拟器 */
  needs: string[]
  /** 已经拿到前几个 */
  got: number
}

/** 该开了，但同一个桌面上前一个还没跑完，还没受理。 */
export interface Waiting {
  kind: LiveWaiting['kind']
  root: Root
  /** 直接跑托管的为 null */
  queue: QueueState | null
  /** 只跑挑中的几项时是那几项，不给就是整条 */
  steps: Step[] | null
  offset: number
  planned: Minute
  /** 最近一次看的时候是谁占着 */
  by: Blocker | null
  /** 现在就在排着 */
  live: boolean
}
export interface SlotHit {
  at: Minute
  queue: QueueState
  slotId: string
  /** 只跑这一天的 */
  dated: boolean
}

export interface World {
  now: Minute
  options: ProjectOptions
  /** 界面上有的行；别的行也照样推，只是推算出来的不交回 */
  shown: Set<string>
  queues: QueueState[]
  /** 每条队列下一次循环到点的时刻，和 queues 一一对应 */
  loopDue: Float64Array
  /** 接在每条队列后面的，键是队列 id */
  followers: Map<string, QueueState[]>
  /** 全部循环一共推了几轮 */
  loops: number
  slots: SlotHit[]
  slotAt: number
  /** 托管、模拟器各由谁拿着：排头的拿着，后面的按先后等 */
  lines: Map<string, Entry[]>
  /** 在跑的，最先跑完的在最前（二叉堆） */
  running: Entry[]
  /** 推算开始时就已经受理了的 */
  taken: Round[]
  /** 每个桌面上还没跑完的几项，没轮到的也算 */
  desks: Map<string, Step[]>
  /** 在等桌面的，照后端开的先后 */
  waiting: Waiting[]
  /** 还有几轮没跑完 */
  busy: number
  /** 这一刻有没有跑完的，有才看要不要倒计时 */
  ended: boolean
  /** 最近跑完的那个 */
  last: Entry | null
  /** 登记了、等别的都跑完的动作 */
  pending: TimelineRun | null
  /** 登记它的是哪个托管 */
  pendingBy: Omit<Blocker, 'lane'>
  /** 正在倒计时的动作 */
  countdown: { run: TimelineRun; end: Minute } | null
  /** 睡到什么时候，Infinity = 等人开机 */
  asleepUntil: Minute | null
  runs: TimelineRun[]
  gaps: SleepGap[]
}

/** 交回一段。推算出来的、落在没有的行上的不画，已经受理的都画。 */
export function emit(world: World, run: TimelineRun): void {
  if (run.taskId !== null || world.shown.has(run.lane)) world.runs.push(run)
}
