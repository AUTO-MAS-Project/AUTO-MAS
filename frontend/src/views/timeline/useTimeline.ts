import { promiseTimeout, until } from '@vueuse/core'
import { message } from 'ant-design-vue'
import { computed, ref, shallowRef, watch } from 'vue'
import { useAppLifecycle } from '@/composables/useAppLifecycle'
import {
  getTaskRuntimeState,
  useTaskRuntimeState,
  type TaskRuntimeState,
} from '@/composables/useTaskRuntimeState'
import { translate } from '@/i18n'
import type { TimelineContext, TimelineFile } from './context'
import { projectTimeline } from './engine/project'
import { joinRounds } from './model/chainRounds'
import { DAY } from './model/clock'
import * as edits from './model/edit'

import { finishedBlocks, isTimelineTask, toLiveTask, toWaiting } from './model/liveTasks'
import { followDues, lastCycles } from './model/queues'
import { pastRuns } from './model/records'
import { reuse } from './model/reuse'
import { enabledUsers, estimateOf, isBusy, isDrawn, type EstimateSource } from './model/runRules'
import type {
  LiveState,
  LiveTask,
  LiveWaiting,
  TimelineItem,
  TimelinePlan,
  TimelineRun,
} from './model/types'
import { fileName } from './model/names'
import { useLaneViews } from './useLaneViews'
import { useLivePlaces } from './useLivePlaces'
import { usePlanEditing } from './usePlanEditing'
import { useTimelineClock } from './useTimelineClock'
import { useTimelineCommands } from './useTimelineCommands'
import { useTimelineData } from './useTimelineData'
import { useTimelineSelection } from './useTimelineSelection'

/** 往后推几天；页面能翻到下一周 */
const HORIZON = 14 * DAY
/** 块多久重算一次（分钟） */
const STEP = 1 / 4
/** 到点以后后端要一两秒才推来任务，推算慢这么久，块才不会先没了再出来 */
const LAG = 3 / 60
/** 到点以后隔多久（分钟）去问在不在排队；要比 LAG 短，块才不会先没了再出来 */
const ASK = 1 / 60
/** 任务结束以后最多等这么久（分钟）的记录；后端中途退出、没来得及留底的不会再有，不能一直顶着画 */
const SETTLE = 5 / 60
/** 点了开始以后至少这么久（毫秒）才能再点，双击的第二下不算 */
const DOUBLE_CLICK = 800
/** 受理了却一直没出现在画面上的，过这么久（毫秒）也能再点 */
const APPEAR = 5000

/** 时间轴页面的全部状态和命令，index.vue 建一份往下传。 */
export function useTimeline(): TimelineContext {
  const { clock, now, toMinute } = useTimelineClock()
  const data = useTimelineData(clock)
  const { tasks } = useTaskRuntimeState()
  const { powerCountdown } = useAppLifecycle()

  const scriptOf = (id: string | null) => data.scripts.value.find(script => script.id === id)
  const nameOf = (item: TimelineItem) =>
    item.file ? fileName(item.file) : (scriptOf(item.scriptId)?.name ?? '')
  const estimates: EstimateSource = { scriptOf, fileOf: path => data.fileEstimates.value[path] }
  const input = {
    toMinute,
    scriptOf,
    estimateOf: (scriptId: string | null, file: string | null, users: readonly string[]) =>
      estimateOf({ scriptId, file, users }, estimates),
  }
  const withPlan = () => ({ ...input, plan: editing.plan.value })

  const editing = usePlanEditing({
    saved: data.saved,
    clock,
    apply: data.apply,
    reload: data.reload,
    onError: error => {
      const reason = error instanceof Error ? error.message : String(error)
      void message.error(translate('core.timeline.toast.saveFailed', { error: reason }))
    },
    onUnread: error => {
      const reason = error instanceof Error ? error.message : String(error)
      void message.warning(translate('core.timeline.toast.readFailed', { error: reason }))
    },
    onRenamed: ids => selecting.renamed(ids),
  })

  const beat = computed(() => Math.floor((now.value - LAG) / STEP) * STEP)

  // ---- 在跑的和跑过的
  const states = computed(() => [...tasks.value.values()].filter(isTimelineTask))
  const { places, waiting, refresh: refreshLive } = useLivePlaces(states)
  const tasksNow = computed(() =>
    states.value
      .filter(state => state.phase !== 'completed')
      .flatMap(state => toLiveTask(state, places.value.get(state.taskId), withPlan()) ?? [])
  )
  const recorded = computed(() => new Set(data.records.value.map(record => record.recordId)))
  const isSettling = ({ completedAt }: TaskRuntimeState) =>
    completedAt !== null && now.value - toMinute(new Date(completedAt).toISOString()) < SETTLE
  /** 还在跑的和刚跑完的。交回一串字：每秒都算，但没变就不带着后面重算 */
  const fresh = computed(() =>
    states.value
      .filter(state => state.phase !== 'completed' || isSettling(state))
      .map(state => state.taskId)
      .join()
  )
  const recordedRuns = computed(() => pastRuns(data.records.value, toMinute))
  /** 已经结束、记录还没读回来的几块，先用运行状态画，免得闪没 */
  const unrecorded = computed(() => {
    const ids = fresh.value.split(',')
    const blocks = states.value
      .filter(state => ids.includes(state.taskId))
      .flatMap(state => finishedBlocks(state, places.value.get(state.taskId)))
    return pastRuns(blocks, toMinute)
      .filter(run => !recorded.value.has(run.recordId!))
      .map(run => ({ ...run, recorded: false }))
  })
  const finished = computed(() =>
    [...unrecorded.value, ...recordedRuns.value].sort(
      (a, b) => (a.start ?? a.due) - (b.start ?? b.due)
    )
  )
  /** 夹着脚本文件的，后端的几个任务接成一轮 */
  const rounds = computed(() => {
    const ids = fresh.value.split(',')
    return joinRounds({
      past: finished.value,
      live: tasksNow.value,
      waiting: waiting.value.map(one => toWaiting(one, withPlan())),
      plan: editing.plan.value,
      isFresh: taskId => ids.includes(taskId),
    })
  })
  const past = computed(() => rounds.value.past)
  // 后端推一次状态就是一份新的，多半没变
  const live = computed<readonly LiveTask[]>(old => reuse(rounds.value.live, old))
  const queued = computed<readonly LiveWaiting[]>(old => reuse(rounds.value.waiting, old))

  // 整个任务跑完才写记录；跑完一次，按历史估的时长也变了
  const completed = computed(() =>
    states.value
      .filter(state => state.phase === 'completed')
      .map(state => state.taskId)
      .join()
  )
  watch(completed, (ids, old) => {
    const known = old.split(',')
    // 昨天受理的，零点前跑完的那几块在昨天那一份里，零点读它的时候还没写
    const late = ids.split(',').some(id => {
      const place = known.includes(id) ? undefined : places.value.get(id)
      return !!place && toMinute(place.acceptedAt) < 0
    })
    void data.reloadRecords(late)
    void data.refresh()
  })

  // ---- 行：没存过、但有东西用着的也要看得见；脚本文件那一行后端就不知道，排上了才有
  const extraLanes = computed(() => {
    const known = new Set(editing.plan.value.lanes.map(lane => lane.id))
    const addable = new Set(data.addableLanes.value.map(lane => lane.id))
    const used = new Set([
      ...editing.plan.value.queues
        .filter(edits.isScheduled)
        .flatMap(queue => queue.items.map(item => item.lane)),
      ...live.value.flatMap(task => task.items.map(item => item.lane)),
      ...past.value.filter(run => isDrawn(run) && addable.has(run.lane)).map(run => run.lane),
    ])
    return [...used].filter(id => !known.has(id)).join('\n')
  })
  const plan = computed<TimelinePlan>(() => {
    const base = editing.plan.value
    if (!extraLanes.value) return base
    return { ...base, lanes: [...base.lanes, ...extraLanes.value.split('\n').map(data.laneOf)] }
  })
  const rowIds = () => plan.value.lanes.map(lane => lane.id)

  // ---- 往后推
  /** 循环上次几点受理、几点收尾；启动时上次几点受理；接在后面的排好了几点开 */
  const cycles = computed(() => {
    const { source } = data.saved.value
    const starts = lastCycles(source, clock.value)
    const follows = followDues(source, clock.value)
    // 从跑完算起的，怎么跑起来的都算
    const fromFinish = new Set(
      plan.value.queues.filter(queue => queue.loop?.anchor === 'finish').map(({ id }) => id)
    )
    const running = new Set(live.value.map(task => task.taskId))
    const ends: Record<string, number | null> = {}
    const startups: Record<string, number> = {}
    // 刚受理的那次，配置要晚一点才读回来；没开着循环的不管，再打开是从那一刻数起
    const seen = (queueId: string | null, at: number) => {
      const last = queueId === null ? null : starts[queueId]
      if (last != null) starts[queueId!] = Math.max(last, at)
      const due = queueId === null ? null : follows[queueId]
      if (due != null && due <= at) follows[queueId!] = null
    }
    for (const run of past.value) {
      if (!run.queueId) continue
      if (run.trigger === 'startup') startups[run.queueId] = run.occurrence
      if (run.trigger === 'cycle') seen(run.queueId, run.occurrence)
      else if (!fromFinish.has(run.queueId)) continue
      if (!running.has(run.taskId!)) ends[run.queueId] = run.end
    }
    for (const task of live.value) {
      if (task.trigger === 'cycle') seen(task.queueId, task.accepted)
      if (task.trigger === 'startup' && task.queueId) startups[task.queueId] = task.accepted
    }
    return { starts, ends, startups, follows }
  })
  /** 倒计时每秒推一次剩几秒，换算成几点执行就不用每秒重推 */
  const fireAt = computed<number | null>(old => {
    if (!powerCountdown.value) return null
    const at = now.value + powerCountdown.value.remaining / 60
    return old != null && Math.abs(at - old) < LAG ? old : at
  })
  const projection = computed(() => {
    // 已经受理的那一轮不能再推一遍，马上就结束了的也算
    const accepted = [
      ...live.value.map(task => task.accepted),
      ...past.value.map(run => run.occurrence),
      // 循环提前几秒就接手了，还没到的那一刻不能当成现在
      ...queued.value.flatMap(one => (one.kind === 'cycle' ? [] : one.planned)),
    ]
    const from = accepted.reduce((last, minute) => Math.max(last, minute), beat.value)
    const state: LiveState = {
      now: from,
      tasks: [...live.value],
      lastCycle: cycles.value.starts,
      lastCycleEnd: cycles.value.ends,
      lastStartup: cycles.value.startups,
      followDue: cycles.value.follows,
      waiting: [...queued.value],
      power: powerCountdown.value
        ? {
            signal: powerCountdown.value.operation,
            fireAt: fireAt.value,
          }
        : commands.powerOnce.value
          ? { signal: commands.powerOnce.value, fireAt: null }
          : null,
    }
    return projectTimeline(plan.value, state, from + HORIZON, {
      estimateOf: item => estimateOf(item, estimates),
      weekdayOf: day => clock.value.weekdayOf(day),
      wakeEnabled: data.wakeEnabled.value,
      usersOf: item => {
        const script = scriptOf(item.scriptId)
        return script ? enabledUsers(script) : []
      },
      takesTurns: id => scriptOf(id)?.takesTurns ?? false,
    })
  })
  const runs = computed<TimelineRun[]>(() => [...past.value, ...projection.value.runs])

  // ---- 选中、命令
  const folded = ref(false)
  const lifted = ref(false)
  const collapsed = computed({
    get: () => folded.value && !lifted.value,
    set: value => {
      folded.value = value
      lifted.value = false
    },
  })
  watch(data.collapsed, value => (folded.value = value), { immediate: true })
  watch(folded, value => value !== data.collapsed.value && void data.saveCollapsed(value))
  const selecting = useTimelineSelection({ plan, runs, collapsed })
  const commands = useTimelineCommands({
    plan,
    runs,
    scriptOf,
    refreshLive: () => void refreshLive(),
  })

  // 到了点不一定开跑，可能在排队，后端不会来说，得自己问一声；改了安排，排着的可能就不排了
  const nextDue = computed(() =>
    projection.value.runs.reduce(
      (next, { state, due }) => (state === 'plan' ? Math.min(next, due) : next),
      Infinity
    )
  )
  watch(
    () => now.value >= nextDue.value + ASK,
    passed => passed && void refreshLive()
  )
  watch(data.saved, () => void refreshLive())
  // 别的窗口取消了、关掉了，后端不会来说，排着的时候隔一阵问一次
  watch(beat, () => queued.value.length > 0 && void refreshLive())

  /** 刚从这里开始的，一出现就选中它，在排队的也是；在那之前点了别的就不抢 */
  const launched = shallowRef<((run: TimelineRun) => boolean) | null>(null)
  const launches = ref(0)
  const reveals = ref(0)
  /** 正在开的。后端不去重，同一个连着点会跑好几遍；跑起来后勾的账号会清掉，第二下就成了跑全部 */
  const starting = shallowRef<readonly { id: string; users: string[] | null }[]>([])
  const isStarting = (id: string, users: string[] | null = null) =>
    starting.value.some(
      one => one.id === id && (!users || (one.users?.some(user => users.includes(user)) ?? true))
    )
  async function launch(
    id: string,
    users: string[] | null,
    begin: () => ReturnType<typeof commands.start>
  ) {
    if (isStarting(id, users)) return
    const target = { id, users }
    starting.value = [...starting.value, target]
    const release = () => (starting.value = starting.value.filter(other => other !== target))
    const clicked = promiseTimeout(DOUBLE_CLICK)
    const known = new Set(queued.value.map(({ id }) => id))
    const started = await begin()
    if (!started) return void release()
    const { taskId } = started
    const isOwn = (run: TimelineRun) =>
      taskId
        ? run.taskId === taskId
        : run.trigger === 'manual' && run.waitingId !== null && !known.has(run.waitingId)
    launched.value = isOwn
    const appeared = until(runs).toMatch(list => list.some(isOwn), {
      timeout: APPEAR,
      flush: 'pre',
    })
    void Promise.all([clicked, appeared]).then(release)
  }
  watch(selecting.chosen, () => (launched.value = null), { flush: 'sync' })
  watch([launched, runs], () => {
    if (launched.value === null) return
    const own = runs.value.filter(launched.value)
    const run = own.find(isBusy) ?? own[0]
    if (!run) return
    selecting.selectRun(run)
    launches.value++
  })

  /** 撤销、重做挪动了选中的那块，它可能不在画面里，跟过去；没碰到它、只是要多等一会儿的，不动画面 */
  function follow(step: () => void) {
    const place = () => {
      const run = selecting.current.value
      return run && `${run.lane} ${run.due}`
    }
    const before = place()
    step()
    if (place() !== before) reveals.value++
  }

  const editContext = (): edits.EditContext => ({
    now: now.value,
    newId: () => crypto.randomUUID(),
    nameOf,
  })

  const files = computed<TimelineFile[]>(() => {
    const seen = new Map<string, TimelineFile>()
    for (const item of plan.value.queues.flatMap(queue => queue.items)) {
      if (!item.file || seen.has(item.file)) continue
      const estimate = data.fileEstimates.value[item.file] ?? null
      seen.set(item.file, { path: item.file, name: fileName(item.file), lane: item.lane, estimate })
    }
    return [...seen.values()]
  })

  function addFile(path: string) {
    if (!files.value.some(file => file.path === path)) {
      editing.edit(before => edits.insertFile(before, path, editContext()))
    }
    selecting.selectFile(path)
  }

  return {
    loading: data.loading,
    error: data.error,
    reload: data.reload,
    clock,
    now,
    beat,
    plan,
    // 只手动点的、空的队列不用提
    hidden: computed(() => data.saved.value.hidden.filter(({ reason }) => reason === 'undrawn')),
    scripts: data.scripts,
    files,
    lanes: useLaneViews(plan, runs, data.scripts),
    runs,
    gaps: computed(() => projection.value.gaps),
    live,
    scriptOf,
    queueOf: itemId => (itemId ? (edits.queueOf(plan.value, itemId) ?? undefined) : undefined),
    itemOf: itemId => (itemId ? (edits.itemOf(plan.value, itemId) ?? undefined) : undefined),
    runtimeOf: taskId => (taskId ? getTaskRuntimeState(taskId) : undefined),
    logOf: data.logOf,

    selection: selecting.selection,
    current: selecting.current,
    tab: selecting.tab,
    picking: selecting.picking,
    picks: selecting.picks,
    selectRun: selecting.selectRun,
    selectScript: selecting.selectScript,
    selectFile: selecting.selectFile,
    revealCurrent: () => void reveals.value++,
    reveals: computed(() => reveals.value),
    logAt: selecting.logAt,

    ...commands,
    start: (scriptId, userIds) =>
      launch(scriptId, userIds, () => commands.start(scriptId, userIds)),
    startFrom: itemId => launch(itemId, null, () => commands.startFrom(itemId)),
    isStarting,
    launches: computed(() => launches.value),

    edit: editing.edit,
    addFile,
    undo: () => follow(editing.undo),
    redo: () => follow(editing.redo),
    canUndo: editing.canUndo,
    canRedo: editing.canRedo,
    editStep: editing.editStep,
    realId: editing.realId,
    preview: editing.preview,

    addableLanes: computed(() => {
      // 拖着的时候预览里已经加上了那一行，还得能找到它
      const shown = new Set([
        ...editing.settled.value.lanes.map(lane => lane.id),
        ...extraLanes.value.split('\n'),
      ])
      const rest = data.addableLanes.value.filter(({ id }) => !shown.has(id))
      if (rest.some(lane => lane.kind === 'background')) return rest
      let n = 1
      while (shown.has(`bg:${n}`)) n++
      return [...rest, data.laneOf(`bg:${n}`)]
    }),
    addLane: laneId => void data.saveRows([...rowIds(), laneId]),
    removeLane: laneId => void data.saveRows(rowIds().filter(id => id !== laneId)),
    moveLane: (laneId, by) => {
      const ids = rowIds()
      const at = ids.indexOf(laneId)
      const to = at + by
      if (at < 0 || to < 0 || to >= ids.length) return
      ids.splice(to, 0, ...ids.splice(at, 1))
      void data.saveRows(ids)
    },
    renameLane: (laneId, name) => void data.saveRows(rowIds(), { [laneId]: name }),
    collapsed,
    lifted,
  }
}
