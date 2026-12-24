import type {
  RunRecord,
  RunStatus,
  TaskItemDocument,
  TimelineLiveTask,
  TimelineWaiting,
} from '@/api'
import type { TaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { roundKey } from '../engine/run'
import { FILE_LANE, fileItemId } from './fileQueue'
import { fileName } from './names'
import { enabledUsers } from './runRules'
import type {
  FileRole,
  LiveItem,
  LiveTask,
  LiveWaiting,
  Minute,
  RunTrigger,
  TimelinePlan,
  TimelineScript,
} from './types'

/** 托管节点的状态是后端写的中文，专项也用这一套。 */
const FINISHED: Record<string, `${RunStatus}`> = {
  完成: 'done',
  部分失败: 'failed',
  异常: 'failed',
  已取消: 'stopped',
  跳过: 'skipped',
}

const TRIGGERS: Record<string, RunTrigger> = {
  manual: 'manual',
  startup: 'startup',
  timed: 'timed',
  cycle: 'cycle',
}

export interface LiveTaskInput {
  /** 带时区的时刻换成基准日起的分钟数 */
  toMinute(instant: string): Minute
  plan: TimelinePlan
  scriptOf(id: string | null): TimelineScript | undefined
  /** 没有填预计的，按历史估一个 */
  estimateOf(scriptId: string | null, file: string | null, users: readonly string[]): number
}

/** 打开原生配置也是一个任务，不是在跑托管，时间轴上不画。 */
export const isTimelineTask = (state: TaskRuntimeState): boolean =>
  state.mode === null || state.mode === 'AutoProxy'

const itemsById = ({ queues }: TimelinePlan) =>
  new Map(queues.flatMap(({ items }) => items.map(item => [item.id, item])))

const triggerOf = ({ trigger }: TaskRuntimeState): RunTrigger => TRIGGERS[trigger] ?? 'manual'

/** 运行树里的每一块，连同它的账号；节点 id 就是起止记录的 id。 */
const blocksOf = (tree: TaskItemDocument) =>
  (tree.scripts?.order ?? []).flatMap(({ uid }) => {
    const node = tree.scripts?.data?.[uid]
    if (!node?.info) return []
    const users = (node.users?.order ?? []).flatMap(user => {
      const info = node.users?.data?.[user.uid]?.info
      return info?.user_id ? [{ ...info, uid: user.uid, user_id: info.user_id }] : []
    })
    return [{ id: uid, info: node.info, users }]
  })

/** 状态变了就要重读在哪一行、几点起止；日志一直在推，不算。 */
export const progressOf = ({ taskId, phase, tree }: TaskRuntimeState): string =>
  [
    taskId,
    phase,
    ...(tree ? blocksOf(tree) : []).flatMap(({ info, users }) => [
      info.status,
      ...users.map(user => user.status),
    ]),
  ].join()

interface FileSpan {
  role: FileRole
  file: string
  start: string | null
  end: string | null
}

/**
 * 队列的运行前、运行后脚本。运行前是受理到轮到第一个托管，运行后是最后一个托管结束到任务结束。
 */
function fileSpans(tree: TaskItemDocument, place: TimelineLiveTask): FileSpan[] {
  const { script_before, script_after } = tree.execution ?? {}
  const blocks = blocksOf(tree).map(({ id, info }) => ({
    ...place.spans[id],
    // 中途停掉的，轮不到运行后脚本
    finished: !!FINISHED[info.status ?? ''] && info.status !== '已取消',
  }))
  const byTime = (a: string, b: string) => Date.parse(a) - Date.parse(b)
  const turns = Object.values(place.turns).sort(byTime)
  const ended = blocks.flatMap(({ endedAt }) => endedAt ?? []).sort(byTime)
  const spans: FileSpan[] = []
  if (script_before) {
    spans.push({
      role: 'before',
      file: script_before,
      start: place.acceptedAt,
      end: turns[0] ?? null,
    })
  }
  if (script_after) {
    const last = blocks.length ? (ended.at(-1) ?? null) : script_before ? null : place.acceptedAt
    const start = blocks.every(block => block.finished) ? last : null
    spans.push({ role: 'after', file: script_after, start, end: null })
  }
  return spans
}

/** 后端的运行树换成时间轴认的样子；place 是它在哪一行、几点起止，两样有一样没到的先不画。 */
export function toLiveTask(
  state: TaskRuntimeState,
  place: TimelineLiveTask | undefined,
  input: LiveTaskInput
): LiveTask | null {
  const { tree } = state
  if (!tree || !place || !isTimelineTask(state)) return null
  const minuteOf = (instant: string | null | undefined) =>
    instant ? input.toMinute(instant) : null
  const accepted = input.toMinute(place.acceptedAt)
  const planned = itemsById(input.plan)
  const { queueId } = place
  const trigger = triggerOf(state)
  const key = roundKey({ taskId: state.taskId, queueId, trigger, occurrence: accepted })
  const task = {
    taskId: state.taskId,
    queueId,
    partId: queueId,
    name: state.taskName ?? tree.info?.name ?? '',
    trigger,
    accepted,
    round: {
      key,
      trigger,
      slotId: null,
      occurrence: accepted,
      planned: minuteOf(place.plannedAt),
    },
    offset: 0,
    power: null as string | null,
    powerDelay: tree.execution?.after_accomplish_delay ?? 1,
  }
  const power = tree.execution?.after_accomplish
  if (power && power !== 'NoAction') task.power = power
  const files = fileSpans(tree, place).map(({ role, file, start, end }): LiveItem => ({
    itemId: place.queueId && fileItemId(place.queueId, role),
    scriptId: null,
    file,
    lane: FILE_LANE,
    users: [],
    state: end !== null ? 'done' : start !== null ? 'running' : 'pending',
    due: minuteOf(start),
    start: minuteOf(start),
    end: minuteOf(end),
    estimate: input.estimateOf(null, file, []),
  }))
  const [before, after] = [tree.execution?.script_before, tree.execution?.script_after]

  // 一项接一项：前一项收尾就轮到下一项；轮到的时刻还没读回来时先这么算
  let turn: Minute | null = before ? files[0].end : accepted
  const items = blocksOf(tree).map(({ id, info, users }): LiveItem => {
    const { lane, queueItemId } = place.places[id] ?? {}
    const span = place.spans[id]
    turn = minuteOf(place.turns[id]) ?? turn
    const plan = planned.get(queueItemId ?? '')
    const scriptId = info.script_id || null
    const ids = users.map(user => user.user_id)
    const finished = FINISHED[info.status ?? '']
    const started = info.status === '运行' || !!span?.startedAt
    const item: LiveItem = {
      itemId: queueItemId ?? null,
      scriptId,
      file: null,
      lane: lane || 'main',
      users: ids,
      accounts: users.map(user => ({
        id: user.user_id,
        name: user.name ?? '',
        status: user.status ?? '等待',
        start: minuteOf(place.spans[user.uid]?.startedAt),
        end: minuteOf(place.spans[user.uid]?.endedAt),
      })),
      state: finished ?? (started ? 'running' : turn === null ? 'pending' : 'waiting'),
      due: turn,
      start: minuteOf(span?.startedAt),
      end: finished ? minuteOf(span?.endedAt) : null,
      estimate: plan?.estimate ?? input.estimateOf(scriptId, null, ids),
      days: plan?.days,
    }
    turn = finished ? (item.end ?? turn) : null
    return item
  })
  const [head, tail] = [before ? files.slice(0, 1) : [], after ? files.slice(-1) : []]
  const all = [...head, ...items, ...tail]
  return { ...task, count: all.length, items: all }
}

/** 只跑挑中的几项：队列里的照那一项画，不走队列的照托管自己的设置画。 */
function pickedItems(
  { queueId, picks }: TimelineWaiting,
  { plan, scriptOf, estimateOf }: LiveTaskInput
): LiveItem[] {
  const planned = itemsById(plan)
  return picks.map(({ id, users: chosen }): LiveItem => {
    const item = queueId === null ? undefined : planned.get(id)
    const scriptId = queueId === null ? id : (item?.scriptId ?? null)
    const script = scriptOf(scriptId)
    const users = chosen.length ? chosen : (item?.users ?? (script ? enabledUsers(script) : []))
    return {
      itemId: queueId === null ? null : id,
      scriptId,
      file: null,
      lane: item?.lane ?? script?.lane ?? 'main',
      users,
      state: 'pending',
      due: null,
      start: null,
      end: null,
      estimate: item?.estimate ?? estimateOf(scriptId, null, users),
      days: item?.days,
    }
  })
}

/** 接口说的在排队的，换成推算认的样子。 */
export function toWaiting(one: TimelineWaiting, input: LiveTaskInput): LiveWaiting {
  const { waitingId: id, kind, queueId: partId, picks, plannedAt } = one
  const items = picks.length ? pickedItems(one, input) : null
  return { id, kind, partId, items, planned: input.toMinute(plannedAt), after: null }
}

/**
 * 已经结束的几块写成起止记录的样子：后端等整个任务跑完才写记录，读回来之前先用它顶着画。
 */
export function finishedBlocks(
  state: TaskRuntimeState,
  place: TimelineLiveTask | undefined
): RunRecord[] {
  const { tree, completedAt } = state
  if (!tree || !place || !isTimelineTask(state)) return []
  const over = state.phase === 'completed'
  // 状态先到、收尾的时刻还没读回来
  const now = new Date(completedAt ?? Date.now()).toISOString()
  const shared = {
    taskId: state.taskId,
    queueId: place.queueId,
    trigger: triggerOf(state),
    acceptedAt: place.acceptedAt,
    plannedAt: place.plannedAt,
  }
  const blocks = blocksOf(tree)
  const files = fileSpans(tree, place).flatMap(({ role, file, start, end }): RunRecord[] => {
    if (!start || (!end && !over)) return []
    // 停掉的，和后端中途退出、没有结果的，都不能算跑完
    const cut = !end && (!state.outcome || state.outcome === 'cancelled')
    // 没有托管的，后端就用任务号记
    const alone = !blocks.length
    return [
      {
        ...shared,
        fileRole: role,
        recordId: alone ? state.taskId : `${state.taskId}/${role}`,
        queueItemId: null,
        scriptId: null,
        scriptName: fileName(file),
        scriptFile: file,
        lane: FILE_LANE,
        users: [],
        dueAt: start,
        startedAt: start,
        endedAt: end ?? now,
        status: (cut ? 'stopped' : 'done') as RunStatus,
      },
    ]
  })
  let due = files.find(file => file.fileRole === 'before')?.endedAt ?? place.acceptedAt
  const scripts = blocks.flatMap(({ id, info, users }): RunRecord[] => {
    const span = place.spans[id]
    // 任务没了、这一块还停在「运行」：后端中途退出，不能再当成在跑
    const cut = over && span?.startedAt ? 'stopped' : null
    const status = FINISHED[info.status ?? ''] ?? cut
    if (!status) return []
    const endedAt = span?.endedAt ?? now
    const dueAt = place.turns[id] ?? due
    if (status !== 'skipped') due = endedAt
    return [
      {
        ...shared,
        recordId: id,
        queueItemId: place.places[id]?.queueItemId ?? null,
        scriptId: info.script_id || null,
        scriptName: info.name ?? '',
        scriptFile: null,
        fileRole: null,
        lane: place.places[id]?.lane ?? '',
        users: users.map(user => ({
          id: user.user_id,
          name: user.name ?? '',
          status: user.status ?? '',
          startedAt: place.spans[user.uid]?.startedAt ?? null,
          endedAt: place.spans[user.uid]?.endedAt ?? null,
        })),
        dueAt: status === 'skipped' ? null : dueAt,
        startedAt: span?.startedAt ?? null,
        endedAt,
        status: status as RunStatus,
      },
    ]
  })
  return [...files, ...scripts]
}
