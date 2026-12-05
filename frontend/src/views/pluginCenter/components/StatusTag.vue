<script setup lang="ts">
/**
 * 中性状态标签：底色与文字保持中性，文字用正文色，颜色只留给左侧圆点。
 *
 * antd 的彩色 a-tag 把状态色直接当文字色，浅色底上对比度不足
 * （success 约 2.2:1、processing 约 3.7:1）；这里只借它的语义，文字仍按正文色渲染。
 */
withDefaults(
  defineProps<{
    /** 圆点语义色；default 不画圆点 */
    tone?: 'success' | 'processing' | 'warning' | 'error' | 'default'
    role?: string
  }>(),
  { tone: 'default', role: undefined }
)
</script>

<template>
  <span class="status-tag" :role="role">
    <i v-if="tone !== 'default'" class="status-tag-dot" :class="`is-${tone}`" aria-hidden="true" />
    <slot />
  </span>
</template>

<style scoped>
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: var(--ant-border-radius-sm);
  background: var(--ant-color-fill-quaternary);
  color: var(--ant-color-text);
  font-size: 12px;
  line-height: 20px;
  white-space: nowrap;
}

.status-tag-dot {
  flex-shrink: 0;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ant-color-text-quaternary);
}

.status-tag-dot.is-success {
  background: var(--ant-color-success);
}

.status-tag-dot.is-processing {
  background: var(--ant-color-primary);
}

.status-tag-dot.is-warning {
  background: var(--ant-color-warning);
}

.status-tag-dot.is-error {
  background: var(--ant-color-error);
}
</style>
