import { inject, provide, type ComputedRef, type InjectionKey, type Ref } from 'vue'
import type { TaskRuntimeState } from '@/composables/useTaskRuntimeState'
import type { Clock } from './model/clock'
import type { HiddenQueue } from './model/queues'
import type {
  Lane,
  LiveTask,
  Minute,
  SleepGap,
  TimelineItem,
  TimelinePlan,
  TimelineQueue,
  TimelineRun,
  TimelineScript,
} from './model/types'

/** 右上看的是什么：时间轴上的一块，还是左上的托管本身。 */
export type SelectionSource = 'board' | 'bin'

export interface TimelineSelection {
  source: SelectionSource
  runKey: string | null
  itemId: string | null
  scriptId: string | null
  file: string | null
  /** 选中的是完成后的动作时，它是哪条队列的；动作没有 itemId */
  powerOf: string | null
}

/** 一行，连同行头要写的状态。 */
export interface LaneView extends Lane {
  /** 颜色，来自 antd 预设色板 */
  color: string
  runs: TimelineRun[]
  running: boolean
  /** 下一次什么时候；没有为 null */
  next: Minute | null
  /** 没有东西用着它，能去掉 */
  removable: boolean
}

/** 加进来的脚本文件，排没排都算，左上和托管列在一起；同一个文件只列一次。 */
export interface TimelineFile {
  path: string
  name: string
  lane: string
  estimate: number | null
}

export type PanelTab = 'accounts' | 'settings' | 'log'

/** 编辑用的纯函数在 model/edit.ts；这里只管把结果存下来。 */
export type PlanEdit = (plan: TimelinePlan) => TimelinePlan

/**
 * 时间轴页面共用的状态和命令，由 index.vue 建一份往下传。
 *
 * 组件只读这里的状态、只调这里的命令：不直接请求接口，也不自己订阅运行状态。
 */
export interface TimelineContext {
  // ---- 数据
  loading: ComputedRef<boolean>
  error: ComputedRef<string>
  reload(): Promise<void>
  clock: ComputedRef<Clock>
  /** 每秒走一次；页面不可见时停 */
  now: Readonly<Ref<Minute>>
  /** 画块、推算用的「现在」，十几秒走一次。块很多，跟着 now 每秒重画太费 */
  beat: ComputedRef<Minute>
  plan: ComputedRef<TimelinePlan>
  /** 排着、但一项都画不出来的队列 */
  hidden: ComputedRef<HiddenQueue[]>
  scripts: ComputedRef<TimelineScript[]>
  files: ComputedRef<TimelineFile[]>
  lanes: ComputedRef<LaneView[]>
  /** 时间轴上画的全部：跑过的、在跑的、在排队的、推算的 */
  runs: ComputedRef<TimelineRun[]>
  /** 睡着、关着的时段，和 runs 一起推出来 */
  gaps: ComputedRef<SleepGap[]>
  /** 正在跑的任务，右上一条一个页签 */
  live: ComputedRef<readonly LiveTask[]>
  scriptOf(id: string | null): TimelineScript | undefined
  queueOf(itemId: string | null): TimelineQueue | undefined
  itemOf(itemId: string | null): TimelineItem | undefined
  /** 任务的运行状态（账号、日志）；太久以前的没有 */
  runtimeOf(taskId: string | null): TaskRuntimeState | undefined
  /** 跑过的那一次的日志；userId 不给就是整块的，太久以前的可能是空的 */
  logOf(recordId: string, userId?: string): Promise<string>

  // ---- 选中
  selection: Readonly<Ref<TimelineSelection>>
  /** 选中的那一次；还没排的托管为 null */
  current: ComputedRef<TimelineRun | null>
  tab: Ref<PanelTab>
  /** 右上正在给左上的托管挑账号 */
  picking: ComputedRef<boolean>
  /** 勾上的账号 id，null = 全部；只管这一次 */
  picks: Ref<string[] | null>
  /** at = 点在它的哪一刻，日志跳到那里；不给就从头看 */
  selectRun(run: TimelineRun, at?: Minute): void
  /** 日志正看着哪一刻，块上画一条线；没有为 null */
  logAt: Ref<Minute | null>
  /** 点左上的托管；userId = 点的是底下某个账号，只勾它 */
  selectScript(scriptId: string, userId?: string): void
  /** 点左上的脚本文件 */
  selectFile(path: string): void
  /** 在设置里改了时间：选中的那一块不在画面里，时间轴就滚过去 */
  revealCurrent(): void
  /** 要滚过去一次加一 */
  reveals: ComputedRef<number>

  // ---- 运行
  /**
   * 从现在起跑一个托管，跑起来就选中它；同一个桌面上有人在跑就先排着，也选中它。
   * userIds 为 null = 全部账号，在哪一行跑看托管自己的设置
   */
  start(scriptId: string, userIds: string[] | null): Promise<void>
  /**
   * 从队列里的这一项往后跑，有人在跑一样先排着；队列有运行前脚本的，照样先跑它。
   * role 为 after 的脚本单独跑不了
   */
  startFrom(itemId: string): Promise<void>
  /**
   * 刚点了开始、还没出现在画面上，这时再点同一个不算；id 是托管或队列里的一项。
   * 账号有重叠的算同一个，不给就是全部账号
   */
  isStarting(id: string, userIds?: string[] | null): boolean
  /** 停一整个任务，只停这一次：后面的不跑，跑完后的动作也不做，触发照旧 */
  stop(taskId: string): Promise<void>
  /**
   * 在排队的这一次不跑了，用块上的 waitingId。按星期的定时不变，循环从现在重新数，
   * 只跑一次的后端随后删掉
   */
  dropWaiting(waitingId: string): Promise<void>
  /** 停掉这一行跑着的和排着的 */
  stopLane(laneId: string): Promise<void>
  /** 停这一行会不会把别的行上的也停掉：一条队列跨着几行 */
  stopsOthers(laneId: string): boolean
  stopAll(): Promise<void>
  /** 从这里开始的任务跑起来一次加一；时间轴看到就回到「现在」 */
  launches: ComputedRef<number>
  /** 正在停的任务，按钮转圈用 */
  stopping: ComputedRef<ReadonlySet<string>>
  /**
   * 都跑完就执行，只这一次；null = 取消，已经在倒计时的也停下。
   * 现在没有在跑的，就要等下一次有任务跑完
   */
  setPowerOnce(signal: string | null): Promise<void>
  powerOnce: ComputedRef<string | null>

  // ---- 编辑
  /**
   * 改安排：先在本地改、画面马上变，再写回；写失败就退回原样并提示，
   * 写好了、没读回来的不退。
   * 同一个 key 800 毫秒内的连续改动合成一步撤销。
   */
  edit(change: PlanEdit, key?: string): void
  /** 加一个脚本文件并选中它，先不排；已经有的只选中 */
  addFile(path: string): void
  undo(): void
  redo(): void
  canUndo: ComputedRef<boolean>
  /** 每改一步加一（撤销、重做也算）；提示里的「撤销」只对自己那一步有效 */
  editStep: ComputedRef<number>
  /** 新建的块存好以后换了 id，拿旧的来问；没换过原样交回 */
  realId(id: string): string
  canRedo: ComputedRef<boolean>
  /** 拖动时的预览，松手前不写回；null = 不在拖 */
  preview: Ref<TimelinePlan | null>

  // ---- 行
  /** 能加上去的行：没用到的模拟器、会话、再来一条后台 */
  addableLanes: ComputedRef<Lane[]>
  addLane(laneId: string): void
  removeLane(laneId: string): void
  moveLane(laneId: string, step: -1 | 1): void
  renameLane(laneId: string, name: string): void

  // ---- 界面
  /** 时间轴收着，只剩一条 */
  collapsed: Ref<boolean>
  /** 拖着的时候临时展开，不存；放下了才算真的展开 */
  lifted: Ref<boolean>
}

const KEY: InjectionKey<TimelineContext> = Symbol('timeline')

export function provideTimeline(context: TimelineContext): TimelineContext {
  provide(KEY, context)
  return context
}

export function useTimelineContext(): TimelineContext {
  const context = inject(KEY)
  if (!context) throw new Error('时间轴组件要放在时间轴页面里用')
  return context
}
