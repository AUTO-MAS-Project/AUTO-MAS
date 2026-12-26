import type {
  PowerSignal,
  QueueConfig_Cycle,
  QueueConfig_Info,
  QueueItem_Info,
  QueueItem_Schedule,
  TimeSet_Info,
} from '@/api'
import type { TimelineScript } from './types'

export type TimeSetInfo = TimeSet_Info
export type QueueItemInfo = QueueItem_Info

export type QueueInfo = Omit<QueueConfig_Info, 'AfterAccomplish'> & {
  AfterAccomplish?: `${PowerSignal}` | null
}

/** 停用前开着的触发方式；启动时那种直接记是每次还是每天第一次。 */
export type PausedTrigger = NonNullable<QueueInfo['PausedTriggers']>[number]

export type QueueCycle = QueueConfig_Cycle

export interface StoredSlot {
  Info?: TimeSetInfo | null
}

export interface StoredItem {
  Info?: QueueItemInfo | null
  Schedule?: QueueItem_Schedule | null
  /** 后端算好的在哪一行跑，null = 没有地方跑 */
  lane: string | null
}

export interface StoredCollection<T> {
  order: { uid: string }[]
  data: Record<string, T>
}

export interface StoredQueue {
  /** 在时间轴上建的；没有当作是 */
  fromTimeline?: boolean
  Info?: QueueInfo | null
  Cycle?: QueueCycle | null
  TimeSet?: StoredCollection<StoredSlot> | null
  QueueItem?: StoredCollection<StoredItem> | null
}

/** 后端现在的全部队列，从 /api/timeline/board 换算来。 */
export interface QueueSource {
  index: { uid: string }[]
  data: Record<string, StoredQueue>
  scripts: TimelineScript[]
}

export interface SavedQueue {
  uid: string
  fromTimeline?: boolean
  Info: QueueInfo
  Cycle: QueueCycle
}

export interface SavedItem {
  Info: QueueItemInfo
  Schedule: QueueItem_Schedule
  /** 读出来时画在哪一行；画不出来的为 null */
  lane: string | null
  /** 读出来时在哪条队列里 */
  queueId: string
}

export type CyclePayload = Pick<
  QueueCycle,
  'IntervalMinutes' | 'IntervalAnchor' | 'NextRunAtOverride'
>

export interface SlotPayload {
  /** null = 新建；有值时 Info 里只有变了的字段，没列的保持不变 */
  uid: string | null
  Info: TimeSetInfo
}

export interface ItemPayload {
  /** null = 新建；有值时 Info、Schedule 里只有变了的字段，没列的保持不变 */
  uid: string | null
  Info: QueueItemInfo
  Schedule: QueueItem_Schedule
}

export interface QueuePayload {
  Info?: QueueInfo
  Cycle?: CyclePayload
  /** 给出来就是整组按这个顺序替换，没列出来的删掉 */
  TimeSet?: SlotPayload[]
  QueueItem?: ItemPayload[]
}

/** followRef：接在同一批里新建的哪条后面，写它的 ref */
export type QueueWrite =
  /**
   * before：排在哪条队列前面，不给就排最后。
   * fromTimeline：只有把旧页面建的放回来时写 false，跑完一次不能当成时间轴建的删掉。
   */
  | {
      op: 'create'
      ref: string
      before?: string
      followRef?: string
      fromTimeline?: false
      queue: QueuePayload
    }
  | { op: 'update'; queueId: string; followRef?: string; queue: Partial<QueuePayload> }
  | { op: 'delete'; queueId: string }

/** 时间轴认识的字段和它们的默认值；不在表里的字段，更新时一律不碰。 */
export const QUEUE_INFO = {
  Name: '',
  AfterAccomplish: 'NoAction',
  AfterAccomplishDelay: 1,
  TimeEnabled: false,
  CycleEnabled: false,
  StartUpMode: 'Never',
  PausedTriggers: null,
  FollowQueueId: null,
  FollowMinutes: 10,
  IfScriptBeforeTask: false,
  ScriptBeforeTask: null,
  IfScriptAfterTask: false,
  ScriptAfterTask: null,
} satisfies QueueInfo

export const QUEUE_CYCLE = {
  IntervalMinutes: 480,
  IntervalAnchor: 'start',
  NextRunAtOverride: null,
} satisfies CyclePayload

const EVERY_DAY = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
] satisfies TimeSet_Info['Days']

export type Weekday = (typeof EVERY_DAY)[number]

export const SLOT_INFO = {
  Days: EVERY_DAY,
  Enabled: true,
  OnceDate: null,
  Time: null,
} satisfies TimeSetInfo

export const ITEM_INFO = {
  ExecutionSession: 'inherit',
  ScriptId: '-',
  UserIds: null,
  ExpectedMinutes: null,
  BackgroundRow: '',
} satisfies QueueItemInfo

export const ITEM_SCHEDULE = { Days: EVERY_DAY } satisfies QueueItem_Schedule

export const readDays = (days: readonly Weekday[] | null | undefined): boolean[] =>
  EVERY_DAY.map(day => (days ?? EVERY_DAY).includes(day))

export const writeDays = (days: readonly boolean[]): Weekday[] =>
  EVERY_DAY.filter((_, index) => days[index])
