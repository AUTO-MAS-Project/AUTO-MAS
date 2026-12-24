<template>
  <div class="weekday-buttons">
    <button
      v-for="(name, i) in weekdays"
      :key="i"
      type="button"
      :class="{ on: days[i] }"
      :aria-pressed="days[i]"
      @click="toggle(i)"
    >
      {{ name }}
    </button>
  </div>
</template>

<script setup lang="ts">
import { useTimelineWords } from './useTimelineWords'

const props = defineProps<{ days: readonly boolean[]; keepOne?: boolean }>()
const emit = defineEmits<{ change: [days: boolean[]] }>()
const { weekdays } = useTimelineWords()

function toggle(index: number) {
  const next = props.days.map((on, i) => (i === index ? !on : on))
  if (!props.keepOne || next.some(Boolean)) emit('change', next)
}
</script>

<style scoped>
.weekday-buttons {
  display: flex;
  gap: 4px;
}

.weekday-buttons button {
  min-width: 28px;
  height: 28px;
  padding: 0 4px;
  border: 0;
  border-radius: 8px;
  background: var(--ant-color-fill-tertiary);
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  cursor: pointer;
}

.weekday-buttons button.on {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-text);
  font-weight: 600;
}
</style>
