<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ title: string; progress?: number }>()
const hasProgress = computed(() => props.progress !== undefined)
const clampedProgress = computed(() => Math.min(100, Math.max(0, Math.round(props.progress ?? 0))))
</script>

<template>
  <a-progress
    class="operation-progress"
    :percent="hasProgress ? clampedProgress : 100"
    :status="hasProgress && clampedProgress >= 100 ? 'success' : 'active'"
    :show-info="false"
    size="small"
    :aria-label="title"
    :aria-valuenow="hasProgress ? clampedProgress : undefined"
  />
</template>

<style scoped>
.operation-progress {
  margin-top: 12px;
  margin-bottom: 0;
}
</style>
