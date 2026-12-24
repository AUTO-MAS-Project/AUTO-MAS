import { analyticsCountBucket, beginAnalyticsOperation } from '@/utils/analytics'
import type { AnalyticsEventProps } from '@/types/analytics'
import { TaskMode, type TimelineStartIn } from '@/api'
import type { QueueInfo, QueuePayload, QueueSource, QueueWrite } from './model/queueFields'

type Finish = (outcome: 'success' | 'failure') => void
type Manage = AnalyticsEventProps['queue_manage_finished']
type Schedule = Pick<AnalyticsEventProps['queue_schedule_changed'], 'schedule_kind' | 'action'>
type TimeSetAction = AnalyticsEventProps['queue_time_set_changed']['action']

const kindOf = (info: QueueInfo | null | undefined): Manage['queue_kind'] =>
  info?.CycleEnabled ? 'cycle' : 'normal'

function manage(action: Manage['action'], queue_kind: Manage['queue_kind'], count = 1): Finish {
  const operation = beginAnalyticsOperation('queue_manage_finished')
  const count_bucket = analyticsCountBucket(count)
  return outcome => operation.finish({ action, queue_kind, count_bucket, outcome })
}

function schedule(schedule_kind: Schedule['schedule_kind'], action: Schedule['action']): Finish {
  const operation = beginAnalyticsOperation('queue_schedule_changed')
  return outcome => operation.finish({ schedule_kind, action, outcome })
}

function timeSet(action: TimeSetAction, count: number): Finish {
  const operation = beginAnalyticsOperation('queue_time_set_changed')
  const count_bucket = analyticsCountBucket(count)
  return outcome => operation.finish({ action, count_bucket, outcome })
}

const isEmpty = (value: object = {}) => !Object.keys(value).length

/** 整组替换的定时、队列项里，加了、去掉、改了几个，有没有换先后。 */
function countGroup(
  before: readonly { uid: string }[] = [],
  after: readonly { uid: string | null; Info: object }[]
) {
  const was = before.map(entry => entry.uid)
  const kept = after.flatMap(entry => entry.uid ?? [])
  return {
    added: after.length - kept.length,
    removed: was.length - kept.length,
    updated: after.filter(entry => entry.uid !== null && !isEmpty(entry.Info)).length,
    reordered: was.filter(uid => kept.includes(uid)).join() !== kept.join(),
  }
}

function beginUpdate(queueId: string, queue: Partial<QueuePayload>, source: QueueSource): Finish[] {
  const stored = source.data[queueId]
  const kind = kindOf(stored?.Info)
  const events: Finish[] = []
  const { TimeEnabled, CycleEnabled, StartUpMode, ...info } = queue.Info ?? {}
  if (queue.Cycle)
    events.push(
      schedule('cycle', queue.Cycle.NextRunAtOverride !== undefined ? 'next' : 'interval')
    )
  if (typeof TimeEnabled === 'boolean')
    events.push(schedule('queue_time', TimeEnabled ? 'enable' : 'disable'))
  if (typeof CycleEnabled === 'boolean')
    events.push(schedule('cycle', CycleEnabled ? 'enable' : 'disable'))
  if (StartUpMode !== undefined) events.push(schedule('startup', 'configure'))
  if (!isEmpty(info)) events.push(manage('update', kind))
  if (queue.TimeSet) {
    const slots = countGroup(stored?.TimeSet?.order, queue.TimeSet)
    if (slots.added) events.push(timeSet('create', slots.added))
    if (slots.removed) events.push(timeSet('delete', slots.removed))
    if (slots.updated) events.push(timeSet('update', slots.updated))
    if (slots.reordered) events.push(timeSet('reorder', queue.TimeSet.length))
  }
  if (queue.QueueItem) {
    const items = countGroup(stored?.QueueItem?.order, queue.QueueItem)
    if (items.added) events.push(manage('item_add', kind, items.added))
    if (items.removed) events.push(manage('item_remove', kind, items.removed))
    if (items.updated) events.push(manage('item_update', kind, items.updated))
    if (items.reordered) events.push(manage('item_reorder', kind, queue.QueueItem.length))
    if (queue.QueueItem.some(item => item.uid !== null && !isEmpty(item.Schedule)))
      events.push(schedule('queue_time', 'days'))
  }
  return events
}

function begin(write: QueueWrite, source: QueueSource): Finish[] {
  if (write.op === 'create') return [manage('create', kindOf(write.queue.Info))]
  if (write.op === 'delete') return [manage('delete', kindOf(source.data[write.queueId]?.Info))]
  return beginUpdate(write.queueId, write.queue, source)
}

/** 时间轴一次写回牵涉几条队列，照旧页面的口径分开记；不带名字、时刻和标识。 */
export async function observeWrites<T>(
  writes: readonly QueueWrite[],
  source: QueueSource,
  run: () => Promise<T>
): Promise<T> {
  const events = writes.flatMap(write => begin(write, source))
  try {
    const result = await run()
    events.forEach(finish => finish('success'))
    return result
  } catch (error) {
    events.forEach(finish => finish('failure'))
    throw error
  }
}

/** 在时间轴上点开始，照调度中心的口径记：受理了就算，桌面上有人在跑、先排着的也算。 */
export async function observeStart<T>(
  tasks: TimelineStartIn['tasks'],
  run: () => Promise<T>
): Promise<T> {
  const [root] = Object.values(tasks)
  const nodes = Object.values(root?.children ?? {})
  const queue = root?.uid !== '-'
  const scoped = queue
    ? nodes.length > 0
    : nodes.some(node => Object.keys(node.children ?? {}).length)
  const started = beginAnalyticsOperation('task_start_result')
  const resumed = scoped ? beginAnalyticsOperation('task_resume_requested') : null
  const finish = (outcome: 'accepted' | 'failure') => {
    const source = 'scheduler'
    resumed?.finish({
      source,
      resume_kind: 'scoped_users',
      scope_kind: queue ? 'queue_users' : 'script_users',
      request_outcome: outcome,
    })
    started.finish({
      source,
      target_kind: queue ? 'queue' : 'script',
      mode: TaskMode.AUTO_PROXY,
      outcome,
    })
  }
  try {
    const result = await run()
    finish('accepted')
    return result
  } catch (error) {
    finish('failure')
    throw error
  }
}
