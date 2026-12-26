<template>
  <div
    class="loop-link"
    :class="link.kind"
    :style="{
      left: `${link.x}px`,
      top: `${top}px`,
      width: `${link.width}px`,
      height: `${height}px`,
    }"
  >
    <button
      v-if="link.label"
      type="button"
      :style="{ left: `${link.label}px` }"
      :title="t(`core.timeline.block.${link.kind === 'loop' ? 'editEvery' : 'editGap'}`)"
      @pointerdown.stop
      @click="emit('edit', $event)"
    >
      <RunIcon v-if="link.kind === 'loop'" :script-id="run.scriptId" class="picture" />{{
        link.text
      }}
    </button>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { TimelineRun } from '../model/types'
import RunIcon from './RunIcon.vue'
import type { BlockLink } from './blockModel'

/** 两轮循环之间、隔几分钟接上的：同色虚线，中间写隔多久，点它直接改。 */
defineProps<{
  link: BlockLink
  run: TimelineRun
  /** 和它后面那一块同一层 */
  top: number
  height: number
}>()
const emit = defineEmits<{ edit: [event: MouseEvent] }>()

const { t } = useI18n()
</script>

<style scoped>
.loop-link {
  position: absolute;
  pointer-events: none;
}

.loop-link::before {
  position: absolute;
  top: 50%;
  right: 3px;
  left: 3px;
  height: 2px;
  margin-top: -1px;
  background: repeating-linear-gradient(
    90deg,
    color-mix(in srgb, var(--lane-solid) 60%, transparent) 0 5px,
    transparent 5px 10px
  );
  content: '';
}

.loop-link button {
  position: absolute;
  /* 盖住从这儿经过的跨行竖线 */
  z-index: 1;
  top: 50%;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: min(24px, 100%);
  padding: 0 10px;
  border: 0;
  border-radius: 12px;
  background: var(--timeline-lane-bg);
  color: var(--ant-color-text);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  transform: translate(-50%, -50%);
  cursor: pointer;
  pointer-events: auto;
}

.loop-link.loop button {
  box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--lane-solid) 45%, transparent);
}

.loop-link button:hover {
  background: var(--ant-color-bg-container);
}

.picture {
  --run-icon-size: 17px;

  margin-left: -4px;
}
</style>
