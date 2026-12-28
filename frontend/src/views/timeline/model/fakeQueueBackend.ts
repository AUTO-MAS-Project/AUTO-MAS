import { same } from './queueCodec'
import type {
  QueueInfo,
  QueuePayload,
  QueueSource,
  QueueWrite,
  StoredCollection,
  StoredItem,
  StoredQueue,
  StoredSlot,
} from './queueFields'
import type { TimelineScript } from './types'

/** 测试用的内存后端：按 QueueWrite 的约定改配置，新建时补齐后端的默认值。 */
const WEEK: NonNullable<NonNullable<StoredSlot['Info']>['Days']> = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
]

/** 和用例的时钟同一天 */
const TODAY = Date.UTC(2026, 11, 23)

const info = (): QueueInfo => ({
  Name: '新队列',
  AfterAccomplish: 'NoAction',
  AfterAccomplishDelay: 1,
  TimeEnabled: false,
  CycleEnabled: false,
  StartUpMode: 'Never',
  PausedTriggers: null,
  FollowQueueId: null,
  FollowMinutes: 10,
  IfScriptBeforeTask: false,
  IfScriptAfterTask: false,
  ScriptBeforeTask: null,
  ScriptAfterTask: null,
})

const slot = (): StoredSlot => ({
  Info: { Time: '2000-01-01T00:00:00+08:00', Days: [...WEEK], Enabled: true, OnceDate: null },
})

const item = (): StoredItem => ({
  Info: {
    ExecutionSession: 'inherit',
    ScriptId: '-',
    UserIds: null,
    ExpectedMinutes: null,
    BackgroundRow: '',
  },
  Schedule: { Days: [...WEEK] },
  lane: null,
})

const queue = (): StoredQueue => ({
  Info: info(),
  Cycle: { IntervalMinutes: 480, IntervalAnchor: 'start', NextRunAtOverride: null },
  TimeSet: { order: [], data: {} },
  QueueItem: { order: [], data: {} },
})

type Entry = { Info?: object | null; Schedule?: object | null }

const merge = <T extends Entry>(base: T, patch: Entry): T => ({
  ...base,
  Info: { ...base.Info, ...patch.Info },
  ...(patch.Schedule && { Schedule: { ...base.Schedule, ...patch.Schedule } }),
})

/** 照后端 _unfollow：不再接在原来那条后面，替它临时打开的循环也关上，除非写明要开。 */
function unfollowed({ Info }: StoredQueue, info: QueueInfo): QueueInfo {
  const before = Info!.FollowQueueId
  const kept = info.FollowQueueId === undefined || !before || info.FollowQueueId === before
  return kept ? info : { CycleEnabled: false, ...info }
}

/** 定时、循环关着时后端不收它们的改动，同一次写入里打开的才算；停用时记着的照样能改。 */
const isOpen = (key: 'Time' | 'Cycle', ...infos: (QueueInfo | null | undefined)[]) =>
  infos.some(info => info?.[`${key}Enabled`] || info?.PausedTriggers?.includes(key))

function refuseClosed(stored: StoredQueue, next: StoredQueue): void {
  const { Info, Cycle, TimeSet } = stored
  if (!isOpen('Cycle', Info, next.Info) && !same(Cycle, next.Cycle)) {
    throw new Error('当前配置下此项不可修改')
  }
  if (!isOpen('Time', Info, next.Info) && !same(TimeSet, next.TimeSet)) {
    throw new Error('请先启用队列定时设置')
  }
}

/** 占哪一行，照后端 lanes.item_lane 的规则。 */
function laneOf(info: StoredItem['Info'], scripts: readonly TimelineScript[]) {
  const row = `bg:${info?.BackgroundRow || 1}`
  const lane = scripts.find(script => script.id === info?.ScriptId)?.lane ?? null
  if (lane?.startsWith('bg:')) return row
  const session = info?.ExecutionSession ?? 'inherit'
  if (lane === null || lane.startsWith('emu:') || session === 'inherit') return lane
  return session === 'child_session' ? 'desktop' : session.replace('local_user:', 'user:')
}

export class FakeQueueBackend {
  private seq = 0
  source: QueueSource

  constructor(scripts: TimelineScript[]) {
    this.source = { index: [], data: {}, scripts }
  }

  add(id: string, payload: QueuePayload, before?: string, fromTimeline = false): void {
    const at = this.source.index.findIndex(entry => entry.uid === before)
    this.source.index.splice(at < 0 ? this.source.index.length : at, 0, { uid: id })
    this.source.data[id] = { ...this.patched(queue(), payload), fromTimeline }
  }

  /** 行不存，每次读的时候现算：托管换了设备，排好的几块跟着换行。 */
  read(): QueueSource {
    for (const { QueueItem } of Object.values(this.source.data)) {
      for (const entry of Object.values(QueueItem!.data)) {
        entry.lane = laneOf(entry.Info, this.source.scripts)
      }
    }
    return this.source
  }

  apply(writes: QueueWrite[]): Record<string, string> {
    const created: Record<string, string> = {}
    this.source = structuredClone(this.source)
    for (const write of structuredClone(writes)) {
      if (write.op === 'create') {
        created[write.ref] = `q${++this.seq}`
        this.add(created[write.ref], write.queue, write.before, write.fromTimeline ?? true)
        continue
      }
      if (!this.source.data[write.queueId]) throw new Error(`没有这条队列：${write.queueId}`)
      if (write.op === 'update') {
        const stored = this.source.data[write.queueId]
        const { Info } = write.queue
        const patch = Info ? { ...write.queue, Info: unfollowed(stored, Info) } : write.queue
        const next = this.patched(stored, patch)
        refuseClosed(stored, next)
        this.source.data[write.queueId] = next
      } else {
        delete this.source.data[write.queueId]
        this.source.index = this.source.index.filter(entry => entry.uid !== write.queueId)
      }
    }
    // 全写完才认接在谁后面：那条可能排在后面才建
    for (const write of writes) {
      if (write.op === 'delete' || !write.followRef) continue
      const id = write.op === 'create' ? created[write.ref] : write.queueId
      if (!created[write.followRef]) throw new Error(`这一批没有建它：${write.followRef}`)
      const stored = this.source.data[id]
      const { CycleEnabled } = write.queue.Info ?? {}
      const follow = {
        FollowQueueId: created[write.followRef],
        ...(CycleEnabled !== undefined && { CycleEnabled }),
      }
      this.source.data[id] = this.patched(stored, { Info: unfollowed(stored, follow) })
    }
    this.settleOnceDays()
    return created
  }

  /** 照后端 settle_once_days：离那天 7 天以上的先不给星期，以内只剩那一天。 */
  private settleOnceDays(): void {
    for (const { Info, TimeSet } of Object.values(this.source.data)) {
      if (!Info!.TimeEnabled && !Info!.PausedTriggers?.includes('Time')) continue
      for (const { Info: slot } of Object.values(TimeSet!.data)) {
        if (!slot?.OnceDate) continue
        const day = new Date(slot.OnceDate)
        const left = (day.getTime() - TODAY) / 86_400_000
        if (left >= 0) slot.Days = left < 7 ? [WEEK[(day.getUTCDay() + 6) % 7]] : []
      }
    }
  }

  /** 去掉 id 和队列先后的全部配置：重建出来的队列只有这两样会变。接在谁后面写成那条的内容。 */
  contents(): unknown[] {
    const rows = <T>(list?: StoredCollection<T> | null) =>
      list!.order.map(({ uid }) => list!.data[uid])
    this.read()
    const contentOf = (id: string | null | undefined): unknown => {
      const stored = id ? this.source.data[id] : null
      if (!stored) return null
      const { Info, Cycle, TimeSet, QueueItem, fromTimeline } = stored
      return {
        fromTimeline,
        Info: { ...Info, FollowQueueId: contentOf(Info?.FollowQueueId) },
        Cycle: {
          every: Cycle?.IntervalMinutes,
          anchor: Cycle?.IntervalAnchor,
          next: Cycle?.NextRunAtOverride,
        },
        TimeSet: rows(TimeSet),
        QueueItem: rows(QueueItem),
      }
    }
    return this.source.index
      .map(({ uid }) => contentOf(uid))
      .sort((a, b) => (JSON.stringify(a) < JSON.stringify(b) ? -1 : 1))
  }

  private patched(stored: StoredQueue, patch: Partial<QueuePayload>): StoredQueue {
    return {
      ...stored,
      Info: { ...stored.Info, ...patch.Info },
      Cycle: { ...stored.Cycle, ...patch.Cycle },
      TimeSet: patch.TimeSet ? this.replaced(stored.TimeSet!, patch.TimeSet, slot) : stored.TimeSet,
      QueueItem: patch.QueueItem
        ? this.replaced(stored.QueueItem!, patch.QueueItem, item)
        : stored.QueueItem,
    }
  }

  private replaced<T extends Entry>(
    list: StoredCollection<T>,
    group: ({ uid: string | null } & Entry)[],
    blank: () => T
  ): StoredCollection<T> {
    const next: StoredCollection<T> = { order: [], data: {} }
    for (const { uid, ...patch } of group) {
      if (uid !== null && !list.data[uid]) throw new Error(`没有这一项：${uid}`)
      const id = uid ?? `n${++this.seq}`
      next.order.push({ uid: id })
      next.data[id] = merge(uid === null ? blank() : list.data[uid], patch)
    }
    return next
  }
}
