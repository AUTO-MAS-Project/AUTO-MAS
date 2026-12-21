<template>
  <section class="timeline-panel run-detail">
    <template v-if="block && run">
      <header class="panel-head">
        <a
          v-if="block.queueId"
          class="panel-title queue-link"
          :href="queueLink(block.queueId)"
          :title="t(`${K}openQueue`)"
          >{{ block.queueName }}</a
        >
        <b v-else class="panel-title">{{ block.queueName }}</b>
        <a-tag
          >{{ text.reason(block)
          }}{{
            block.plannedMs ? ` ${text.planned(block.plannedMs, block.plannedWall)}` : ''
          }}</a-tag
        >
        <a-tag :color="STATUS_TAG[block.status ?? 'other']">{{ text.status(block.status) }}</a-tag>
        <a class="panel-link" :href="historyLink(block.startMs)">{{ t(`${K}viewHistory`) }} →</a>
      </header>
      <div class="detail-facts">
        <div class="fact">
          <span>{{ t(`${K}detailPlanned`) }}</span>
          <b>{{ block.plannedMs ? text.planned(block.plannedMs, block.plannedWall) : '—' }}</b>
        </div>
        <div class="fact">
          <span>{{ t(`${K}detailStarted`) }}</span>
          <b>
            {{ hhmmss(block.startMs, offset) }}
            <small v-if="block.plannedMs" :class="{ late: block.lateMinutes }">
              {{
                block.lateMinutes
                  ? t(`${K}captionLate`, { minutes: block.lateMinutes })
                  : t(`${K}onTime`)
              }}
            </small>
          </b>
        </div>
        <div class="fact">
          <span>{{ t(`${K}detailEnded`) }}</span>
          <b>{{
            block.endMs && run.endedAt ? hhmmss(block.endMs, offset) : text.status('running')
          }}</b>
        </div>
        <div class="fact">
          <span>{{ t(`${K}detailDuration`) }}</span>
          <b>
            {{ block.endMs ? text.duration(block.endMs - block.startMs) : '—' }}
            <small v-if="medianDiff !== null" :class="{ late: medianDiff > 0 }">
              {{ t(`${K}vsMedian`, { diff: (medianDiff > 0 ? '+' : '') + medianDiff }) }}
            </small>
          </b>
        </div>
      </div>
      <div v-if="users.length" class="user-bars">
        <div v-for="user in users" :key="user.spanId" class="user-bar">
          <a
            class="user-name"
            :href="historyLink(user.fromMs, user.name)"
            :title="t(`${K}viewUserHistory`)"
            >{{ user.label }}</a
          >
          <span class="user-track">
            <span
              class="user-fill"
              :class="`status-${user.status}`"
              :style="{ left: `${user.left}%`, width: `${user.width}%` }"
            />
          </span>
          <span class="user-time">{{ user.range }}</span>
        </div>
      </div>
      <p v-else class="panel-note">{{ t(`${K}noUsers`) }}</p>
      <p v-if="queue?.estimatedSeconds" class="panel-note">
        {{
          t(`${K}detailEstimateNote`, {
            samples: queue.estimateSamples,
            duration: text.duration(queue.estimatedSeconds * 1000),
          })
        }}
      </p>
    </template>
    <p v-else class="panel-empty">{{ t(`${K}detailEmpty`) }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { QueueTimelineQueue } from '@/api'
import { hhmmss, type HostOffset, type TimelineBlock } from './scheduleTimeline'
import { historyLink, queueLink } from './timelineLinks'
import type { TimelineText } from './timelineText'

const props = defineProps<{
  block: TimelineBlock | null
  queue: QueueTimelineQueue | null
  text: TimelineText
  offset: HostOffset
  nowMs: number
}>()

const { t } = useI18n()
const K = 'core.scheduler.timeline.'
const STATUS_TAG: Record<string, string> = {
  success: 'success',
  partial: 'warning',
  failed: 'error',
  running: 'processing',
  cancelled: 'default',
  interrupted: 'default',
  other: 'default',
}

const run = computed(() => props.block?.run ?? null)

const medianDiff = computed(() => {
  const block = props.block
  const estimate = props.queue?.estimatedSeconds
  if (!block?.endMs || !run.value?.endedAt || !estimate) return null
  return Math.round((block.endMs - block.startMs) / 60_000 - estimate / 60)
})

const users = computed(() => {
  const block = props.block
  if (!block || !run.value) return []
  const start = block.startMs
  const total = Math.max((block.endMs ?? props.nowMs) - start, 1)
  const multi = run.value.scripts.length > 1
  return run.value.scripts.flatMap(script =>
    script.users.map(user => {
      const from = Date.parse(user.startedAt)
      const to = user.endedAt ? Date.parse(user.endedAt) : props.nowMs
      return {
        spanId: user.spanId,
        name: user.name,
        fromMs: from,
        label: multi ? `${script.name} · ${user.name}` : user.name,
        status: user.status,
        left: ((from - start) / total) * 100,
        width: Math.max(((to - from) / total) * 100, 0.8),
        range: `${props.text.time(from)}–${user.endedAt ? props.text.time(to) : '…'} · ${props.text.duration(to - from)}`,
      }
    })
  )
})
</script>

<style scoped src="./timelinePanels.css"></style>
