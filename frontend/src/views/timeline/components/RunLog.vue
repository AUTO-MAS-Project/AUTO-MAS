<template>
  <SchedulerLogPanel
    :title="title"
    :log-content="log"
    :prefetch="live?.prefetch"
    :first-line="live?.logFirstLine ?? 1"
    :active="active"
    :run-id="recordId ?? shown?.taskId ?? null"
    :external-log-mode="recordId ? 'browse' : 'follow'"
    :jump-to="jumpTo"
    :empty-text="emptyText"
  />
</template>

<script setup lang="ts">
import { computed, onActivated, onDeactivated, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import SchedulerLogPanel from '@/views/scheduler/SchedulerLogPanel.vue'
import { useTimelineContext } from '../context'
import { dayOf } from '../model/clock'
import { isOver } from '../model/runRules'
import { lineAt, logRun } from './runPanelModel'
import type { RunPanelState } from './useRunPanel'
import { useTimelineWords } from './useTimelineWords'

/** 选中这一次的日志；还没跑的放它上次跑的。 */
const props = defineProps<{ panel: RunPanelState }>()

const ctx = useTimelineContext()
const { t, dayText, words } = useTimelineWords()

const active = ref(true)
onActivated(() => (active.value = true))
onDeactivated(() => (active.value = false))

const shown = computed(() =>
  logRun(
    props.panel.run,
    { itemId: props.panel.item?.id ?? null, scriptId: props.panel.script?.id ?? null },
    ctx.runs.value
  )
)
const runtime = computed(() => ctx.runtimeOf(shown.value?.taskId ?? null))

const recordId = computed(() => (shown.value && isOver(shown.value) ? shown.value.recordId : null))
const recorded = computed(() => !!shown.value?.recorded)
const past = useQuery({
  queryKey: ['timeline-log', recordId, recorded],
  queryFn: () => ctx.logOf(recordId.value!),
  enabled: () => recordId.value !== null,
  // 整个任务跑完才写记录，前几项先跑完的要等
  refetchInterval: query => (query.state.data || recorded.value ? false : 2000),
  placeholderData: (data, query) => (query?.queryKey[1] === recordId.value ? data : undefined),
})

/** 整个任务正推着的日志：在跑的看它；只有一项的刚跑完，记录还没到时也先看它。 */
const live = computed(() =>
  shown.value && (!recordId.value || (!past.data.value && shown.value.count === 1))
    ? runtime.value
    : undefined
)
const log = computed(() => past.data.value || live.value?.log || live.value?.result || '')

const start = computed(() => shown.value?.start ?? null)
const at = computed(() => (shown.value === props.panel.run ? ctx.logAt.value : null))
// 只跟着这几样变：时间轴每隔几秒重算一遍，不能把翻到别处的日志拽回来
const jumpTo = computed(() => {
  if (!recordId.value) return undefined
  if (start.value === null || at.value === null) return { line: 1 }
  return { line: lineAt(log.value, start.value, at.value) }
})

const emptyText = computed(() => {
  if (!shown.value) return t('core.timeline.panel.neverRan')
  if (past.error.value) return past.error.value.message
  return recorded.value && past.isSuccess.value ? t('core.timeline.panel.noLog') : ''
})

const title = computed(() => {
  const run = shown.value
  if (!run || run.start === null || run === props.panel.run) return t('core.scheduler.log.title')
  const day = dayText(dayOf(run.start))
  return t('core.timeline.panel.lastRun', { time: `${day} ${words.time(run.start)}` })
})
</script>
