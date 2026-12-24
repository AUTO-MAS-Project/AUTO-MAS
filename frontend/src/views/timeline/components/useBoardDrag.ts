import { nextTick, onScopeDispose } from 'vue'
import { message } from 'ant-design-vue'
import type { TimelineContext } from '../context'
import {
  dragGroup,
  isScheduled,
  itemOf,
  pickLane,
  queueById,
  resolveDrop,
  setEstimate,
  staysManual,
} from '../model/edit'
import type { DragSource, DropResult, EditContext, Placed } from '../model/edit'
import { MAX_MINUTES } from '../model/editBase'
import { FILE_LANE, leadOf } from '../model/fileQueue'
import { isBusy } from '../model/runRules'
import type { Minute, TimelinePlan, TimelineRun } from '../model/types'
import type { BlockView } from './blockModel'
import { createDragLabels } from './dragLabels'
import { applyDrop, heldKey, joinedOnce, realRun, withoutDragged, withRealIds } from './dragPlan'
import type { Dragged } from './dragPlan'
import { createDragState, createState } from './dragSession'
import type { Note, Session } from './dragSession'
import { createFileDrop } from './fileDrop'
import { press } from './pressDrag'
import type { Point } from './pressDrag'
import { endOf, startOf, stackRuns } from './roundMarks'
import type { BoardView } from './useBoardView'
import { useRemove } from './useRemove'
import type { RunText } from './useRunText'

/** 靠上下边多近、左右边多近开始滚 */
const EDGE_Y = 22
const EDGE_X = 36
/** 在左右边上停几拍才滚，路过不算 */
const EDGE_WAIT = 8
const HINT_LENGTH = 30

/** 从左上拖进来的：托管（可以只带几个账号）、脚本文件，或者完成后的动作，三选一。 */
export interface BinPayload {
  scriptId?: string
  /** null 或不给 = 全部账号 */
  users?: string[] | null
  file?: string
  power?: string
}

interface Board {
  begin(payload: BinPayload, point: Point): boolean
  move(point: Point): void
  end(ok: boolean): void
  scroll(point: Point): boolean
}

type Origin = Pick<Session, 'script' | 'isFile'>

/** 同一刻页面上只有一条时间轴，左上那边靠它找到落点。 */
let board: Board | null = null

/** 从左上按下一项时调它：挪起来就开始往时间轴上拖，没挪就什么都不做，点击照旧。 */
export function startBinDrag(event: PointerEvent, payload: BinPayload): void {
  press(event, {
    start: point => board?.begin(payload, point) ?? false,
    move: point => board?.move(point),
    end: ok => board?.end(ok),
    scroll: point => board?.scroll(point) ?? false,
  })
}

export function createBoardDrag(ctx: TimelineContext, view: BoardView, text: RunText) {
  const { t, words } = text
  const state = createDragState()
  const { nowLabel, draggedName, labelOf, notesOf } = createDragLabels(ctx, text)
  const { notice } = useRemove(ctx, text)
  let session: Session | null = null
  let stay = 0

  const inside = ({ clientX, clientY }: Point): DOMRect | null => {
    const box = view.scroller.value?.getBoundingClientRect()
    if (!box || clientX < box.left || clientX > box.right) return null
    return clientY < box.top || clientY > box.bottom ? null : box
  }

  /** 新用户一块都没排的时候，托管那一行上的虚框；它的行还没显示的，画在会加上的那一行。 */
  function hint(): { lane: string; minute: Minute; length: number } | null {
    // 拖起来以后安排里带着预览，照拖之前的看
    const { lanes, queues } = session?.plan ?? ctx.plan.value
    if (queues.some(isScheduled) || ctx.live.value.length) return null
    const homes = ctx.scripts.value.flatMap(script => script.lane ?? [])
    const lane = homes.find(id => lanes.some(row => row.id === id)) ?? homes[0]
    if (lane === undefined) return null
    const minute = Math.ceil((ctx.now.value + 20) / 30) * 30
    return { lane, minute, length: HINT_LENGTH }
  }

  /** 每次改预览都从头改一遍，id 要和上一次一样，画着的块才不会一直换新的。 */
  function editing({ ids }: Session): EditContext {
    let next = 0
    return text.editContext(() => (ids[next++] ??= text.createId()))
  }

  /** 照另一份安排推一遍。推算是跟着 preview 走的，借它算完马上换回来，中间不会画出来。 */
  function runsOf(plan: TimelinePlan): TimelineRun[] {
    const before = ctx.preview.value
    ctx.preview.value = plan
    const runs = ctx.runs.value
    ctx.preview.value = before
    return runs
  }

  /** 跟着换行的每一项各能放哪几行；脚本文件能粘在哪一行的队列上都行，旧队列里在别的行的不跟着换，不看。 */
  function placesOf(plan: TimelinePlan, run: TimelineRun | null, { script }: Origin) {
    if (!run?.itemId) return [script?.lanes ?? null]
    return dragGroup(plan, run.itemId)
      .map(id => itemOf(plan, id))
      .filter(item => item?.lane === run.lane)
      .map(item => ctx.scriptOf(item?.scriptId ?? null)?.lanes ?? null)
  }

  /** 放不了这一行的话，交回它能放的那几行 */
  const blockedOn = ({ places }: Session, lane: string): readonly string[] | null =>
    places.find(lanes => lanes !== null && !lanes.includes(lane)) ?? null

  function open(
    dragged: Dragged,
    more: Origin & Pick<Session, 'source'>,
    origin?: Session['origin']
  ) {
    const plan = ctx.plan.value
    const run = dragged.kind === 'run' ? dragged.run : null
    const isPower = dragged.kind === 'power' || (run !== null && run.power !== null)
    const home = more.script ? more.script.lane : isPower ? null : (run?.lane ?? FILE_LANE)
    session = {
      dragged,
      ...more,
      places: placesOf(plan, run, more),
      home,
      from: run ? run.lane : home,
      plan,
      runs: { moved: [], full: [] },
      origin,
      allowed: [],
      ids: [],
      unfolded: ctx.collapsed.value,
      drop: null,
    }
    const current = session
    const allowed = plan.lanes.map(({ id }) => id).filter(id => isPower || !blockedOn(current, id))
    session.allowed = allowed
    const base = withoutDragged(plan, dragged, editing(session))
    session.runs = { moved: runsOf(base), full: ctx.runs.value }
    ctx.collapsed.value = false
    const lanes = more.script?.lanes ?? []
    Object.assign(state, createState(), {
      active: true,
      moving: true,
      allowed: new Set(allowed),
      picky: more.script !== null && !lanes.some(id => id.startsWith('bg:')),
      only: lanes.length === 1 ? lanes[0] : null,
      picture: {
        scriptId: run?.scriptId ?? more.script?.id ?? null,
        power: run?.power ?? (dragged.kind === 'power' ? dragged.signal : null),
      },
    })
    if (run) return
    // 能放的行一行都没露出来，先滚出来；收着的要等展开以后才量得到
    const target = home && allowed.includes(home) ? home : allowed[0]
    if (target === undefined || isPower) return
    const show = () => allowed.some(view.laneVisible) || view.revealLane(target)
    if (session.unfolded) setTimeout(() => session && show(), 300)
    else show()
  }

  function begin({ scriptId, users, file, power }: BinPayload): boolean {
    if (power) {
      const dragged: Dragged = { kind: 'power', signal: power, name: text.powerName(power) }
      open(dragged, { script: null, isFile: false, source: { kind: 'power', grab: null } })
      return true
    }
    const script = scriptId ? (ctx.scriptOf(scriptId) ?? null) : null
    if (!script && file === undefined) return false
    if (script && !script.lanes.length) {
      void message.warning(t('core.timeline.panel.noDevice'))
      return false
    }
    const item = { scriptId: script?.id ?? null, file: file ?? null, users: users ?? null }
    const source: DragSource = { kind: 'item', grab: null }
    open({ kind: 'item', item }, { script, isFile: !script, source })
    return true
  }

  /** 主角带着整条走，前面粘着脚本文件的，左边从整条的开头算。 */
  function headAt(block: BlockView): Minute {
    const { run } = block
    if (run.power !== null || !isLead(run)) return block.at
    const round = ctx.runs.value.filter(
      other => other.round === run.round && other.index < run.index && other.start !== null
    )
    return Math.min(block.at, ...round.map(startOf))
  }

  const queueOf = ({ queueId }: TimelineRun) =>
    ctx.plan.value.queues.find(({ id }) => id === queueId)
  const isLead = (run: TimelineRun): boolean => leadOf(queueOf(run)?.items ?? [])?.id === run.itemId

  function sourceOf(run: TimelineRun, grab: number): DragSource {
    if (run.power !== null) return { kind: 'power', grab }
    if (!queueOf(run)?.loop || run.trigger !== 'cycle' || !isLead(run))
      return { kind: 'item', grab }
    const start = run.occurrence
    const dues = ctx.runs.value
      .filter(other => other.queueId === run.queueId && other.trigger === 'cycle')
      .filter(other => other.state === 'plan')
      .map(({ occurrence }) => occurrence)
    return { kind: 'loop', grab, lane: run.lane, start, first: Math.min(start, ...dues) }
  }

  function pressBlock(event: PointerEvent, block: BlockView, click: (minute: Minute) => void) {
    const { run } = block
    const at = headAt(block)
    const grab = view.minuteAt(event.clientX) - at
    press(event, {
      start() {
        if (!block.draggable) {
          if (block.sealed) {
            const time = words.time(run.occurrence)
            const queued = run.waitingId !== null
            void message.info(
              t(`core.timeline.toast.${queued ? 'queuedFixed' : 'roundFixed'}`, { time })
            )
          }
          return false
        }
        ctx.selectRun(run)
        const script = run.power === null ? (ctx.scriptOf(run.scriptId) ?? null) : null
        const dragged: Dragged = { kind: 'run', run, name: text.targetName(run) }
        const source = sourceOf(run, grab)
        open(dragged, { script, isFile: run.file !== null, source }, { lane: run.lane, at })
        return true
      },
      move,
      end,
      scroll,
      click: up => click(view.minuteAt(up.clientX)),
    })
  }

  /** 这一行为什么放不了 */
  function refusal(current: Session, laneId: string): string {
    const lanes = blockedOn(current, laneId)
    if (!lanes) return ''
    const [only, ...rest] = lanes
    return only !== undefined && !rest.length
      ? t('core.timeline.drag.onlyRow', { row: text.laneName(only) })
      : t('core.timeline.drag.needDesktop')
  }

  /** 鼠标指着哪一行，lane 为 null 是哪行都放不了；不在时间轴上是 null。 */
  function spotAt(
    point: Point,
    current: Session
  ): { lane: string | null; isNew: boolean; why: string } | null {
    const { plan, allowed, home } = current
    const box = inside(point)
    if (!box) return null
    const lanes = plan.lanes.map(({ id }) => id)
    const position = (point.clientY - box.top + view.top.value) / view.laneHeight.value
    const over = lanes[Math.floor(position)]
    const whyNot = (id: string) => refusal(current, id)
    const why = over === undefined || allowed.includes(over) ? '' : whyNot(over)
    const spot = pickLane(lanes, allowed, home, position)
    if (spot) return { ...spot, why }
    return { lane: null, isNew: false, why: why || whyNot(home ?? lanes[0] ?? '') }
  }

  /** 鼠标底下有几块上下错开着的，只看指着的那一层。 */
  function runsAt(point: Point, lane: string, runs: TimelineRun[]): TimelineRun[] {
    const minute = view.minuteAt(point.clientX)
    const box = view.scroller.value?.getBoundingClientRect()
    const seats = stackRuns(runs.filter(run => run.lane === lane))
    if (!seats.size || !box) return runs
    const y =
      (point.clientY - box.top + view.top.value - view.laneTop(lane)) / view.laneHeight.value
    return runs.filter(run => {
      const seat = seats.get(run.key)
      if (!seat || minute < startOf(run) || minute > endOf(run)) return true
      return seat.row === Math.min(seat.rows - 1, Math.max(0, Math.floor(y * seat.rows)))
    })
  }

  function resolve(point: Point, current: Session, lane: string, copy: boolean): DropResult {
    const isBin = current.dragged.kind === 'item' && !current.isFile
    return resolveDrop({
      source: current.source,
      lane,
      home: current.home,
      isFile: current.isFile,
      origin: current.origin,
      minute: view.minuteAt(point.clientX),
      now: ctx.now.value,
      pxPerMinute: view.scale.value,
      snap: view.snap.value,
      shift: point.shiftKey,
      alt: copy,
      runs: runsAt(point, lane, copy ? current.runs.full : current.runs.moved),
      hint: isBin ? hint() : null,
    })
  }

  function move(point: Point) {
    const current = session
    if (!current) return
    const { dragged } = current
    const copy = dragged.kind === 'run' && point.altKey && !dragged.run.power
    const spot = spotAt(point, current)
    current.drop = null
    Object.assign(state, {
      x: point.clientX,
      y: point.clientY,
      over: spot !== null,
      refused: spot?.lane === null,
      lane: spot?.isNew ? 'new' : (spot?.lane ?? null),
      // 会新加的那一行也是能放的，不能跟着别的行一起暗下去
      allowed: new Set(spot?.isNew ? [...current.allowed, spot.lane!] : current.allowed),
      notes: [],
    })
    if (!spot || spot.lane === null) {
      return idle(spot ? spot.why : draggedName(current))
    }
    const result = resolve(point, current, spot.lane, copy)
    if (result.kind === 'refused') {
      state.refused = true
      const row = { row: text.laneName(current.home ?? spot.lane) }
      return idle(
        result.reason === 'past'
          ? t('core.timeline.drag.past')
          : t('core.timeline.drag.onlyRow', row)
      )
    }
    const why: Note = { text: spot.why, icon: state.only === null ? undefined : 'lock' }
    if (result.kind === 'still') {
      still(dragged, result.guide)
      if (why.text) state.notes = [why]
      return
    }
    const newLane = spot.isNew
      ? (ctx.addableLanes.value.find(lane => lane.id === spot.lane) ?? null)
      : null
    current.drop = { result, lane: spot.lane, newLane, copy }
    if (result.kind === 'now') {
      idle(nowLabel(dragged))
      state.guide = result.guide
      const busy = dragged.kind === 'item' && busyOn(spot.lane)
      if (busy) {
        const name = text.targetName(busy)
        state.notes = [{ text: t('core.timeline.block.waitFor', { name }) }]
      }
      return
    }
    const placed = applyDrop(current.plan, dragged, result, current.drop, editing(current))
    ctx.preview.value = placed.plan
    state.held = new Set(placed.itemIds)
    state.guide = result.guide
    state.label = labelOf(current, placed.plan, placed.itemIds)
    // 没有块的动作不占行，时间轴把它画在第一行
    const held = leadIn(placed)
    if (result.kind === 'place' && held?.endsWith('/power')) {
      state.lane = ctx.lanes.value[0]?.id ?? null
    }
    const run = held === undefined ? null : nearest(held, result.guide)
    state.notes = notesOf(current, placed.plan, held, run, why)
  }

  /** 这一行正被谁占着，现在开也要等它；后台的不用等。 */
  const busyOn = (lane: string) =>
    lane.startsWith('bg:')
      ? undefined
      : ctx.runs.value.find(run => run.lane === lane && run.scriptId !== null && isBusy(run))

  /** 放下的几块里代表整条的那一块，不是粘在前面的脚本文件。 */
  const leadIn = ({ plan, itemIds }: Placed): string | undefined =>
    leadOf(itemIds.flatMap(id => itemOf(plan, id) ?? []))?.id ?? itemIds[0]

  /** 又回到原处：画面和没拖一样，只是还拿在手里。 */
  function still(dragged: Dragged, guide: Minute) {
    if (dragged.kind !== 'run') return
    idle(dragged.name)
    const run = realRun(dragged.run, ctx.realId)
    const item = ctx.itemOf(run.itemId)
    if (item) state.label = text.howText(item)
    state.held = new Set(item ? dragGroup(ctx.plan.value, item.id) : [heldKey(run)])
    state.guide = guide
  }

  /** 落不下去，或者不进计划：画面回到没拖的样子，只留影子上的字。 */
  function idle(label: string) {
    ctx.preview.value = null
    state.held = new Set()
    state.guide = null
    state.label = label
  }

  function nearest(held: string, guide: Minute): TimelineRun | null {
    const own = ctx.runs.value.filter(run => heldKey(run) === held && run.state === 'plan')
    const off = (run: TimelineRun) => Math.abs((run.start ?? run.due) - guide)
    return own.reduce<TimelineRun | null>((a, b) => (!a || off(b) < off(a) ? b : a), null)
  }

  function end(ok: boolean) {
    const current = session
    session = null
    ctx.preview.value = null
    Object.assign(state, createState())
    if (!current) return
    if (!ok || !current.drop) {
      if (current.unfolded) ctx.collapsed.value = true
      return
    }
    const { dragged, script } = current
    const { result } = current.drop
    if (result.kind === 'now') {
      if (dragged.kind === 'power') void ctx.setPowerOnce(dragged.signal)
      else if (script && dragged.kind === 'item') {
        void ctx.start(script.id, dragged.item.users ?? null)
      }
      return
    }
    commit(current, current.drop, result.guide)
  }

  function commit(current: Session, drop: NonNullable<Session['drop']>, guide: Minute) {
    const { dragged, result } = withRealIds(current.dragged, drop.result, ctx.realId)
    let held: string | undefined
    let moved = false
    const once = joinedOnce(ctx.plan.value, dragged, result)
    ctx.edit(now => {
      const placed = applyDrop(now, dragged, result, drop, editing(current))
      held = leadIn(placed)
      moved = placed.plan !== now
      return placed.plan
    })
    if (!moved) return
    const joined = once && queueById(ctx.plan.value, once.queueId)
    if (joined && staysManual(ctx.plan.value, joined)) notice(t('core.timeline.set.onceKept'))
    void nextTick(() => {
      const run = held === undefined ? null : nearest(held, guide)
      if (!run) return
      ctx.selectRun(run)
      if (dragged.kind === 'item') ctx.tab.value = 'accounts'
    })
  }

  /** 靠边滚动：上下边跟着滚行，左右边停一会儿再滚时间。 */
  function scroll({ clientX, clientY }: Point): boolean {
    const el = view.scroller.value
    const box = el?.getBoundingClientRect()
    if (!el || !box || clientX < box.left - EDGE_Y || clientX > box.right + EDGE_Y) return false
    const [top, left] = [el.scrollTop, el.scrollLeft]
    if (clientY > box.bottom - EDGE_Y && clientY < box.bottom + 30) el.scrollTop += 9
    if (clientY < box.top + EDGE_Y && clientY > box.top - 30) el.scrollTop -= 9
    const level = clientY >= box.top && clientY <= box.bottom
    // 往左只在左边还有没到的时间时滚，过去的反正排不了
    const back = level && clientX < box.left + EDGE_X && view.from.value > ctx.now.value
    const ahead = level && clientX > box.right - EDGE_X
    stay = back || ahead ? stay + 1 : 0
    if (stay > EDGE_WAIT) el.scrollLeft += back ? -14 : 14
    if (el.scrollTop === top && el.scrollLeft === left) return false
    view.follow.value = false
    view.sync()
    return true
  }

  /** 拖右边缘改预计。 */
  function pressEdge(event: PointerEvent, block: BlockView) {
    if (block.run.itemId === null) return
    const itemId = () => ctx.realId(block.run.itemId!)
    ctx.selectRun(block.run)
    let estimate = block.run.estimate
    press(event, {
      start() {
        Object.assign(state, createState(), { active: true, over: true })
        return true
      },
      move(point) {
        const { clientX, clientY } = point
        const wanted = Math.round(view.minuteAt(clientX) - block.at)
        estimate = Math.min(MAX_MINUTES, Math.max(1, wanted))
        state.held = new Set([itemId()])
        ctx.preview.value = setEstimate(ctx.plan.value, itemId(), estimate)
        const label = t('core.timeline.drag.estimate', { n: estimate })
        Object.assign(state, { x: clientX, y: clientY, guide: block.at + estimate, label })
      },
      end(ok) {
        ctx.preview.value = null
        Object.assign(state, createState())
        if (ok && estimate !== block.run.estimate) {
          ctx.edit(plan => setEstimate(plan, itemId(), estimate))
        }
      },
    })
  }

  const files = createFileDrop(ctx, text, {
    busy: () => session !== null && !session.isFile,
    active: () => session !== null && session.isFile && session.dragged.kind === 'item',
    begin: () => begin({ file: '' }),
    move,
    canDrop: () => session?.drop != null,
    drop(path) {
      if (session?.dragged.kind === 'item') session.dragged.item.file = path
      end(true)
    },
    cancel: () => end(false),
  })

  const self: Board = { begin, move, end, scroll }
  /** 页面切走时停用，切回来再接上。 */
  function activate(on: boolean) {
    if (on) board = self
    else if (board === self) board = null
    if (!on) end(false)
    files.listen(on)
  }
  onScopeDispose(() => activate(false))

  return { state, pressBlock, pressEdge, activate, hint }
}
