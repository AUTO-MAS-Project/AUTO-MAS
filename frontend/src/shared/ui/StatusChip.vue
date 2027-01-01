<script setup lang="ts">
import { computed } from 'vue'

/**
 * 状态胶囊：复用 Ant Design Vue Tag + Badge，保留既有 tone/dot 对外契约。
 */
const props = withDefaults(
  defineProps<{
    tone?: 'success' | 'warning' | 'error' | 'processing' | 'neutral'
    /** 前置圆点，正常状态用它，纯文字标签可以关掉 */
    dot?: boolean
  }>(),
  { tone: 'neutral', dot: true }
)

const antColor = computed(() => (props.tone === 'neutral' ? 'default' : props.tone))
</script>

<template>
  <a-tag class="ui-chip" :color="antColor" :bordered="false">
    <a-badge v-if="dot" :status="antColor" class="ui-chip-badge" aria-hidden="true" />
    <slot />
  </a-tag>
</template>

<style scoped>
.ui-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  margin-inline-end: 0;
}

.ui-chip-badge {
  line-height: 1;
}

.ui-chip-badge :deep(.ant-badge-status-text) {
  display: none;
}
</style>
