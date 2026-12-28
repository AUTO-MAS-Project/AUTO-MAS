<template>
  <div class="ruler">
    <div class="slide" :style="{ transform: `translateX(${-view.left.value}px)` }">
      <span
        v-for="tick in ticks"
        :key="tick.minute"
        class="tick"
        :style="{ left: `${view.x(tick.minute)}px` }"
      >
        <b v-if="tick.day">{{ tick.day }}</b
        >{{ tick.time }}
      </span>
      <span class="now" :style="{ left: `${view.x(ctx.beat.value)}px` }">{{
        words.time(ctx.beat.value)
      }}</span>
      <span v-if="guide !== null" class="now guide" :style="{ left: `${view.x(guide)}px` }">{{
        words.time(guide)
      }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useTimelineContext } from '../context'
import { DAY, dayOf, minuteOfDay } from '../model/clock'
import type { Minute } from '../model/types'
import { useBoardView } from './useBoardView'
import { useRunText } from './useRunText'

/** guide = 拖着的那块落在几点 */
const props = defineProps<{ guide: Minute | null }>()

const ctx = useTimelineContext()
const view = useBoardView()
const { words, shortDate, weekdayText } = useRunText()

const dateText = (day: number) => `${weekdayText(day)} ${shortDate(day)}`

/** 时刻的字离「现在」「落点」那两个标签多近就不写 */
const CLEAR_PX = 40

const ticks = computed(() => {
  const step = view.gridStep.value
  const out: { minute: Minute; day: string; time: string }[] = []
  const covered = [ctx.beat.value, props.guide].filter(minute => minute !== null).map(view.x)
  const first = Math.max(view.weekStart.value, Math.floor(view.from.value / step) * step)
  const last = Math.min(view.to.value + step, view.weekEnd.value - 1)
  for (let minute = first; minute <= last; minute += step) {
    const isDay = minuteOfDay(minute) === 0
    // 一天才一格，或者日期后面放不下
    const tight = step === DAY || (isDay && step * view.scale.value < 130)
    const hidden = covered.some(x => Math.abs(view.x(minute) + 20 - x) < CLEAR_PX)
    out.push({
      minute,
      day: isDay ? dateText(dayOf(minute)) : '',
      time: tight || hidden ? '' : words.time(minute),
    })
  }
  return out
})
</script>

<style scoped>
.ruler {
  position: relative;
  overflow: hidden;
  background: var(--timeline-bed-bg);
  border-top-left-radius: 10px;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.slide {
  position: absolute;
  inset: 0 auto 0 0;
  will-change: transform;
}

.tick {
  position: absolute;
  top: 6px;
  padding-left: 6px;
  line-height: 16px;
  white-space: nowrap;
}

.tick b {
  margin-right: 7px;
  color: var(--ant-color-text);
}

.now {
  position: absolute;
  top: 4px;
  padding: 0 8px;
  border-radius: 10px;
  background: var(--timeline-now-color);
  color: var(--ant-color-bg-container);
  font-weight: 600;
  line-height: 20px;
  transform: translateX(-50%);
}

.guide {
  z-index: 2;
  background:
    linear-gradient(var(--ant-color-text), var(--ant-color-text)), var(--ant-color-bg-container);
}
</style>
