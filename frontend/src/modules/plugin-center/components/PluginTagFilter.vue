<script setup lang="ts">
import { computed, markRaw, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  ApiOutlined,
  DesktopOutlined,
  EllipsisOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  ToolOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons-vue'
import {
  MARKET_PRIMARY_TAG_IDS,
  primaryTagLabel,
  type MarketPrimaryTagId,
} from '../pluginMarketTags'

/** 市场与已安装共用的主标签胶囊筛选条：固定展示「全部」+ 所有主标签（含其他）。 */
const props = defineProps<{ modelValue: MarketPrimaryTagId | null }>()
const emit = defineEmits<{ 'update:modelValue': [value: MarketPrimaryTagId | null] }>()
const { t, locale } = useI18n()

const TAG_ICONS: Record<MarketPrimaryTagId, Component> = {
  specialized: markRaw(ApiOutlined),
  emulator: markRaw(DesktopOutlined),
  gameAdapter: markRaw(ThunderboltOutlined),
  tools: markRaw(ToolOutlined),
  community: markRaw(TeamOutlined),
  other: markRaw(EllipsisOutlined),
}

const options = computed(() => [
  {
    value: null as MarketPrimaryTagId | null,
    label: t('core.plugins.filter.all'),
    icon: UnorderedListOutlined,
  },
  ...MARKET_PRIMARY_TAG_IDS.map(value => ({
    value: value as MarketPrimaryTagId | null,
    label: primaryTagLabel(value, locale.value),
    icon: TAG_ICONS[value],
  })),
])
</script>

<template>
  <div class="plugin-tag-filter" role="group" :aria-label="t('core.plugins.filterByTag')">
    <button
      v-for="option in options"
      :key="option.value ?? 'all'"
      type="button"
      class="plugin-tag-pill"
      :class="{ 'is-active': props.modelValue === option.value }"
      :aria-pressed="props.modelValue === option.value"
      @click="emit('update:modelValue', option.value)"
    >
      <component :is="option.icon" class="plugin-tag-pill-icon" />
      <span>{{ option.label }}</span>
    </button>
  </div>
</template>

<style scoped>
.plugin-tag-filter {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-4);
}

.plugin-tag-pill {
  position: relative;
  display: inline-flex;
  height: 36px;
  box-sizing: border-box;
  padding: 0 var(--space-4);
  align-items: center;
  gap: var(--space-2);
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--ant-color-fill-tertiary);
  box-shadow: var(--elevation-0);
  color: var(--ant-color-text-secondary);
  font-family: inherit;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color var(--duration-micro) var(--ease-move),
    border-color var(--duration-micro) var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    color var(--duration-micro) var(--ease-move),
    transform var(--duration-micro) var(--ease-move);
}

.plugin-tag-pill:hover {
  background: var(--ant-color-fill-secondary);
  box-shadow: var(--elevation-1);
  color: var(--ant-color-text);
  transform: translateY(-1px);
}

/* 视觉 36px 高，热区扩到 44px；配合 16px 间距，相邻热区仍保持 8px 间隔。 */
.plugin-tag-pill::after {
  position: absolute;
  inset: -5px -2px;
  border-radius: inherit;
  content: '';
}

.plugin-tag-pill:active {
  box-shadow: var(--elevation-0);
  transform: translateY(1px);
}

.plugin-tag-pill:focus-visible {
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.plugin-tag-pill.is-active {
  background: var(--ant-color-primary);
  box-shadow: var(--elevation-1);
  color: #fff;
}

.plugin-tag-pill.is-active:hover {
  background: var(--ant-color-primary-hover);
  color: #fff;
}

.plugin-tag-pill.is-active:active {
  background: var(--ant-color-primary-active);
  box-shadow: var(--elevation-0);
}

.plugin-tag-pill-icon {
  font-size: 16px;
}
</style>
