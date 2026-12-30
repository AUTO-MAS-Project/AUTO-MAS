<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{ title: string; progress?: number }>()
const hasProgress = computed(() => props.progress !== undefined)
const clampedProgress = computed(() => Math.min(100, Math.max(0, Math.round(props.progress ?? 0))))
</script>
<template>
  <div
    class="launch-rail"
    :class="{ determinate: hasProgress }"
    role="progressbar"
    :aria-valuenow="hasProgress ? clampedProgress : undefined"
    :aria-valuemin="hasProgress ? 0 : undefined"
    :aria-valuemax="hasProgress ? 100 : undefined"
    :aria-label="title"
  >
    <span :style="hasProgress ? { width: `${clampedProgress}%` } : undefined"></span>
  </div>
</template>
<style scoped>
.launch-rail {
  height: 4px;
  margin-top: 12px;
  border-radius: 2px;
  background: var(--ant-color-fill-secondary);
  overflow: hidden;
}

.launch-rail span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--ant-color-primary);
}

.launch-rail:not(.determinate) span {
  width: 36%;
  animation: launch-sweep 1.35s ease-in-out infinite alternate;
}

.launch-rail.determinate span {
  transition: width 0.4s ease;
}

@keyframes launch-sweep {
  from {
    transform: translateX(0);
  }

  to {
    transform: translateX(178%);
  }
}

@media (prefers-reduced-motion: reduce) {
  .launch-rail:not(.determinate) span {
    width: 100%;
    animation: none;
  }

  .launch-rail.determinate span {
    transition: none;
  }
}
</style>
