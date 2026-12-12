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
          :hours="hours"
          :mode="mode"
          :text="text"
          :reset-time="resetTime"
          :now-ms="nowMs"
          :selected-key="selected?.key ?? null"
          :focus-queue-id="focusQueueId"
          @select="selected = $event"
        >
          <template #hours-head>
            <span class="hours-title">
              {{ t(`${K}hoursLabel`) }}
              <b>{{ hourText(hours.from) }}–{{ hourText(hours.to) }}</b>
            </span>
            <span class="hours-actions">
              <a-button type="link" size="small" @click="hours = windowAround(nowMinute, 6)">
                {{ t(`${K}hoursAroundNow`) }}
              </a-button>
              <a-button v-if="!isFullDay(hours)" type="link" size="small" @click="hours = FULL_DAY">
                {{ t(`${K}hoursAll`) }}
              </a-button>
            </span>
          </template>
          <template #hours>
            <a-slider
              v-model:value="hourRange"
              class="hours-slider"
              :range="{ draggableTrack: true }"
              :min="0"
              :max="24"
              :tip-formatter="hourText"
              :aria-label="t(`${K}hoursLabel`)"
            />
          </template>
        </TimelineGrid>

        <div class="timeline-legend">
          <span><i class="legend-box ok" />{{ t(`${K}legendSuccess`) }}</span>
          <span><i class="legend-box fail" />{{ t(`${K}legendFailed`) }}</span>
          <span><i class="legend-box run" />{{ t(`${K}legendRunning`) }}</span>
          <span><i class="legend-box plan" />{{ t(`${K}legendPlan`) }}</span>
          <span><i class="legend-box late" />{{ t(`${K}legendLate`) }}</span>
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
        <div
          v-if="countedCauses.length || referenceCauses.length || view.referencePlans"
          class="timeline-legend legend-causes"
        >
          <template v-if="countedCauses.length">
            <span class="legend-group">{{ t(`${K}legendCounted`) }}</span>
            <span v-for="cause in countedCauses" :key="cause">
              <i class="legend-icon" :class="`icon-${cause}`">{{ MISS_ICONS[cause] }}</i>
              {{ text.miss(cause) }}
            </span>
          </template>
          <template v-if="referenceCauses.length">
            <span class="legend-group">{{ t(`${K}legendReference`) }}</span>
            <span v-for="cause in referenceCauses" :key="cause">
              <i class="legend-box reference" />{{ text.miss(cause) }}
            </span>
          </template>
          <a-checkbox v-if="view.referencePlans" v-model:checked="showReference">
            {{ t(`${K}showReference`, { count: view.referencePlans }) }}
          </a-checkbox>
        </div>

        <TimelineStats v-if="mode !== 'today'" :stats="view.stats" :text="text" />

        <div class="timeline-panels">
          <TimelineRunDetail
            :block="selected"
            :queue="selectedQueue"
            :text="text"
            :offset="hostClock"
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
import { computed, onActivated, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useQuery } from '@tanstack/vue-query'
import { useLocalStorage, useNow } from '@vueuse/core'
import { LeftOutlined, ReloadOutlined, RightOutlined } from '@ant-design/icons-vue'
import { Service } from '@/api'
import { PageSurface, StateView } from '@/components/ui'
import { queryRequest } from '@/utils/queryRequest'
import {
  buildTimeline,
  clampWindow,
  dayWall,
  FULL_DAY,
  hostOffsetOf,
  hostWall,
  isFullDay,
  mmdd,
  hhmm,
  MISS_ICONS,
  offsetLabel,
  queryRange,
  resetMinutesOf,
  splitDuration,
  windowAround,
  type HostOffset,
  type HourWindow,
  type MissCause,
  type TimelineBlock,
  type TimelineMode,
} from './scheduleTimeline'
import { createTimelineText } from './timelineText'
import type { TimelineFocus } from './timelineLinks'
import TimelineGrid from './TimelineGrid.vue'
import TimelineRunDetail from './TimelineRunDetail.vue'
import TimelineAttention from './TimelineAttention.vue'
import TimelineStats from './TimelineStats.vue'

const props = defineProps<{
  /** 从调度队列页跳来时要突出显示的队列；切到今天视图并默认选中它最近的一次运行。 */
  focus?: TimelineFocus | null
}>()

const { t } = useI18n()
const K = 'core.scheduler.timeline.'
// 区间按主机当前偏移拼成；查询前后各放宽两小时，夏令时前后的几天也不会漏掉首尾的块，
// 多出来的部分按日期过滤掉。
const QUERY_PAD_MINUTES = 120
const padIso = (iso: string, minutes: number) =>
  new Date(Date.parse(iso) + minutes * 60_000).toISOString()
const RESET_OPTIONS = ['00:00', '03:00', '04:00', '05:00', '06:00'].map(value => ({
  value,
  label: value,
}))

const mode = ref<TimelineMode>('today')
const shift = ref(0)
const step = computed(() => (mode.value === 'today' ? 1 : 7))
watch(mode, () => (shift.value = 0))
const resetTime = useLocalStorage('scheduler-timeline-reset', '04:00')
// 记录开始前、按现在配置推算的计划只作参考，默认不画。
const showReference = useLocalStorage('scheduler-timeline-show-reference', false)
// 只看一天中的某段时间（三个视图共用）；块太窄看不清时放大用。
const storedHours = useLocalStorage<HourWindow>('scheduler-timeline-hours', FULL_DAY)
const hours = computed<HourWindow>({
  get: () => clampWindow(Number(storedHours.value?.from ?? 0), Number(storedHours.value?.to ?? 24)),
  set: value => (storedHours.value = clampWindow(value.from, value.to)),
})
const hourRange = computed<[number, number]>({
  get: (): [number, number] => [hours.value.from, hours.value.to],
  set: ([from, to]: [number, number]) => (hours.value = { from, to }),
})
const hourText = (hour?: number) => `${String(hour ?? 0).padStart(2, '0')}:00`
const focusQueueId = computed(() => props.focus?.queueId ?? null)
const modeOptions = computed(() => [
  { value: 'today', label: t(`${K}modeToday`) },
  { value: 'next7', label: t(`${K}modeNext7`) },
  { value: 'past7', label: t(`${K}modePast7`) },
])

// 主机偏移以接口返回为准；首次请求先用本机偏移，返回不同时按主机偏移重查。
const hostOffset = ref(-new Date().getTimezoneOffset())
// 区间跟着每分钟走的时钟算：页面开过午夜时「今天」自动换到新的一天。
const clock = useNow({ interval: 60_000 })
const range = computed(() =>
  queryRange(mode.value, shift.value, clock.value.getTime(), hostOffset.value)
)

const query = useQuery({
  queryKey: computed(() => ['queue-timeline', range.value.start, range.value.end]),
  queryFn: async ({ signal }) => {
    const out = await queryRequest(signal, () =>
      Service.getTimelineApiQueueTimelinePost({
        start: padIso(range.value.start, -QUERY_PAD_MINUTES),
        end: padIso(range.value.end, QUERY_PAD_MINUTES),
      })
    )
    if (out.code !== 200) throw new Error(out.message)
    return out
  },
  refetchInterval: 30_000,
  refetchOnWindowFocus: true,
})

const data = computed(() => query.data.value)
// 按接口返回的偏移变化表换算每个时刻；没拿到数据前用主机当前偏移。
const hostClock = computed<HostOffset>(() =>
  data.value ? hostOffsetOf(data.value) : hostOffset.value
)
const text = createTimelineText(t, () => hostClock.value)
watch(data, out => {
  if (out && out.hostUtcOffsetMinutes !== hostOffset.value) {
    hostOffset.value = out.hostUtcOffsetMinutes
  }
})
// 调度中心常驻缓存：从调度队列页改完设置再回来时立即重查，不等下一次轮询。
onActivated(() => {
  if (!query.isFetching.value) void query.refetch()
})
const nowMs = computed(() => (data.value ? Date.parse(data.value.now) : Date.now()))
const nowMinute = computed(() => hostWall(nowMs.value, hostClock.value).minuteOfDay)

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
        resetMinutesOf(resetTime.value),
        showReference.value
      )
    : null
)

// 图例只列当前画出来的没运行缘由：计入的带图标，只作参考的淡显。
const COUNTED_ORDER: MissCause[] = ['late', 'blocked', 'error', 'offline']
const REFERENCE_ORDER: MissCause[] = ['unknown', 'beforeRecording', 'unscheduled']
const drawnCauses = computed(
  () => new Set(view.value?.rows.flatMap(row => row.blocks.map(block => block.miss)) ?? [])
)
const countedCauses = computed(() => COUNTED_ORDER.filter(cause => drawnCauses.value.has(cause)))
const referenceCauses = computed(() =>
  REFERENCE_ORDER.filter(cause => drawnCauses.value.has(cause))
)

// 选中的运行块随刷新换成新对象；按 key 找回，找不到时默认最近一次结束的运行。
const selectedKey = ref<string | null>(null)
const selected = computed<TimelineBlock | null>({
  get() {
    const blocks = view.value?.rows.flatMap(row => row.blocks) ?? []
    const runs = blocks.filter(block => block.run)
    const latest = (list: TimelineBlock[]) => [...list].sort((a, b) => b.startMs - a.startMs)[0]
    return (
      runs.find(block => block.key === selectedKey.value) ??
      (focusQueueId.value
        ? latest(runs.filter(block => block.queueId === focusQueueId.value))
        : undefined) ??
      latest(runs) ??
      null
    )
  },
  set(block) {
    selectedKey.value = block?.key ?? null
  },
})
// 从调度队列页跳来：回到今天，选中跟着焦点队列走。
watch(
  () => props.focus,
  focus => {
    if (!focus) return
    mode.value = 'today'
    shift.value = 0
    selectedKey.value = null
  },
  { immediate: true }
)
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
  const wall = hostWall(since, hostClock.value)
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
