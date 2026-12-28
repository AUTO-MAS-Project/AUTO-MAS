<template>
  <PageSurface
    padding="none"
    :scrollable="false"
    class="timeline-board"
    :aria-label="t('core.timeline.title')"
  >
    <BoardToolbar :failures="failures" />

    <div
      class="board-grid"
      :class="{ above: view.moreAbove.value, below: view.moreBelow.value }"
      :style="{ '--lane-height': `${view.laneHeight.value}px` }"
      @wheel.prevent="onWheel"
    >
      <div class="corner"></div>
      <BoardRuler :guide="drag.state.guide" />

      <div class="heads">
        <div :style="{ transform: `translateY(${-view.top.value}px)` }">
          <LaneHeader
            v-for="entry in lanes"
            :key="entry.lane.id"
            :entry="entry"
            :drag="drag.state"
            @pick="pickItem"
          />
          <AddLane :target="drag.state.active && drag.state.lane === 'new'" @added="showLast" />
        </div>
      </div>

      <div
        :ref="setScroller"
        class="lanes"
        @scroll.passive="view.sync()"
        @pointerdown="pan"
        @contextmenu.prevent
      >
        <div
          class="lanes-inner"
          :class="{ gliding }"
          :style="{
            width: `${view.weekWidth.value}px`,
            '--grid-step': `${view.gridStep.value * view.scale.value}px`,
          }"
        >
          <div
            v-for="{ lane } in lanes"
            :key="lane.id"
            class="lane"
            :class="laneClass(lane.id)"
            :style="{ '--lane-color': lane.color }"
          ></div>
          <div class="lane new" :class="{ target: drag.state.active && drag.state.lane === 'new' }">
            <a-button
              v-if="ctx.hidden.value.length"
              type="link"
              size="small"
              class="undrawn"
              :style="{ left: `${view.left.value}px` }"
              @pointerdown.stop
              @click="navigateTo('/queue', { query: { classic: 1 } })"
            >
              {{ t('core.timeline.lane.hidden', { n: ctx.hidden.value.length }) }}
            </a-button>
          </div>
          <i class="grid-lines"></i>
          <i v-for="day in 6" :key="day" class="day-line" :style="{ left: dayLine(day) }"></i>
          <i class="past" :style="{ width: `${Math.max(0, nowX)}px` }"></i>
          <i
            v-for="gap in sleeps"
            :key="gap.key"
            class="asleep"
            :style="{ left: `${gap.x}px`, width: `${gap.width}px` }"
          ></i>
          <i
            v-for="wire in wires"
            :key="wire.key"
            class="wire"
            :class="{ up: wire.up, strong: wire.strong }"
            :style="{
              left: `${wire.x}px`,
              top: `${wire.y}px`,
              width: `${wire.width}px`,
              height: `${wire.height}px`,
            }"
          ></i>

          <LaneBlocks
            v-for="(entry, i) in lanes"
            :key="entry.lane.id"
            :entry="entry"
            :label-of="labelOf"
            :class="{ dark: isDark(entry.lane.id) }"
            :style="{ top: `${i * view.laneHeight.value}px`, '--lane-color': entry.lane.color }"
            @press="press"
            @resize="drag.pressEdge"
            @menu="openMenu"
            @hover="hover"
            @leave="leave"
            @key="onBlockKey"
          />

          <i class="now-line" :style="{ left: `${nowX}px` }"></i>
          <div v-if="hole" class="hole" :class="{ new: hole.isNew }" :style="hole.style">
            {{ drag.state.active ? '' : t('core.timeline.block.hole') }}
          </div>
          <i
            v-if="drag.state.guide !== null"
            class="guide"
            :style="{ left: `${view.x(drag.state.guide)}px` }"
          ></i>
        </div>
      </div>

      <div class="corner"></div>
      <WeekSlider />
    </div>

    <DragHint v-if="drag.state.active" :drag="drag.state" />
    <BlockTip v-if="tip && !drag.state.active && !menu" v-bind="tip" />
    <ClipMenu v-if="menu" :key="menu.id" v-bind="menu" @close="menu = null" />
  </PageSurface>
</template>

<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import type { ComponentPublicInstance } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { PageSurface } from '@/components/ui'
import { navigateTo } from '@/router'
import { useTimelineContext } from '../context'
import { DAY } from '../model/clock'
import { isScheduled } from '../model/edit'
import { isOver } from '../model/runRules'
import type { Minute } from '../model/types'
import { useLaneColor } from '../useLaneViews'
import AddLane from './AddLane.vue'
import BlockTip from './BlockTip.vue'
import BoardRuler from './BoardRuler.vue'
import BoardToolbar from './BoardToolbar.vue'
import ClipMenu from './ClipMenu.vue'
import DragHint from './DragHint.vue'
import LaneBlocks from './LaneBlocks.vue'
import LaneHeader from './LaneHeader.vue'
import WeekSlider from './WeekSlider.vue'
import type { BlockView } from './blockModel'
import { trackPointer } from './trackPointer'
import { useBlockTip } from './useBlockTip'
import { useBoardBlocks } from './useBoardBlocks'
import { createBoardDrag } from './useBoardDrag'
import { useBoardKeys } from './useBoardKeys'
import { createBoardView, provideBoardView } from './useBoardView'
import { useRunText } from './useRunText'

const ctx = useTimelineContext()
const laneColor = useLaneColor()
const text = useRunText()
const { t } = text
const view = provideBoardView(createBoardView(ctx))
const drag = createBoardDrag(ctx, view, text)
const { lanes, labelOf, wires, sleeps, failures, gliding } = useBoardBlocks(
  ctx,
  view,
  drag.state,
  text
)

const nowX = computed(() => view.x(ctx.beat.value))
const dayLine = (day: number) => `${day * DAY * view.scale.value}px`

const setScroller = (el: Element | ComponentPublicInstance | null) => {
  view.scroller.value = el as HTMLElement | null
}
useResizeObserver(view.scroller, () => view.measure())

// ---- 拖着的时候哪几行亮、哪几行暗

const isDark = (laneId: string) => drag.state.moving && !drag.state.allowed.has(laneId)
const laneClass = (laneId: string) => ({
  target: drag.state.active && drag.state.lane === laneId,
  dark: isDark(laneId),
  raised: drag.state.moving && drag.state.picky && drag.state.allowed.has(laneId),
})

const hole = computed(() => {
  const spot = drag.hint()
  if (!spot || ctx.preview.value?.queues.some(isScheduled)) return null
  const lane = lanes.value.find(entry => entry.lane.id === spot.lane)?.lane
  const row = lane ? view.laneTop(lane.id) : lanes.value.length * view.laneHeight.value
  return {
    isNew: !lane,
    style: {
      '--lane-color': laneColor(spot.lane) ?? 'var(--ant-color-text-tertiary)',
      left: `${view.x(spot.minute)}px`,
      top: `${row}px`,
      width: `${spot.length * view.scale.value - 2}px`,
    },
  }
})

// ---- 移动

function pan(event: PointerEvent) {
  const el = view.scroller.value
  if (event.button > 1 || !event.isPrimary || !el) return
  const { clientX, clientY } = event
  const { scrollLeft, scrollTop } = el
  trackPointer(move => {
    view.follow.value = false
    el.scrollLeft = scrollLeft - (move.clientX - clientX)
    el.scrollTop = scrollTop - (move.clientY - clientY)
    view.sync()
  })
}

function onWheel(event: WheelEvent) {
  leave()
  view.onWheel(event)
}

const showLast = () => {
  const last = ctx.lanes.value.at(-1)
  if (last) view.revealLane(last.id)
}

// ---- 选中

function select(block: BlockView, minute?: Minute) {
  ctx.selectRun(block.run, isOver(block.run) ? minute : undefined)
  view.revealLane(block.run.lane)
}

const press = (event: PointerEvent, block: BlockView) =>
  drag.pressBlock(
    event,
    block,
    minute => select(block, minute),
    () => pan(event)
  )

/** 从行菜单里点一项：跳到它下一次跑的地方。 */
function pickItem(itemId: string) {
  const run = ctx.runs.value.find(
    other => other.itemId === itemId && (other.state === 'plan' || other.state === 'running')
  )
  if (!run) return
  view.reveal(run.start ?? run.due)
  ctx.selectRun(run)
}

// ---- 右键、提示、键盘

const { tip, hover, leave } = useBlockTip(() => lanes.value.flatMap(entry => entry.blocks))

interface MenuProps {
  id: number
  block: BlockView
  anchor: DOMRect
  x: number
  focusLink: boolean
}

const menu = ref<MenuProps | null>(null)
let menuId = 0

function openMenu(event: MouseEvent, block: BlockView, focusLink = false) {
  const anchor = (event.currentTarget as HTMLElement).getBoundingClientRect()
  leave()
  ctx.selectRun(block.run)
  const x = event.clientX - (focusLink ? 142 : 40)
  menu.value = { id: ++menuId, block, anchor, x, focusLink }
}

// 块换了先后，浏览器不一定再发「离开」；手指长按出了菜单也能接着拖
watch(
  () => drag.state.active,
  () => {
    leave()
    menu.value = null
  }
)

const { onBlockKey, listen } = useBoardKeys(ctx, view, text, select)

function activate(on: boolean) {
  drag.activate(on)
  listen(on)
  if (on) return
  leave()
  menu.value = null
}
onMounted(() => {
  view.measure()
  view.goNow()
  activate(true)
})
onActivated(() => {
  activate(true)
  // 缓存起来的页面拿回来时，滚动位置会归零
  if (view.follow.value) view.goNow()
  else view.scrollTo(view.from.value)
})
onDeactivated(() => activate(false))
onBeforeUnmount(() => activate(false))
</script>

<style scoped src="./timelineBoard.css"></style>

<style>
/* 拖的时候整页都是抓着的光标，也不选中字 */
.timeline-dragging,
.timeline-dragging * {
  cursor: grabbing !important;
  user-select: none;
}

.timeline-tracking * {
  user-select: none;
}
</style>
