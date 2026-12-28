<template>
  <div ref="bar" class="toolbar">
    <button type="button" class="clock" :title="t('core.timeline.bar.goNow')" @click="view.goNow()">
      <NowClock />
    </button>

    <div class="days">
      <a-button
        type="text"
        size="small"
        :title="t('core.timeline.bar.prevWeek')"
        :aria-label="t('core.timeline.bar.prevWeek')"
        :disabled="view.weekOffset.value <= -WEEK_LIMIT"
        @click="view.shiftWeek(-1)"
      >
        <template #icon><LeftOutlined /></template>
      </a-button>
      <button
        v-for="day in days"
        :key="day.minute"
        type="button"
        class="day"
        :class="{ today: day.today, current: day.current }"
        :title="day.failedAt === null ? undefined : t('core.timeline.bar.dayFailed')"
        @click="view.goDay(day.minute, day.failedAt, day.current)"
      >
        <span>{{ day.weekday }}</span
        ><b>{{ day.date }}</b>
        <i v-if="day.failedAt !== null"></i>
      </button>
      <a-button
        type="text"
        size="small"
        :title="t('core.timeline.bar.nextWeek')"
        :aria-label="t('core.timeline.bar.nextWeek')"
        :disabled="view.weekOffset.value >= WEEK_LIMIT"
        @click="view.shiftWeek(1)"
      >
        <template #icon><RightOutlined /></template>
      </a-button>
    </div>

    <div class="tools">
      <a-button
        v-for="tool in tools"
        :key="tool.label"
        type="text"
        size="small"
        :class="{ on: tool.on, spare: tool.spare }"
        :title="tool.key ? `${tool.label} ${tool.key}` : tool.label"
        :aria-label="tool.label"
        :aria-pressed="tool.on"
        :disabled="tool.disabled"
        @click="tool.act()"
      >
        <template #icon><component :is="tool.icon" /></template>
      </a-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import {
  DownOutlined,
  LeftOutlined,
  RedoOutlined,
  RightOutlined,
  UndoOutlined,
  ZoomInOutlined,
  ZoomOutOutlined,
} from '@ant-design/icons-vue'
import { useTimelineContext } from '../context'
import { DAY, dayOf } from '../model/clock'
import type { Minute } from '../model/types'
import { MagnetIcon } from './boardIcons'
import NowClock from './NowClock.vue'
import { useBoardView, WEEK_LIMIT } from './useBoardView'
import { useRunText } from './useRunText'

/** failures = 哪天出过错，和那天第一次出错是几点 */
const props = defineProps<{ failures: Map<number, Minute> }>()

const ZOOM = 1.5

const ctx = useTimelineContext()
const view = useBoardView()
const { t, shortDate, weekdayText } = useRunText()

const days = computed(() => {
  const middle = dayOf((view.from.value + view.to.value) / 2)
  return Array.from({ length: 7 }, (_, i) => {
    const minute = view.weekStart.value + i * DAY
    const day = dayOf(minute)
    return {
      minute,
      weekday: weekdayText(day),
      date: shortDate(day),
      today: day === dayOf(ctx.beat.value),
      current: day === middle,
      failedAt: props.failures.get(day) ?? null,
    }
  })
})

const tools = computed(() => [
  {
    label: t('core.timeline.bar.undo'),
    key: 'Ctrl+Z',
    icon: UndoOutlined,
    disabled: !ctx.canUndo.value,
    act: ctx.undo,
  },
  {
    label: t('core.timeline.bar.redo'),
    key: 'Ctrl+Y',
    icon: RedoOutlined,
    disabled: !ctx.canRedo.value,
    act: ctx.redo,
  },
  {
    label: t('core.timeline.bar.snap'),
    key: 'S',
    icon: MagnetIcon,
    on: view.snap.value,
    // 放不下时会收掉的
    spare: true,
    act: () => (view.snap.value = !view.snap.value),
  },
  {
    label: t('core.timeline.bar.zoomOut'),
    icon: ZoomOutOutlined,
    spare: true,
    act: () => view.zoomBy(1 / ZOOM),
  },
  {
    label: t('core.timeline.bar.zoomIn'),
    icon: ZoomInOutlined,
    spare: true,
    act: () => view.zoomBy(ZOOM),
  },
  {
    label: t('core.timeline.bar.fold'),
    icon: DownOutlined,
    act: () => (ctx.collapsed.value = true),
  },
])

/** 放不下就一档档收：先去掉星期，再挤一挤，再收掉吸附和缩放，最后只留看着的那天 */
const SQUEEZE = ['no-weekday', 'narrow', 'no-spare', 'one-day']
const bar = ref<HTMLElement | null>(null)

/** 各种语言的字宽不一样，量真实的宽度，不按窗口多宽猜。 */
function fit() {
  const el = bar.value
  if (!el?.clientWidth) return
  el.classList.remove(...SQUEEZE)
  for (const step of SQUEEZE) {
    if (el.scrollWidth <= el.clientWidth) return
    el.classList.add(step)
  }
}
useResizeObserver(bar, fit)
const words = computed(() => days.value.map(({ weekday, date, today }) => weekday + date + today))
watch(() => words.value.join(), fit, { flush: 'post' })
</script>

<style scoped>
.toolbar {
  display: flex;
  flex: none;
  align-items: center;
  height: 52px;
  padding-right: 12px;
  overflow: hidden;
}

.clock {
  flex: none;
  width: var(--timeline-head-width);
  padding: 0 0 0 18px;
  border: 0;
  background: none;
  color: var(--app-theme-secondary-color);
  font-size: 22px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  text-align: left;
  cursor: pointer;
}

.days {
  display: flex;
  flex: none;
  align-items: center;
  gap: 2px;
}

.days > :deep(.ant-btn) {
  flex: none;
  color: var(--ant-color-text-secondary);
}

.days :deep(.ant-btn .anticon) {
  font-size: 12px;
}

.day {
  position: relative;
  display: flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 11px;
  border: 0;
  border-radius: 9px;
  background: none;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
}

.day b {
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}

.day:hover {
  color: var(--ant-color-text);
}

.day.current {
  background: var(--ant-color-fill-tertiary);
  color: var(--ant-color-text);
}

.day.today {
  color: var(--app-theme-secondary-color);
}

.day.today,
.day.today b {
  font-weight: 700;
}

.day i {
  position: absolute;
  top: 5px;
  right: 4px;
  width: 5px;
  height: 5px;
  border-radius: 3px;
  background: var(--ant-color-error);
}

.tools {
  display: flex;
  flex: none;
  gap: 2px;
  margin-left: auto;
  padding-left: 8px;
}

.tools :deep(.ant-btn) {
  width: 28px;
  height: 28px;
}

.tools .on {
  background: var(--ant-color-primary-bg);
  color: var(--app-theme-secondary-color);
}

.no-weekday .day span,
.no-spare .spare,
.one-day .day:not(.current) {
  display: none;
}

.narrow .day {
  padding: 0 7px;
}

.narrow .clock {
  width: auto;
  padding-right: 14px;
}
</style>
