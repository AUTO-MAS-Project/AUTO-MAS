import { computed, ref, watch } from 'vue'
import type { LaneView, TimelineContext } from '../context'
import { idleLive } from '../engine/live'
import { projectTimeline } from '../engine/project'
import { DAY, dayOf } from '../model/clock'
import { dormantQueues, nextSlotAt } from '../model/edit'
import { reuse } from '../model/reuse'
import { estimateOf, isBusy } from '../model/runRules'
import type { Minute, TimelineRun } from '../model/types'
import { blockLabel, laneBlocks } from './blockModel'
import type { BlockEnv, BlockView } from './blockModel'
import { heldKey } from './dragPlan'
import type { DragState } from './dragSession'
import { endOf, findGlue, findJumps, roundHeads, stackRuns, startOf } from './roundMarks'
import type { BoardView } from './useBoardView'
import type { RunText } from './useRunText'

const GLIDE_MS = 360
/** 露出来的块比这还多就不滑：每一帧都要重排，拖起来一顿一顿的 */
const GLIDE_MOST = 300

export interface LaneBoard {
  lane: LaneView
  blocks: BlockView[]
  /** 有跑着的、排着的，行头给停止按钮 */
  busy: boolean
  note: string
}

export interface Wire {
  key: string
  up: boolean
  /** 选中的那一串 */
  strong: boolean
  x: number
  y: number
  width: number
  height: number
}

/** 时间轴上要画的：每一行的块和行头那句话，跨行的连线，睡着的时段。 */
export function useBoardBlocks(
  ctx: TimelineContext,
  view: BoardView,
  drag: DragState,
  text: RunText
) {
  const { t, words } = text

  const estimates = {
    scriptOf: ctx.scriptOf,
    fileOf: (path: string) => ctx.files.value.find(file => file.path === path)?.estimate,
  }

  /** 停用的队列不推算，照开着的样子另推一遍，淡一些画出来，不然没地方点「启用」。 */
  const dormant = computed(() => dormantQueues(ctx.preview.value ?? ctx.plan.value))
  const paused = computed<TimelineRun[]>(() => {
    const plan = ctx.preview.value ?? ctx.plan.value
    const { ids, queues } = dormant.value
    if (!ids.size) return []
    const live = idleLive(ctx.beat.value)
    const until = Math.max(view.weekEnd.value, live.now + DAY)
    const { weekdayOf } = ctx.clock.value
    return projectTimeline({ ...plan, queues }, live, until, {
      estimateOf: item => estimateOf(item, estimates),
      weekdayOf,
      wakeEnabled: false,
      takesTurns: id => ctx.scriptOf(id)?.takesTurns ?? false,
    }).runs.filter(run => run.itemId !== null && ids.has(run.queueId!))
  })
  const queues = computed(() => new Map(ctx.plan.value.queues.map(queue => [queue.id, queue])))
  const queueOf = ({ queueId }: TimelineRun) =>
    queueId === null ? undefined : queues.value.get(queueId)

  const runs = computed(() => {
    if (!paused.value.length) return ctx.runs.value
    const at = (run: TimelineRun) => run.start ?? run.due
    return [...ctx.runs.value, ...paused.value].sort((a, b) => at(a) - at(b))
  })
  const ids = computed(() => {
    const counts = new Map<string, number>()
    return new Map(
      runs.value.map(run => {
        const item = run.queueId === null && run.itemId === null ? run.key : heldKey(run)
        const nth = (counts.get(item) ?? 0) + 1
        counts.set(item, nth)
        return [run.key, `${item}#${nth}`]
      })
    )
  })
  const heads = computed(() => roundHeads(runs.value))
  const seats = computed(() => stackRuns(runs.value))
  const glued = computed(() => findGlue(runs.value, seats.value))
  /** 右上在给左上的托管挑账号时，时间轴上不圈哪一块 */
  const shown = computed(() => (ctx.picking.value ? null : ctx.current.value))

  const env = computed<BlockEnv>(() => ({
    t,
    time: words.time,
    when: words.when,
    stateOf: text.stateText,
    nameOf: text.targetName,
    now: ctx.beat.value,
    scale: view.scale.value,
    laneHeight: view.laneHeight.value,
    left: view.left.value,
    width: view.width.value,
    weekEnd: view.weekEnd.value,
    x: view.x,
    isFresh: run => run.scriptId !== null && ctx.scriptOf(run.scriptId)?.estimate === null,
    isPaused: run => run.state === 'plan' && dormant.value.ids.has(run.queueId ?? ''),
    queueOf,
    headOf: run => heads.value.get(run.round),
    idOf: run => ids.value.get(run.key) ?? run.key,
    selectedKey: shown.value?.key ?? null,
    selectedItemId: shown.value?.itemId ?? null,
    dragging: drag.held,
    glued: glued.value,
    seats: seats.value,
    gaps: ctx.gaps.value,
  }))

  const labelOf = ({ run }: BlockView) => blockLabel(run, env.value)

  function noteOf(lane: LaneView, own: TimelineRun[]): string {
    const active = own.filter(run => isBusy(run) && run.power === null)
    const power = own.find(
      run => run.power !== null && (run.state === 'running' || run.state === 'waiting')
    )
    if (active.some(run => run.state === 'running')) {
      return t('core.timeline.lane.running')
    }
    if (power) return text.stateText(power)
    if (active.some(run => run.state === 'waiting')) return t('core.timeline.panel.state.queued')
    const next = active.find(run => run.state === 'next')
    if (next) return t('core.timeline.bar.next', { time: words.when(next.start ?? next.due) })
    if (lane.next !== null) return t('core.timeline.bar.next', { time: words.when(lane.next) })
    const off = ctx.gaps.value.some(({ until }) => until === null)
    const { weekdayOf } = ctx.clock.value
    const planned = ctx.plan.value.queues.some(
      ({ items, paused, loop, follow, slots }) =>
        !paused &&
        items.some(item => item.lane === lane.id) &&
        (loop !== null || follow !== null || nextSlotAt(slots, ctx.beat.value, weekdayOf) !== null)
    )
    return t(off && planned ? 'core.timeline.lane.waitBoot' : 'core.timeline.panel.idle.none')
  }

  const lanes = computed<LaneBoard[]>((old = []) => {
    // 收着的时候看不见，不算
    if (ctx.collapsed.value) return old
    const drawn = new Map(old.flatMap(entry => entry.blocks).map(block => [block.id, block]))
    return ctx.lanes.value.map(lane => {
      const own = runs.value.filter(run => run.lane === lane.id)
      return {
        lane,
        blocks: laneBlocks(own, env.value).map(block => reuse(block, drawn.get(block.id))),
        busy: own.some(isBusy),
        note: noteOf(lane, own),
      }
    })
  })

  const jumps = computed(() => findJumps(runs.value, run => queueOf(run)?.follow?.queueId))

  /**
   * 前后两块不在一行的，连一条线。脚本文件总在后台那一行，隔几分钟接上的也看不出接着谁，一直连着；
   * 旧队列里跨行的几个托管，选中时才连。
   */
  const wires = computed<Wire[]>(() => {
    // 收着的时候看不见，不算
    if (ctx.collapsed.value || drag.active) return []
    const chosen = shown.value?.round
    const middle = (laneId: string) => view.laneTop(laneId) + view.laneHeight.value / 2 - 2
    return jumps.value.flatMap(({ from, to, follows }) => {
      const strong = chosen !== undefined && (from.round === chosen || to.round === chosen)
      if (!strong && !follows && from.file === null && to.file === null) return []
      if (endOf(from) > view.to.value || startOf(to) < view.from.value) return []
      const [a, b] = [middle(from.lane), middle(to.lane)]
      const x = view.x(endOf(from))
      return {
        key: to.key,
        up: b < a,
        strong,
        x,
        y: Math.min(a, b),
        // 隔着的那一段已经有虚线了
        width: follows ? 0 : Math.max(0, view.x(startOf(to)) - x),
        height: Math.abs(b - a),
      }
    })
  })

  const sleeps = computed(() =>
    ctx.gaps.value
      .filter(({ from, until }) => (until ?? Infinity) > view.from.value && from < view.to.value)
      .map(({ from, until }) => ({
        key: from,
        x: view.x(from),
        width: (Math.min(until ?? Infinity, view.weekEnd.value) - from) * view.scale.value,
      }))
  )

  /** 哪天出过错，和那天第一次出错是几点。 */
  const failures = computed(() => {
    const days = new Map<number, Minute>()
    for (const { state, start, due } of ctx.runs.value) {
      const at = start ?? due
      if (state === 'failed' && !days.has(dayOf(at))) days.set(dayOf(at), at)
    }
    return days
  })

  /** 改了安排，受影响的块滑到新位置；缩放、滚动、走时不滑。 */
  const gliding = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined
  watch([ctx.plan, ctx.preview], () => {
    const count = lanes.value.reduce((sum, { blocks }) => sum + blocks.length, 0)
    gliding.value = count <= GLIDE_MOST
    clearTimeout(timer)
    timer = setTimeout(() => (gliding.value = false), GLIDE_MS)
  })

  return { lanes, labelOf, wires, sleeps, failures, gliding }
}
