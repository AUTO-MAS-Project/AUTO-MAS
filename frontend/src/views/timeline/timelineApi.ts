import {
  ActionService,
  GetService,
  Service,
  UpdateService,
  type PowerSignal,
  type RunRecord,
  type TimelineBoardOut,
  type TimelineLiveTask,
  type TimelineStartIn,
  type TimelineWaiting,
  type TimelineWrite,
} from '@/api'
import type { QueueSource, QueueWrite, StoredQueue } from './model/queueFields'
import type { TimelineScript } from './model/types'
import { observeWrites } from './queueAnalytics'

/** 接口 HTTP 200 不等于成功，要看 code。 */
function ensure<T extends { code?: number; message?: string }>(response: T): T {
  if (response.code !== 200) throw new Error(response.message)
  return response
}

export const fetchBoard = async (): Promise<TimelineBoardOut> =>
  ensure(await GetService.getTimelineBoardApiTimelineBoardPost())

/** 正在跑的各块在哪、几点起止，和在排队的。 */
export async function fetchLive(): Promise<{
  tasks: TimelineLiveTask[]
  waiting: TimelineWaiting[]
}> {
  const { tasks = [], waiting = [] } = ensure(await GetService.getTimelineLiveApiTimelineLivePost())
  return { tasks, waiting }
}

export async function fetchRuns(start: Date, end: Date): Promise<RunRecord[]> {
  const response = await GetService.getTimelineRunsApiTimelineRunsPost({
    start: start.toISOString(),
    end: end.toISOString(),
  })
  return ensure(response).runs ?? []
}

/** 跑过的那一次的日志；太久以前的可能已经清掉，交回空的。 */
export async function fetchRunLog(recordId: string, userId?: string): Promise<string> {
  const response = await GetService.getTimelineLogApiTimelineLogPost({ recordId, userId })
  return ensure(response).content ?? ''
}

/** 全部写成功才算；交回新建的队列：发出去的记号 → 真的 id。 */
export const applyWrites = (
  writes: QueueWrite[],
  source: QueueSource
): Promise<Record<string, string>> =>
  observeWrites(writes, source, async () => {
    const response = await UpdateService.applyTimelineApiTimelineApplyPost({
      writes: writes as TimelineWrite[],
    })
    return Object.fromEntries(
      Object.entries(ensure(response).created ?? {}).map(([ref, { queueId }]) => [ref, queueId])
    )
  })

/** 马上开始，交回任务 id；同一个桌面上有人在跑就先排着，交回 null。 */
export async function startTasks(tasks: TimelineStartIn['tasks']): Promise<string | null> {
  const response = await ActionService.startTimelineApiTimelineStartPost({ tasks })
  return ensure(response).taskId ?? null
}

/** 在排队的这一次不跑了；按星期的定时不变，循环从现在重新数，只跑一次的后端随后删掉。 */
export async function cancelWaiting(waitingId: string): Promise<void> {
  ensure(await ActionService.cancelWaitingApiTimelineCancelPost({ waitingId }))
}

/** 登记一个动作：下一次有任务跑完、又没有别的在跑时开始倒计时。 */
export async function setPower(signal: PowerSignal): Promise<void> {
  ensure(await Service.setPowerApiDispatchSetPowerPost({ signal }))
}

const collection = <T, R>(rows: readonly (T & { uid: string })[], read: (row: T) => R) => ({
  order: rows.map(({ uid }) => ({ uid })),
  data: Object.fromEntries(rows.map(row => [row.uid, read(row)])),
})

/** 接口上的队列换成互转那边认的样子。 */
export const queueSource = (
  board: TimelineBoardOut | undefined,
  scripts: TimelineScript[]
): QueueSource => ({
  index: (board?.queues ?? []).map(({ queueId }) => ({ uid: queueId })),
  data: Object.fromEntries(
    (board?.queues ?? []).map(
      ({ queueId, fromTimeline, data, timeSets, items }): [string, StoredQueue] => [
        queueId,
        {
          fromTimeline,
          Info: data.Info as StoredQueue['Info'],
          Cycle: data.Cycle,
          TimeSet: collection(timeSets, slot => ({ Info: slot.data.Info })),
          QueueItem: collection(items, item => ({
            Info: item.data.Info,
            Schedule: item.data.Schedule,
            lane: item.lane,
          })),
        },
      ]
    )
  ),
  scripts,
})
