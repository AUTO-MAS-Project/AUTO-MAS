/**
 * 时间轴内部的数据形状。推算、编辑、写回和画面都用这一套，不直接摆弄接口返回。
 *
 * 时刻一律是「基准日本地 00:00 起的分钟数」，可以是负数和小数，换算见 clock.ts。
 * 队列、队列项、定时沿用后端的 QueueConfig / QueueItem / TimeSet，这里只留时间轴用得到的字段。
 */
import type { SavedItem, SavedQueue, TimeSetInfo } from './queueFields'

export type Minute = number

/** 基准日起第几天，今天是 0。 */
export type DayIndex = number

export type LaneKind = 'desktop' | 'session' | 'emulator' | 'background'

/**
 * 一行 = 一个能跑任务的地方。同一台模拟器同一刻只跑一个；前台和会话上的排队等；
 * 后台，还有前台、会话上启动时触发的，撞上了就是一起跑。
 */
export interface Lane {
  /** main 主桌面；desktop 桌面分身；user:<会话>；emu:<设备 uid>；bg:<序号> */
  id: string
  kind: LaneKind
  name: string
}

export interface TimelineUser {
  id: string
  name: string
  /** 没启用的账号灰着、不能勾 */
  enabled: boolean
}

/** 左上的一个托管。 */
export interface TimelineScript {
  id: string
  name: string
  /** 配置类型名，图标和类型标签由它查 */
  type: string
  users: TimelineUser[]
  /** 默认放哪一行；要用模拟器却没选哪一台时为 null */
  lane: string | null
  /** 能放的行；选了模拟器的只有那一台 */
  lanes: string[]
  /** 没开「允许并行托管」：和别的同样没开的，不管在哪一行都一个个来 */
  takesTurns: boolean
  /** 近几次跑成的用时中位数（分钟），按启用的账号全跑一遍算；没跑成过为 null */
  estimate: number | null
}

/** 一个定时，对应 TimeSet。 */
export interface TimelineSlot {
  id: string
  /** 当天第几分钟 */
  minute: number
  /** 周一在前，共七个 */
  days: boolean[]
  /** 只跑这一次：基准日起第几天，这时不看 days；null = 按星期。跑完、过期后由后端删掉 */
  once: DayIndex | null
  enabled: boolean
  /** 读出来时的原样，写回时没改的照它写；复制、挪动时一起带着 */
  saved?: TimeSetInfo
}

/** 脚本文件是队列的运行前脚本还是运行后脚本。 */
export type FileRole = 'before' | 'after'

/** 夹着脚本文件的一串，后面几段在后端各是一条队列。 */
export interface StoredPart {
  id: string
  name: string
  saved?: SavedQueue
}

/**
 * 一块，对应 QueueItem。
 *
 * 脚本文件不是 QueueItem：它是队列自己的运行前、运行后脚本，见 fileQueue.ts。
 */
export interface TimelineItem {
  id: string
  /** 托管；脚本文件为 null */
  scriptId: string | null
  /** 脚本文件路径；托管为 null */
  file: string | null
  /** 脚本文件才有：整条最前的是 before，最后的是 after；夹在中间的自成一条队列，也是 before */
  role: FileRole | null
  /** 夹在中间的脚本文件才有：own 是它自己那条队列，next 是它后面那几个托管的；后面还是脚本文件的没有 next */
  split?: { own: StoredPart; next: StoredPart | null }
  lane: string
  /** null = 全部账号 */
  users: string[] | null
  /** 周一在前，共七个 */
  days: boolean[]
  /** 自己填的预计分钟数；null = 按历史。脚本文件没有地方存，总是 null */
  estimate: number | null
  /** 读出来时的原样，写回时没改的照它写；复制、挪动时一起带着 */
  saved?: SavedItem
}

/** 画不出来的一项：托管已经删掉、没选设备，或者旧页面里还没选托管的空行。 */
export interface UndrawnItem {
  id: string
  /** 原来排在它前面的各项，近的在前；写回时靠它找位置 */
  prior: string[]
  saved: SavedItem
}

export type StartupMode = 'Never' | 'Always' | 'DailyFirst'

/** 按间隔循环。 */
export interface TimelineLoop {
  every: number
  /**
   * 间隔从哪算起：start 上次开始，不管跑没跑完，会越攒越多（占桌面的在排队时又到点，并成一次）；
   * finish 上次跑完，永远不会攒
   */
  anchor: 'start' | 'finish'
  /** 指定的下次；后端也会写：finish 的每次跑完写一次，在排队的先往后推 */
  next: Minute | null
}

/** 等 queueId 那条跑完，隔几分钟再跑。0 分钟的在读的时候就并成一条了，剩下的是别处建的、并不起来的。 */
export interface TimelineFollow {
  queueId: string
  minutes: number
}

/**
 * 粘在一起的几块 = 一条队列，对应 QueueConfig；单独一块也是一条，只有一项。
 *
 * 中间夹着脚本文件的，在后端是几条紧接着的队列，这里还是一条，用第一条的 id，见 queueParts.ts。
 */
export interface TimelineQueue {
  id: string
  name: string
  /** 停用：三种触发都关着，slots、startup、loop、follow 是原来开着的样子 */
  paused: boolean
  slots: TimelineSlot[]
  startup: StartupMode
  loop: TimelineLoop | null
  /** 接在另一条后面的；时间轴上接的没有别的触发，旧页面里还能再加定时 */
  follow: TimelineFollow | null
  /** 完成后的动作（PowerSignal），没有为 null */
  power: string | null
  /** 动作倒计时多少分钟 */
  powerDelay: number
  items: TimelineItem[]
  /** 不画但还在队列里的项；没有这个字段当作没动过 */
  undrawn?: UndrawnItem[]
  /** 读出来时的原样；拆出来的新队列带着也不认 */
  saved?: SavedQueue
}

/** 时间轴上能改的全部内容。 */
export interface TimelinePlan {
  lanes: Lane[]
  queues: TimelineQueue[]
}

/** 接在另一条后面的：隔几分钟的也记成 cycle，紧接着的记成 timed；是不是看队列的 follow。 */
export type RunTrigger = 'manual' | 'startup' | 'timed' | 'cycle'

/** 一轮：一条队列从头跑到尾。夹着脚本文件的在后端是几个任务，后面几段都跟着第一段算。 */
export interface RoundInfo {
  key: string
  trigger: RunTrigger
  /** 命中的是哪个定时 */
  slotId: string | null
  /** 什么时候受理；还没受理的是原定时刻 */
  occurrence: Minute
  /** 受理了的、排过队的才有：原定几点。只写给人看，推算都用受理时刻 */
  planned?: Minute | null
}

export type RunState =
  | 'plan'
  | 'next'
  /** 轮到了在等。taskId 为 null 的是到了点、还没受理，排在同一个桌面上前一个后面 */
  | 'waiting'
  | 'running'
  | 'done'
  | 'failed'
  | 'stopped'
  | 'skipped'

/** 在跑的、跑过的那一次里一个账号的结果。 */
export interface RunAccount {
  id: string
  /** 当时的名字，账号后来删了也认得出 */
  name: string
  /** 后端写的中文状态：完成、异常…… */
  status: string
  start: Minute | null
  end: Minute | null
}

/** 时间轴上画的一段：跑过的、在跑的、推算出来的都是它。 */
export interface TimelineRun {
  /** 同一次运行从计划到跑完保持不变 */
  key: string
  /** 同一轮的几块都一样 */
  round: string
  /** 已经受理的任务；推算出来的为 null */
  taskId: string | null
  /** 正在排队的那一轮，取消时用；不在排队为 null */
  waitingId: string | null
  /** 跑过的那次的记录 id，看日志用 */
  recordId: string | null
  /** 记录写好了没有；整个任务跑完才写，前几项先跑完的要等 */
  recorded: boolean
  queueId: string | null
  itemId: string | null
  scriptId: string | null
  /** 跑过的才有：当时的托管名，托管后来删了也认得出 */
  name?: string
  file: string | null
  /** 完成后的动作，普通任务为 null */
  power: string | null
  lane: string
  /** 账号 id */
  users: string[]
  /** 受理了的才有 */
  accounts?: RunAccount[]
  trigger: RunTrigger
  /** 命中的是哪个定时 */
  slotId: string | null
  /** 这一轮什么时候受理 */
  occurrence: Minute
  /** 受理了的、排过队的才有：原定几点 */
  planned?: Minute | null
  /** 在这一轮里排第几，从 0 起 */
  index: number
  /** 这一轮一共几项 */
  count: number
  /** 轮到它的时刻；比 start 早说明等过 */
  due: Minute
  start: Minute | null
  /** 没跑完的是推算值 */
  end: Minute | null
  estimate: number
  state: RunState
  /** 没跑完软件就退出了 */
  interrupted?: boolean
  /** 被谁占着在等；没等过为 null。完成后的动作还会等脚本文件，那时没有 scriptId，看 file */
  blockedBy: { scriptId: string | null; file: string | null; lane: string } | null
  /** 循环上一轮收尾的时刻，画两轮之间的线用；上一轮还没跑完的为 null */
  loopFrom: Minute | null
  /** 接在另一条后面的，那一条是几点跑完的，画中间隔的那一段用 */
  followFrom: Minute | null
}

/** 正在跑的、在排队的任务里的一项。 */
export interface LiveItem {
  itemId: string | null
  scriptId: string | null
  file: string | null
  lane: string
  users: string[]
  accounts?: RunAccount[]
  state: 'pending' | 'waiting' | 'running' | 'done' | 'failed' | 'stopped' | 'skipped'
  due: Minute | null
  start: Minute | null
  end: Minute | null
  estimate: number
  /** 这一项现在设的星期，周一在前；没有就当每天都跑 */
  days?: boolean[]
}

/** 后端已经受理、还没结束的一个任务。 */
export interface LiveTask {
  taskId: string
  queueId: string | null
  /** 后端是哪条队列；夹着脚本文件的，后面几段和 queueId 不一样 */
  partId: string | null
  name: string
  trigger: RunTrigger
  accepted: Minute
  round: RoundInfo
  /** 这一轮里，前面几段一共几块 */
  offset: number
  /** 这一轮一共几块 */
  count: number
  items: LiveItem[]
  power: string | null
  powerDelay: number
}

/** 到了点、点了开始，在等同一个桌面上前一个跑完的。 */
export interface LiveWaiting {
  /** 取消时用；前一段刚跑完、后端马上就排进来的还没有 */
  id: string | null
  kind: 'timed' | 'cycle' | 'follow' | 'manual'
  /** 后端是哪条队列，直接跑托管的为 null */
  partId: string | null
  /** 只跑哪几项；null = 整条 */
  items: LiveItem[] | null
  planned: Minute
  /** 接在一串中间的才有：它跟着哪一轮，前面几块 */
  after: { round: RoundInfo; offset: number } | null
}

/** 推算的起点：现在几点、在跑什么、循环数到哪了。 */
export interface LiveState {
  now: Minute
  tasks: LiveTask[]
  /** 循环上次受理的时刻，键是队列 id；没有的从现在数起 */
  lastCycle: Record<string, Minute | null>
  /** 循环上一轮收尾的时刻，键是队列 id，只用来画线 */
  lastCycleEnd: Record<string, Minute | null>
  /** 软件启动时上次受理的时刻，键是队列 id；「每日首次」今天跑过就不再跑 */
  lastStartup: Record<string, Minute | null>
  /** 接在后面的，前一条已经跑完、排好了几点开，键是队列 id */
  followDue: Record<string, Minute | null>
  waiting: LiveWaiting[]
  /** 已经登记、在等或正在倒计时的电源动作 */
  power: { signal: string; fireAt: Minute | null } | null
}

/** 睡着、关着的时段；until 为 null = 等人开机。 */
export interface SleepGap {
  from: Minute
  until: Minute | null
}

export interface Projection {
  /** 按开始时间排好的 */
  runs: TimelineRun[]
  gaps: SleepGap[]
}
