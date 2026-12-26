<script setup lang="ts">
import { computed } from 'vue'
import { UpOutlined } from '@ant-design/icons-vue'
import { PageSurface } from '@/components/ui'
import { useTimelineContext } from '../context'
import { minuteOfDay } from '../model/clock'
import { miniBlocks, nextRun } from './foldBarModel'
import NowClock from './NowClock.vue'
import { useTimelineWords } from './useTimelineWords'

const { t, words, targetName } = useTimelineWords()
const { beat, lanes, runs, collapsed } = useTimelineContext()

const blocks = computed(() => miniBlocks(lanes.value, beat.value))
const nowLeft = computed(() => `${(minuteOfDay(beat.value) / 1440) * 100}%`)

const next = computed(() => {
  const run = nextRun(runs.value, beat.value)
  if (!run) return null
  return {
    time: t('core.timeline.bar.next', { time: words.when(run.start!) }),
    name: targetName(run),
  }
})

const expand = () => {
  collapsed.value = false
}
</script>

<template>
  <PageSurface padding="none" :scrollable="false" class="fold-bar" @click="expand">
    <NowClock class="fold-time" />
    <div class="fold-day">
      <i class="fold-past" :style="{ width: nowLeft }" />
      <i
        v-for="block in blocks"
        :key="block.key"
        class="fold-run"
        :class="[block.state, { power: block.power }]"
        :style="{
          '--lane-color': block.color,
          left: `${block.left}%`,
          width: `${block.width}%`,
          top: `${block.top}px`,
          height: `${block.height}px`,
        }"
      />
      <i class="fold-now" :style="{ left: nowLeft }" />
      <em v-for="hour in [6, 12, 18]" :key="hour" :style="{ left: `${hour / 0.24}%` }">
        {{ hour }}
      </em>
    </div>
    <span class="fold-next">
      <template v-if="next">
        {{ next.time }} <b>{{ next.name }}</b>
      </template>
      <template v-else>{{ t('core.timeline.panel.idle.none') }}</template>
    </span>
    <a-button
      type="text"
      size="small"
      aria-expanded="false"
      :title="t('core.timeline.bar.expand')"
      :aria-label="t('core.timeline.bar.expand')"
      @click.stop="expand"
    >
      <template #icon><UpOutlined /></template>
    </a-button>
  </PageSurface>
</template>

<style scoped>
.fold-bar {
  position: absolute;
  inset: 0 0 auto;
  z-index: 1;
  display: flex;
  align-items: center;
  height: 54px;
  padding-right: 12px;
  cursor: pointer;
}

.fold-time {
  flex: none;
  width: var(--timeline-head-width);
  padding-left: 18px;
  font-size: 22px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--app-theme-secondary-color);
}

.fold-day {
  position: relative;
  flex: 1;
  min-width: 0;
  height: 36px;
  overflow: hidden;
  background:
    linear-gradient(90deg, transparent calc(100% - 1px), var(--timeline-grid-color) 0) 0 0 / 12.5%
      100%,
    var(--timeline-lane-bg);
  border-radius: 8px;
}

.fold-past,
.fold-run,
.fold-now {
  position: absolute;
}

.fold-past {
  inset: 0 auto 0 0;
  background: var(--timeline-past-bg);
}

.fold-run {
  min-width: 2px;
  background: var(--lane-color);
  border-radius: 2px;
}

.fold-run.done,
.fold-run.stopped {
  background: color-mix(in srgb, var(--lane-color) 50%, var(--timeline-lane-bg));
}

.fold-run.failed {
  background: var(--ant-color-error);
}

.fold-run.power {
  background: var(--ant-color-text-secondary);
}

.fold-now {
  top: 0;
  bottom: 0;
  width: 2px;
  margin-left: -1px;
  background: var(--timeline-now-color);
}

.fold-day em {
  position: absolute;
  bottom: 0;
  margin-left: 3px;
  font-size: 9px;
  font-style: normal;
  line-height: 11px;
  color: var(--ant-color-text-secondary);
}

.fold-next {
  flex: none;
  max-width: 34%;
  margin: 0 8px 0 16px;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--ant-color-text-secondary);
  white-space: nowrap;
}

.fold-bar:hover .fold-next {
  color: var(--ant-color-text);
}

.fold-next b {
  font-weight: 400;
}

@media (max-width: 1000px) {
  .fold-time {
    width: auto;
    padding-right: 14px;
  }

  .fold-next b {
    display: none;
  }
}
</style>
