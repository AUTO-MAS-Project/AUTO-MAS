<template>
  <Teleport to="body">
    <div class="timeline-block-tip" :style="place">
      <b>{{ targetName(run) }} · {{ stateText(run) }}</b>
      <span v-for="line in lines" :key="line">{{ line }}</span>
      <span v-if="why" class="why">{{ why }}</span>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useTimelineContext } from '../context'
import { wholeMinutes } from '../model/clock'
import { leadOf } from '../model/fileQueue'
import { isBlocked, isOver } from '../model/runRules'
import type { BlockView } from './blockModel'
import { endOf } from './roundMarks'
import { useRunText } from './useRunText'

const props = defineProps<{ block: BlockView; x: number; y: number }>()

const ctx = useTimelineContext()
const { t, words, targetName, laneName, stateText, whyText, howText } = useRunText()

const run = computed(() => props.block.run)
const place = computed(() => {
  const { innerWidth, innerHeight } = window
  const left = `${Math.min(props.x + 12, innerWidth - 310)}px`
  // 快到底了就放鼠标上面
  return props.y + 150 > innerHeight
    ? { left, bottom: `${innerHeight - props.y + 12}px` }
    : { left, top: `${props.y + 20}px` }
})
const why = computed(() => whyText(run.value))

function timeLine(): string {
  const { power, state, estimate, scriptId } = run.value
  const { at } = props.block
  const start = words.time(at)
  const end = endOf(run.value)
  if (isBlocked(run.value)) return start
  if (isOver(run.value)) {
    const n = wholeMinutes(end - at)
    return t('core.timeline.tip.done', { start, end: words.time(end), n })
  }
  if (power !== null) return t('core.timeline.tip.countdown', { time: start, n: estimate })
  if (state === 'running') {
    const until = words.time(Math.max(at + estimate, ctx.now.value))
    return t('core.timeline.tip.running', { start, end: until })
  }
  const fresh = scriptId !== null && ctx.scriptOf(scriptId)?.estimate === null
  return fresh
    ? t('core.timeline.tip.neverRun', { time: start })
    : t('core.timeline.tip.plan', { time: start, n: Math.round(estimate) })
}

const lines = computed(() => {
  const { file, users, scriptId, lane, power, itemId, slotId, state, occurrence, index } = run.value
  const out = [timeLine()]
  if (power === null) {
    const known = ctx.scriptOf(scriptId)?.users ?? []
    const names = users.map(id => known.find(user => user.id === id)?.name ?? id)
    out.push([file ?? names.join(', '), laneName(lane)].filter(Boolean).join(' · '))
  }
  // 时刻上面已经写了；接在谁后面、每隔多久、只这一次的才再说一句
  const item = ctx.itemOf(itemId)
  const queue = item && ctx.queueOf(item.id)
  const once = queue?.slots.some(slot => slot.id === slotId && slot.once !== null)
  const behind = item && index > 0 && leadOf(queue?.items ?? []) !== item
  if (item && (behind || queue?.loop || queue?.follow || once)) out.push(howText(item))
  if (props.block.piled) out.push(t('core.timeline.set.pilesUp'))
  if (state === 'next') {
    out.push(t('core.timeline.tip.roundStarted', { time: words.time(occurrence) }))
  }
  return out
})
</script>

<style scoped>
.timeline-block-tip {
  position: fixed;
  z-index: 1060;
  max-width: 300px;
  padding: 9px 13px;
  border-radius: var(--ant-border-radius);
  background: var(--ant-color-bg-elevated);
  box-shadow: var(--ant-box-shadow-secondary);
  color: var(--ant-color-text);
  font-size: 13px;
  line-height: 20px;
  /* 脚本路径一长串没有空格 */
  overflow-wrap: anywhere;
  pointer-events: none;
}

.timeline-block-tip b,
.timeline-block-tip span {
  display: block;
}

.why {
  /* 浅色底上警告色太浅，看不清 */
  color: color-mix(in srgb, var(--ant-color-warning) 60%, var(--ant-color-text));
}
</style>
