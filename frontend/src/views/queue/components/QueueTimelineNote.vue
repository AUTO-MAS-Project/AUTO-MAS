<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { QueueConfig } from '@/api'
import { parseConfigTime } from '@/utils/configDateTime'
import { readTriggers } from '@/views/timeline/model/queueCodec'
import { onPhone } from '../onPhone'
import type { QueueTimeSet } from '../useQueueTimeSets'

/** 时间轴上才有的几种排法，这一页的开关里看不出来，各写一句。 */
const props = defineProps<{
  queue?: QueueConfig
  queues: Record<string, QueueConfig> | null
  timeSets: QueueTimeSet[]
}>()
const { t } = useI18n()

const notes = computed<string[]>(() => {
  const info = props.queue?.Info ?? {}
  const front = props.queues?.[info.FollowQueueId ?? '']?.Info
  const lines: string[] = []
  if (readTriggers(info).paused) {
    lines.push(t(onPhone() ? 'core.queue.timeline.pausedPhone' : 'core.queue.timeline.paused'))
  }
  if (front) {
    const named = { name: front.Name ?? '', minutes: info.FollowMinutes ?? 0 }
    lines.push(t(`core.queue.timeline.${named.minutes ? 'follow' : 'followNow'}`, named))
  }
  const others = Object.entries(props.queues ?? {})
  const own = others.find(([, one]) => one === props.queue)?.[0]
  for (const [, one] of others) {
    if (!own || one.Info?.FollowQueueId !== own) continue
    lines.push(t('core.queue.timeline.followed', { name: one.Info.Name ?? '' }))
  }
  for (const { time, once } of props.timeSets) {
    if (!once) continue
    const at = parseConfigTime(time)?.format('HH:mm') ?? ''
    lines.push(t('core.queue.timeline.once', { time: at, date: once }))
  }
  return lines
})
</script>

<template>
  <small v-for="note in notes" :key="note" class="queue-timeline-note">{{ note }}</small>
</template>

<style scoped>
.queue-timeline-note {
  display: block;
  margin-bottom: 12px;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
</style>
