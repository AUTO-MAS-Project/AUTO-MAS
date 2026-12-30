<script setup lang="ts">
import { primaryMarketTagTone } from '../pluginMarketTags'

/**
 * 插件市场标签组：主标签按分类着色并带圆点，副标签使用柔和中性胶囊。
 * 默认单行裁切整枚标签，详情等需要完整展示的场景传 wrap。
 */
defineProps<{ tags: readonly string[]; wrap?: boolean }>()
</script>

<template>
  <div class="market-tag-list" :class="{ 'is-wrap': wrap }">
    <span
      v-for="(tag, index) in tags"
      :key="`${index}-${tag}`"
      class="market-tag"
      :class="
        index === 0 ? ['is-primary', `market-tag--${primaryMarketTagTone(tag)}`] : 'is-secondary'
      "
      :title="tag"
    >
      <span class="market-tag-text">{{ tag }}</span>
    </span>
  </div>
</template>

<style scoped>
.market-tag-list {
  display: flex;
  min-width: 0;
  max-height: 26px;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  overflow: hidden;
}

.market-tag-list.is-wrap {
  max-height: none;
  overflow: visible;
}

.market-tag {
  display: inline-flex;
  min-width: 56px;
  max-width: 100%;
  height: 26px;
  box-sizing: border-box;
  flex: 0 0 auto;
  padding: 0 var(--space-3);
  justify-content: center;
  align-items: center;
  gap: var(--space-1);
  border-radius: 8px;
  font-size: 12px;
  font-weight: 500;
  line-height: 20px;
  letter-spacing: 0.01em;
  white-space: nowrap;
}

.market-tag-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.market-tag.is-primary {
  padding-left: var(--space-2);
  background: var(--market-tag-bg, var(--ant-color-primary-bg));
  box-shadow: inset 0 0 0 1px var(--market-tag-border, var(--ant-color-primary-border));
  color: var(--market-tag-fg, var(--ant-color-primary));
  font-weight: 600;
}

.market-tag.is-primary::before {
  content: '';
  width: 6px;
  height: 6px;
  flex: 0 0 6px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.75;
}

.market-tag.is-secondary {
  background: var(--ant-color-fill-tertiary);
  box-shadow: inset 0 0 0 1px var(--ant-color-border-secondary);
  color: var(--ant-color-text-secondary);
}

.market-tag--specialized {
  --market-tag-fg: #5b4bd6;
  --market-tag-bg: #f1eeff;
  --market-tag-border: #dcd4ff;
}

.market-tag--emulator {
  --market-tag-fg: #0d8793;
  --market-tag-bg: #e6f7f8;
  --market-tag-border: #c8eaed;
}

.market-tag--gameAdapter {
  --market-tag-fg: #24875b;
  --market-tag-bg: #eaf8f0;
  --market-tag-border: #cdecdb;
}

.market-tag--community {
  --market-tag-fg: #b6538b;
  --market-tag-bg: #fceef7;
  --market-tag-border: #f4d4e7;
}

.market-tag--other {
  --market-tag-fg: var(--ant-color-text-secondary);
  --market-tag-bg: var(--ant-color-fill-tertiary);
  --market-tag-border: var(--ant-color-border-secondary);
}

:global(html.dark) .market-tag--specialized {
  --market-tag-fg: #c7bcff;
  --market-tag-bg: rgba(124, 108, 255, 0.18);
  --market-tag-border: rgba(124, 108, 255, 0.34);
}

:global(html.dark) .market-tag--emulator {
  --market-tag-fg: #6fe0ea;
  --market-tag-bg: rgba(6, 182, 212, 0.16);
  --market-tag-border: rgba(6, 182, 212, 0.32);
}

:global(html.dark) .market-tag--gameAdapter {
  --market-tag-fg: #8fe6b5;
  --market-tag-bg: rgba(34, 197, 94, 0.15);
  --market-tag-border: rgba(34, 197, 94, 0.3);
}

:global(html.dark) .market-tag--community {
  --market-tag-fg: #f5a8d1;
  --market-tag-bg: rgba(236, 72, 153, 0.16);
  --market-tag-border: rgba(236, 72, 153, 0.32);
}
</style>
