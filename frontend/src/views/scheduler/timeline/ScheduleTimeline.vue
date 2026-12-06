<template>
  <PageSurface class="schedule-timeline" :scrollable="true">
    <div class="timeline-toolbar">
      <span class="timeline-range">{{ rangeTitle }}</span>
      <a-segmented v-model:value="mode" :options="modeOptions" />
      <a-button-group>
        <a-button :aria-label="t(`${K}previous`)" @click="shift -= step">
          <template #icon><LeftOutlined /></template>
        </a-button>
        <a-button :aria-label="t(`${K}next`)" @click="shift += step">
          <template #icon><RightOutlined /></template>
        </a-button>
      </a-button-group>
      <a-button v-if="shift !== 0" type="link" @click="shift = 0">{{
        t(`${K}backToNow`)
      }}</a-button>
      <span class="toolbar-spacer" />
      <a-tag color="blue" class="timeline-zone">
        {{ t(`${K}hostTime`, { zone: offsetLabel(hostOffset) }) }}
      </a-tag>
      <a-select
        v-model:value="resetTime"
        class="timeline-reset"
        :options="RESET_OPTIONS"
        :aria-label="t(`${K}resetLabel`)"
      >
        <template #suffixIcon>{{ t(`${K}resetLabel`) }}</template>
      </a-select>
      <a-button
        :loading="query.isFetching.value"
        :aria-label="t(`${K}refresh`)"
        @click="query.refetch()"
      >
        <template #icon><ReloadOutlined /></template>
      </a-button>
    </div>

    <a-alert
      v-if="data?.automationPaused"
      type="warning"
      show-icon
      :message="t(`${K}automationPaused`)"
    />
    <a-alert v-if="data?.truncated" type="info" show-icon :message="t(`${K}truncated`)" />

    <StateView
      :loading="query.isLoading.value"
      :error="errorText"
      :empty="!view || view.rows.length === 0"
      :empty-description="t(`${K}empty`)"
      @retry="query.refetch()"
    >
      <template v-if="view">
        <div class="timeline-stats">
          <div class="timeline-stat">
            <span class="stat-label">{{ t(`${K}kpiPlanned`) }}</span>
            <span class="stat-value">
              {{ view.plannedCount }}
              <small>{{ t(`${K}kpiPlannedDetail`, { queues: view.plannedQueues }) }}</small>
            </span>
          </div>
          <div class="timeline-stat">
            <span class="stat-label">{{ t(`${K}kpiDone`) }}</span>
            <span class="stat-value">
              {{ view.done.success + view.done.failed }}
              <small>
                {{ t(`${K}kpiDoneDetail`, view.done) }}
              </small>
            </span>
          </div>
          <div v-if="view.missedPlans.length" class="timeline-stat stat-warn">
            <span class="stat-label">{{ t(`${K}legendMissed`) }}</span>
            <span class="stat-value">
              {{ view.missedPlans.length }}
              <small>{{ t(`${K}kpiMissedDetail`) }}</small>
            </span>
          </div>
          <div class="timeline-stat stat-next">
            <span class="stat-label">{{ t(`${K}nextRun`) }}</span>
            <span v-if="view.upcoming" class="stat-value">
              {{ text.time(view.upcoming.startMs) }}
              <small>{{ view.upcoming.queueName }} · {{ countdownText }}</small>
            </span>
            <span v-else class="stat-value muted">{{ t(`${K}noNext`) }}</span>
          </div>
          <div class="timeline-stat" :class="{ 'stat-warn': view.conflicts.length }">
            <span class="stat-label">{{ t(`${K}kpiConflicts`) }}</span>
            <span class="stat-value">
              {{ view.conflicts.length }}
              <small v-if="view.conflicts[0]">
                {{ text.time(view.conflicts[0].first.startMs) }}
                {{ view.conflicts[0].first.queueName }} ↔
                {{ text.time(view.conflicts[0].second.startMs) }}
                {{ view.conflicts[0].second.queueName }}
              </small>
            </span>
          </div>
          <div v-if="view.timedOff.length" class="timeline-stat stat-error">
            <span class="stat-label">{{ t(`${K}kpiTimedOff`) }}</span>
            <span class="stat-value">
              {{ view.timedOff.length }}
              <small>{{ view.timedOff.map(queue => queue.name).join('、') }}</small>
            </span>
          </div>
        </div>

        <TimelineGrid
          :view="view"
          :mode="mode"
          :text="text"
          :reset-time="resetTime"
          :now-ms="nowMs"
          :selected-key="selected?.key ?? null"
          @select="selected = $event"
        />

        <div class="timeline-legend">
          <span><i class="legend-box ok" />{{ t(`${K}legendSuccess`) }}</span>
          <span><i class="legend-box fail" />{{ t(`${K}legendFailed`) }}</span>
          <span><i class="legend-box run" />{{ t(`${K}legendRunning`) }}</span>
          <span><i class="legend-box plan" />{{ t(`${K}legendPlan`) }}</span>
          <span><i class="legend-box late" />{{ t(`${K}legendLate`) }}</span>
          <span><i class="legend-box miss" />{{ t(`${K}legendMissed`) }}</span>
          <span><i class="legend-box offline" />{{ t(`${K}legendOffline`) }}</span>
          <span><i class="legend-box conflict" />{{ t(`${K}legendConflict`) }}</span>
          <span><i class="legend-reset" />{{ t(`${K}legendCrossReset`) }}</span>
          <span><i class="legend-now" />{{ t(`${K}legendNow`) }}</span>
          <span v-if="recordingNote || view.hiddenQueues" class="legend-note">
            {{ recordingNote }}
            <template v-if="recordingNote && view.hiddenQueues"> · </template>
            <template v-if="view.hiddenQueues">
              {{ t(`${K}hiddenQueues`, { count: view.hiddenQueues }) }}
            </template>
          </span>
        </div>

        <TimelineStats v-if="mode !== 'today'" :stats="view.stats" :text="text" />

        <div class="timeline-panels">
          <TimelineRunDetail
            :block="selected"
            :queue="selectedQueue"
            :text="text"
            :offset="hostOffset"
            :now-ms="nowMs"
          />
          <TimelineAttention
            :view="view"
            :queues="data?.queues ?? []"
            :text="text"
            :reset-time="resetTime"
            @select="selected = $event"
          />
        </div>
      </template>
    </StateView>
  </PageSurface>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useQuery } from '@tanstack/vue-query'
import { useLocalStorage } from '@vueuse/core'
import { LeftOutlined, ReloadOutlined, RightOutlined } from '@ant-design/icons-vue'
import { Service } from '@/api'
import { PageSurface, StateView } from '@/components/ui'
import { queryRequest } from '@/utils/queryRequest'
import {
  buildTimeline,
  dayWall,
  hostWall,
  mmdd,
  hhmm,
  offsetLabel,
  queryRange,
  resetMinutesOf,
  splitDuration,
  type TimelineBlock,
  type TimelineMode,
} from './scheduleTimeline'
import { createTimelineText } from './timelineText'
import TimelineGrid from './TimelineGrid.vue'
import TimelineRunDetail from './TimelineRunDetail.vue'
import TimelineAttention from './TimelineAttention.vue'
import TimelineStats from './TimelineStats.vue'

const { t } = useI18n()
const K = 'core.scheduler.timeline.'
const RESET_OPTIONS = ['00:00', '03:00', '04:00', '05:00', '06:00'].map(value => ({
  value,
  label: value,
}))

const mode = ref<TimelineMode>('today')
const shift = ref(0)
const step = computed(() => (mode.value === 'today' ? 1 : 7))
watch(mode, () => (shift.value = 0))
const resetTime = useLocalStorage('scheduler-timeline-reset', '04:00')
const modeOptions = computed(() => [
  { value: 'today', label: t(`${K}modeToday`) },
  { value: 'next7', label: t(`${K}modeNext7`) },
  { value: 'past7', label: t(`${K}modePast7`) },
])

// 主机偏移以接口返回为准；首次请求先用本机偏移，返回不同时按主机偏移重查。
const hostOffset = ref(-new Date().getTimezoneOffset())
const range = computed(() => queryRange(mode.value, shift.value, Date.now(), hostOffset.value))
const text = createTimelineText(t, () => hostOffset.value)

const query = useQuery({
  queryKey: computed(() => ['queue-timeline', range.value.start, range.value.end]),
  queryFn: async ({ signal }) => {
    const out = await queryRequest(signal, () =>
      Service.getTimelineApiQueueTimelinePost({ start: range.value.start, end: range.value.end })
    )
    if (out.code !== 200) throw new Error(out.message)
    return out
  },
  refetchInterval: 30_000,
  refetchOnWindowFocus: true,
})

const data = computed(() => query.data.value)
watch(data, out => {
  if (out && out.hostUtcOffsetMinutes !== hostOffset.value) {
    hostOffset.value = out.hostUtcOffsetMinutes
  }
})
const nowMs = computed(() => (data.value ? Date.parse(data.value.now) : Date.now()))

const errorText = computed(() => {
  const error = query.error.value
  return error ? error.message || t(`${K}loadFailed`) : null
})

const view = computed(() =>
  data.value
    ? buildTimeline(
        data.value,
        mode.value,
        range.value.firstDayIndex,
        range.value.days,
        day => t(`core.queue.time.${day}`),
        resetMinutesOf(resetTime.value)
      )
    : null
)

// 选中的运行块随刷新换成新对象；按 key 找回，找不到时默认最近一次结束的运行。
const selectedKey = ref<string | null>(null)
const selected = computed<TimelineBlock | null>({
  get() {
    const blocks = view.value?.rows.flatMap(row => row.blocks) ?? []
    const runs = blocks.filter(block => block.run)
    return (
      runs.find(block => block.key === selectedKey.value) ??
      [...runs].sort((a, b) => b.startMs - a.startMs)[0] ??
      null
    )
  },
  set(block) {
    selectedKey.value = block?.key ?? null
  },
})
const selectedQueue = computed(
  () => data.value?.queues.find(queue => queue.queueId === selected.value?.queueId) ?? null
)

const rangeTitle = computed(() => {
  const start = dayWall(range.value.firstDayIndex)
  if (mode.value === 'today') return `${mmdd(start)} ${t(`core.queue.time.${start.weekday}`)}`
  const last = dayWall(range.value.firstDayIndex + range.value.days - 1)
  return `${mmdd(start)} – ${mmdd(last)}`
})

// 记录开始时刻落在当前区间里时，说明之前的计划没有实际数据。
const recordingNote = computed(() => {
  const since = view.value?.recordingSince
  if (since == null || since < Date.parse(range.value.start)) return ''
  const wall = hostWall(since, hostOffset.value)
  return t(`${K}recordingSince`, { time: `${mmdd(wall)} ${hhmm(wall)}` })
})

const countdownText = computed(() => {
  const ms = view.value?.upcomingMs
  if (ms == null) return ''
  const { hours, minutes } = splitDuration(ms)
  return hours ? t(`${K}inHours`, { hours, minutes }) : t(`${K}inMinutes`, { minutes })
})
</script>

<style scoped src="./scheduleTimeline.css"></style>
