<template>
  <div class="week-slider">
    <div ref="track" class="track" @pointerdown="jump">
      <i class="now" :style="{ left: percent(ctx.beat.value) }"></i>
      <div
        class="thumb"
        :style="{
          left: percent(view.from.value),
          width: `${span(view.from.value, view.to.value)}%`,
        }"
        @pointerdown.stop="grab($event, 0)"
      >
        <u @pointerdown.stop="grab($event, -1)"></u>
        <u @pointerdown.stop="grab($event, 1)"></u>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useTimelineContext } from '../context'
import { DAY } from '../model/clock'
import type { Minute } from '../model/types'
import { trackPointer } from './trackPointer'
import { useBoardView } from './useBoardView'

/** 整周里正看着哪一段：拖中间移动，拖两头缩放。 */
const ctx = useTimelineContext()
const view = useBoardView()
const track = ref<HTMLElement | null>(null)

const WEEK = 7 * DAY
/** 最窄看一小时 */
const LEAST = 60

const share = (minute: Minute) =>
  Math.min(100, Math.max(0, ((minute - view.weekStart.value) / WEEK) * 100))
const percent = (minute: Minute) => `${share(minute)}%`
const span = (from: Minute, to: Minute) => share(to) - share(from)

function minuteAt({ clientX }: PointerEvent): Minute {
  const box = track.value?.getBoundingClientRect()
  if (!box?.width) return view.from.value
  return view.weekStart.value + ((clientX - box.left) / box.width) * WEEK
}

function jump(event: PointerEvent) {
  const go = (at: PointerEvent) => {
    view.follow.value = false
    view.scrollTo(minuteAt(at), 0.5)
  }
  go(event)
  trackPointer(go)
}

function grab(event: PointerEvent, edge: -1 | 0 | 1) {
  const start = minuteAt(event)
  const [from, to] = [view.from.value, view.to.value]
  view.follow.value = false
  trackPointer(move => {
    const by = minuteAt(move) - start
    if (edge === 0) view.scrollTo(from + by)
    else if (edge < 0) view.show(Math.min(from + by, to - LEAST), to)
    else view.show(from, Math.max(to + by, from + LEAST))
  })
}
</script>

<style scoped>
.week-slider {
  display: flex;
  align-items: center;
  padding: 0 10px;
  background: var(--timeline-bed-bg);
}

.track {
  position: relative;
  flex: 1;
  height: 100%;
  touch-action: none;
}

.track::before {
  position: absolute;
  inset: 8px 0 auto;
  height: 4px;
  border-radius: 2px;
  background: color-mix(in srgb, var(--ant-color-text) 12%, transparent);
  content: '';
}

.now {
  position: absolute;
  top: 6px;
  width: 2px;
  height: 8px;
  margin-left: -1px;
  border-radius: 1px;
  background: var(--timeline-now-color);
}

.thumb {
  position: absolute;
  top: 6px;
  min-width: 24px;
  height: 8px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--ant-color-text) 36%, transparent);
  cursor: grab;
}

.thumb:hover {
  background: color-mix(in srgb, var(--ant-color-text) 48%, transparent);
}

.thumb u {
  position: absolute;
  top: -2px;
  left: -4px;
  width: 12px;
  height: 12px;
  border-radius: 6px;
  background: var(--timeline-bed-bg);
  box-shadow: inset 0 0 0 3px color-mix(in srgb, var(--ant-color-text) 62%, var(--timeline-bed-bg));
  cursor: ew-resize;
}

.thumb u:last-child {
  right: -4px;
  left: auto;
}
</style>
