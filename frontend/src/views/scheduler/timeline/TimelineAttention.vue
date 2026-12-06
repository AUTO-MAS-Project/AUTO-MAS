<template>
  <section class="timeline-panel attention">
    <header class="panel-head">
      <b class="panel-title">{{ t(`${K}attentionTitle`) }}</b>
      <span v-if="items.length" class="attention-count">{{ items.length }}</span>
    </header>
    <ul v-if="items.length" class="attention-list">
      <li
        v-for="item in shown"
        :key="item.key"
        class="attention-item"
        :class="`level-${item.level}`"
      >
        <span class="attention-dot" />
        <div class="attention-text">
          <b>{{ item.title }}</b>
          <span v-if="item.hint">{{ item.hint }}</span>
        </div>
        <a
          v-if="item.block?.run"
          class="panel-link"
          href="javascript:void(0)"
          @click="emit('select', item.block)"
        >
          {{ t(`${K}view`) }}
        </a>
      </li>
    </ul>
    <a
      v-if="items.length > LIMIT"
      class="attention-more"
      href="javascript:void(0)"
      @click="expanded = !expanded"
    >
      {{ expanded ? t(`${K}attCollapse`) : t(`${K}attMore`, { count: items.length - LIMIT }) }}
    </a>
    <p v-if="!items.length" class="panel-empty">{{ t(`${K}attentionNone`) }}</p>
    <p v-if="noEstimates" class="panel-note">{{ t(`${K}recordingNote`) }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { QueueTimelineQueue } from '@/api'
import type { TimelineBlock, TimelineView } from './scheduleTimeline'
import type { TimelineText } from './timelineText'

const props = defineProps<{
  view: TimelineView
  queues: QueueTimelineQueue[]
  text: TimelineText
  resetTime: string
}>()
const emit = defineEmits<{ select: [block: TimelineBlock] }>()

const { t } = useI18n()
const K = 'core.scheduler.timeline.'

interface AttentionItem {
  key: string
  level: 'error' | 'warn' | 'info'
  title: string
  hint?: string
  block?: TimelineBlock
}

const LIMIT = 6
const expanded = ref(false)

const noEstimates = computed(() =>
  props.queues.every(queue => !queue.estimatedSeconds && (queue.timeEnabled || queue.cycleEnabled))
)

const items = computed<AttentionItem[]>(() => {
  const { view, text } = props
  const list: AttentionItem[] = []
  for (const queue of view.timedOff) {
    list.push({
      key: `off-${queue.queueId}`,
      level: 'error',
      title: t(`${K}attTimedOff`, { queue: queue.name, count: queue.timeSetCount }),
      hint: t(`${K}attTimedOffHint`),
    })
  }
  for (const block of view.failedRuns) {
    list.push({
      key: `fail-${block.key}`,
      level: 'error',
      title: t(`${K}attFailed`, { queue: block.queueName, time: text.time(block.startMs) }),
      block,
    })
  }
  // 后端没在线时段里没跑的计划合成一条，其余逐条列出。
  const offline = view.missedPlans.filter(block => block.miss === 'offline')
  for (const block of view.missedPlans) {
    if (block.miss === 'offline') continue
    list.push({
      key: `miss-${block.key}`,
      level: block.miss === 'unknown' ? 'warn' : 'error',
      title: t(`${K}attMissed`, {
        queue: block.queueName,
        time: text.time(block.startMs),
        cause: text.miss(block.miss!),
      }),
      hint: text.missTip(block.miss!),
    })
  }
  if (offline.length) {
    list.push({
      key: 'miss-offline',
      level: 'info',
      title: t(`${K}attOffline`, { count: offline.length }),
      hint: text.missTip('offline'),
    })
  }
  for (const block of view.crossReset) {
    list.push({
      key: `reset-${block.key}`,
      level: 'warn',
      title: t(block.kind === 'run' ? `${K}attCrossResetRun` : `${K}attCrossResetPlan`, {
        queue: block.queueName,
        time: text.time(block.startMs),
        reset: props.resetTime,
      }),
      hint: t(`${K}attCrossResetHint`),
      block,
    })
  }
  for (const conflict of view.conflicts) {
    const queue = props.queues.find(q => q.queueId === conflict.first.queueId)
    list.push({
      key: `conflict-${conflict.first.key}-${conflict.second.key}`,
      level: 'warn',
      title: t(`${K}attConflict`, {
        first: `${text.time(conflict.first.startMs)} ${conflict.first.queueName}`,
        end: text.time(conflict.first.endMs!),
        second: `${text.time(conflict.second.startMs)} ${conflict.second.queueName}`,
        minutes: conflict.overlapMinutes,
      }),
      hint: t(`${K}attConflictHint`, { samples: queue?.estimateSamples ?? 0 }),
    })
  }
  for (const block of view.lateRuns) {
    if (block.status === 'failed') continue
    list.push({
      key: `late-${block.key}`,
      level: 'info',
      title: t(`${K}attLate`, {
        queue: block.queueName,
        time: text.time(block.plannedMs!),
        minutes: block.lateMinutes,
      }),
      block,
    })
  }
  return list
})

const shown = computed(() => (expanded.value ? items.value : items.value.slice(0, LIMIT)))
</script>

<style scoped src="./timelinePanels.css"></style>
