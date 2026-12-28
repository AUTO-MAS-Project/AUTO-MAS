import { computed, inject, nextTick, provide, ref, watch } from 'vue'
import type { InjectionKey } from 'vue'
import type { TimelineContext } from '../context'
import { DAY, dayOf, mod } from '../model/clock'
import type { Minute } from '../model/types'
import { ADD_ROW, ROW_MIN } from '../paneHeights'

const LANE_MAX = 84
const WEEK = 7 * DAY
const MAX_SCALE = 16
/** 最多往前、往后翻几周 */
export const WEEK_LIMIT = 1
const STEPS = [5, 10, 15, 30, 60, 120, 180, 360, 720, DAY]

/** 刻度隔多少分钟一格，字才不挤。 */
const gridStepOf = (scale: number): number => STEPS.find(step => step * scale >= 78) ?? DAY

/** 时间轴的位置和缩放：一次铺一周，横向滚动，坐标从这一周的周一 0 点数。 */
export function createBoardView(ctx: TimelineContext) {
  const scroller = ref<HTMLElement | null>(null)
  /** 一分钟几个像素 */
  const scale = ref(3.6)
  const left = ref(0)
  const top = ref(0)
  const width = ref(1000)
  const height = ref(300)
  const weekOffset = ref(0)
  /** 看着现在：竖线快走出去时自己跟上，手动滚过就不跟 */
  const follow = ref(true)
  const snap = ref(true)

  const weekStart = computed(() => (weekOffset.value * 7 - ctx.clock.value.weekdayOf(0)) * DAY)
  const weekEnd = computed(() => weekStart.value + WEEK)
  const weekWidth = computed(() => WEEK * scale.value)
  const x = (minute: Minute) => (minute - weekStart.value) * scale.value
  const from = computed(() => weekStart.value + left.value / scale.value)
  const to = computed(() => Math.min(weekEnd.value, from.value + width.value / scale.value))
  const gridStep = computed(() => gridStepOf(scale.value))

  const laneCount = computed(() => ctx.lanes.value.length)
  const laneHeight = computed(() => {
    const fit = Math.floor((height.value - ADD_ROW) / Math.max(1, laneCount.value))
    return Math.min(LANE_MAX, Math.max(ROW_MIN, fit))
  })
  const moreAbove = computed(() => top.value > 4)
  const moreBelow = computed(() => {
    const content = laneCount.value * laneHeight.value + ADD_ROW
    return content - height.value - top.value > 8
  })

  const clampScale = (value: number) => Math.min(MAX_SCALE, Math.max(width.value / WEEK, value))

  function sync() {
    const el = scroller.value
    if (!el) return
    left.value = el.scrollLeft
    top.value = el.scrollTop
  }

  function measure() {
    const el = scroller.value
    // 收着、切到别的页面时量出来是 0，不拿它算
    if (!el?.clientWidth || !el.clientHeight) return
    width.value = el.clientWidth
    height.value = el.clientHeight
    scale.value = clampScale(scale.value)
    sync()
  }

  function scrollTo(minute: Minute, at = 0, behavior: ScrollBehavior = 'auto') {
    const el = scroller.value
    if (!el) return
    el.scrollTo({ left: x(minute) - width.value * at, behavior })
    sync()
  }

  /** 缩放时 px 那一处的时刻不动。 */
  function zoomTo(value: number, px = width.value / 2) {
    const minute = from.value + px / scale.value
    scale.value = clampScale(value)
    void nextTick(() => {
      if (!scroller.value) return
      scroller.value.scrollLeft = x(minute) - px
      sync()
      // 放大到看不见「现在」，就是在看别处，不拉回去
      if (ctx.beat.value < from.value || ctx.beat.value > to.value) follow.value = false
    })
  }
  const zoomBy = (factor: number) => zoomTo(scale.value * factor)

  /** 看 a 到 b 这一段，拖最下面那条的两头用。 */
  function show(a: Minute, b: Minute) {
    follow.value = false
    scale.value = clampScale(width.value / (b - a))
    void nextTick(() => scrollTo(a))
  }

  function goNow() {
    weekOffset.value = 0
    follow.value = true
    void nextTick(() => scrollTo(ctx.now.value, 0.2))
  }

  function shiftWeek(step: -1 | 1) {
    weekOffset.value = Math.min(WEEK_LIMIT, Math.max(-WEEK_LIMIT, weekOffset.value + step))
    follow.value = false
    void nextTick(sync)
  }

  /** 有一刻没露出来就滚过去；翻到别的周去的也翻回来。 */
  function reveal(minute: Minute, behavior?: ScrollBehavior) {
    if (minute >= from.value && minute <= to.value - 30) return
    const week = Math.floor((minute - weekStart.value) / WEEK)
    if (Math.abs(weekOffset.value + week) > WEEK_LIMIT) return
    follow.value = false
    weekOffset.value += week
    // 换了一周整个画面都不一样，滑过去没有意义
    void nextTick(() => scrollTo(minute, 0.3, week ? 'auto' : behavior))
  }

  /** 停在一天里的同一时刻；有异常的跳到出错那次。 */
  function goDay(day: Minute, failedAt: Minute | null, isCurrent: boolean) {
    if (dayOf(day) === dayOf(ctx.now.value) && (failedAt === null || isCurrent)) return goNow()
    follow.value = false
    const half = (to.value - from.value) / 2
    if (failedAt !== null) return scrollTo(failedAt - half * 0.4)
    const offset = half > 300 ? DAY / 2 - half : Math.min(mod(from.value, DAY), DAY - half - 1)
    scrollTo(day + offset)
  }

  function onWheel(event: WheelEvent) {
    const el = scroller.value
    if (!el) return
    if (event.ctrlKey || event.altKey) {
      const px = event.clientX - el.getBoundingClientRect().left
      zoomTo(scale.value * Math.exp(-event.deltaY / 420), px)
      return
    }
    const before = el.scrollLeft
    // 行放不下就上下滚，放得下就左右移；按住 Shift 反过来
    const deep = el.scrollHeight - el.clientHeight > 8
    if (event.deltaX && !event.shiftKey) {
      el.scrollLeft += event.deltaX
      el.scrollTop += event.deltaY
    } else if (deep !== event.shiftKey) el.scrollTop += event.deltaY || event.deltaX
    else el.scrollLeft += event.deltaY || event.deltaX
    if (el.scrollLeft !== before) follow.value = false
    sync()
  }

  const laneTop = (laneId: string) =>
    ctx.lanes.value.findIndex(lane => lane.id === laneId) * laneHeight.value

  const laneVisible = (laneId: string) => {
    const y = laneTop(laneId)
    return y >= top.value - 4 && y + laneHeight.value <= top.value + height.value + 4
  }

  /** 这一行没露全就滚出来。 */
  function revealLane(laneId: string) {
    const el = scroller.value
    const y = laneTop(laneId)
    if (!el || y < 0 || laneVisible(laneId)) return
    el.scrollTop = y < top.value ? y : y + laneHeight.value - el.clientHeight
    sync()
  }

  /** 屏幕上的横坐标是几点。 */
  function minuteAt(clientX: number): Minute {
    const box = scroller.value?.getBoundingClientRect()
    return from.value + (clientX - (box?.left ?? 0)) / scale.value
  }

  watch(ctx.beat, now => {
    if (!follow.value || ctx.preview.value) return
    const at = x(now) - left.value
    if (at < 0 || at > width.value * 0.6) goNow()
  })
  // 那一行可能刚冒出来，等画好了再滚
  const afterDraw = { flush: 'post' } as const
  watch(
    ctx.launches,
    () => {
      goNow()
      if (ctx.current.value) revealLane(ctx.current.value.lane)
    },
    afterDraw
  )
  watch(
    ctx.reveals,
    () => {
      const run = ctx.current.value
      if (!run) return
      reveal(run.start ?? run.due, 'smooth')
      revealLane(run.lane)
    },
    afterDraw
  )
  // 过了零点基准日换了一天，正看着现在的跟过去
  watch(
    () => ctx.clock.value.base.getTime(),
    () => follow.value && goNow()
  )

  return {
    scroller,
    scale,
    left,
    top,
    width,
    height,
    weekOffset,
    weekStart,
    weekEnd,
    weekWidth,
    follow,
    snap,
    from,
    to,
    gridStep,
    laneHeight,
    moreAbove,
    moreBelow,
    x,
    sync,
    measure,
    scrollTo,
    zoomBy,
    show,
    goNow,
    goDay,
    shiftWeek,
    reveal,
    revealLane,
    laneVisible,
    laneTop,
    minuteAt,
    onWheel,
  }
}

export type BoardView = ReturnType<typeof createBoardView>

const KEY: InjectionKey<BoardView> = Symbol('timeline-board-view')

export function provideBoardView(view: BoardView): BoardView {
  provide(KEY, view)
  return view
}

export function useBoardView(): BoardView {
  const view = inject(KEY)
  if (!view) throw new Error('这个组件要放在时间轴里用')
  return view
}
