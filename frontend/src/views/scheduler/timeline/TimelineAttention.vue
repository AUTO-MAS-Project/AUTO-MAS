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
        <a v-if="item.href" class="panel-link" :href="item.href">{{ item.action }}</a>
        <button
          v-else-if="item.block?.run"
          type="button"
          class="panel-link link-button"
          @click="emit('select', item.block)"
        >
          {{ t(`${K}view`) }}
        </button>
      </li>
    </ul>
    <button
      v-if="items.length > LIMIT"
      type="button"
      class="attention-more link-button"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{ expanded ? t(`${K}attCollapse`) : t(`${K}attMore`, { count: items.length - LIMIT }) }}
    </button>
    <p v-if="!items.length" class="panel-empty">{{ t(`${K}attentionNone`) }}</p>
    <p v-if="noEstimates" class="panel-note">{{ t(`${K}recordingNote`) }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { QueueTimelineQueue } from '@/api'
import type { TimelineBlock, TimelineView } from './scheduleTimeline'
import { planFocus, queueLink } from './timelineLinks'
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
  /** 不是选中运行、而是跳到别的页面处理时的地址和文字。 */
  href?: string
  action?: string
}

const LIMIT = 6
/** 合并的没运行提醒里最多列出几个时刻。 */
const MISSED_TIMES = 3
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
      href: queueLink(queue.queueId, 'trigger'),
      action: t(`${K}attTimedOffAction`),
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
  // 后端没在线时段里没跑的计划合成一条；其余按队列和缘由合并，同一原因天天漏跑时不刷屏。
  const offline = view.missedPlans.filter(block => block.miss === 'offline')
  const groups = new Map<string, TimelineBlock[]>()
  for (const block of view.missedPlans) {
    if (block.miss === 'offline') continue
    const key = `${block.queueId}|${block.miss}`
    groups.set(key, [...(groups.get(key) ?? []), block])
  }
  for (const [key, blocks] of groups) {
    const [first] = blocks
    const cause = text.miss(first.miss!)
    // 跨了几天就带上日期，只有一天时写时刻即可。
    const manyDays = new Set(blocks.map(block => block.dayIndex)).size > 1
    const when = (block: TimelineBlock) =>
      manyDays
        ? text.plannedDateTime(block.startMs, block.plannedWall)
        : text.planned(block.startMs, block.plannedWall)
    list.push({
      key: `miss-${key}`,
      level: 'error',
      title:
        blocks.length === 1
          ? t(`${K}attMissed`, { queue: first.queueName, time: when(first), cause })
          : t(`${K}attMissedGroup`, {
              queue: first.queueName,
              count: blocks.length,
              cause,
              times:
                blocks.slice(0, MISSED_TIMES).map(when).join('、') +
                (blocks.length > MISSED_TIMES ? '…' : ''),
            }),
      hint: text.missTip(first.miss!),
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
      // 冲突要错开时间：直接去调整后开始的那个队列
      href: conflict.second.queueId
        ? queueLink(conflict.second.queueId, planFocus(conflict.second.reason))
        : undefined,
      action: t(`${K}attConflictAction`),
    })
  }
  for (const block of view.lateRuns) {
    if (block.status === 'failed') continue
    list.push({
      key: `late-${block.key}`,
      level: 'info',
      title: t(`${K}attLate`, {
        queue: block.queueName,
        time: text.planned(block.plannedMs!, block.plannedWall),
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
