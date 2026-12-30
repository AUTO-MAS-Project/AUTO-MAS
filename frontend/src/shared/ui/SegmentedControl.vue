<script setup lang="ts" generic="T extends string | number">
import { computed } from 'vue'

/**
 * 轻量分段控制器：1px 描边浅灰胶囊轨道，内层白色滑块随选中项用 transform 平移。
 * 所有选项等宽，适合页签或视图切换。
 */
interface SegmentedOption {
  value: T
  label?: string
  payload?: unknown
}

const props = withDefaults(
  defineProps<{
    value: T
    options: readonly SegmentedOption[]
    ariaLabel?: string
    /** 每个选项的最小宽度（px），保证等宽且不因文案长短抖动。 */
    minOptionWidth?: number
    /** large 用于插件中心顶部主切换，尺寸更大；默认保持紧凑工具条尺寸。 */
    size?: 'default' | 'large'
  }>(),
  { ariaLabel: undefined, minOptionWidth: 96, size: 'default' }
)

const emit = defineEmits<{
  'update:value': [value: T]
  change: [value: T]
}>()

const activeIndex = computed(() => props.options.findIndex(option => option.value === props.value))
const sliderStyle = computed(() => ({
  width: `calc((100% - var(--segmented-padding) * 2) / ${props.options.length || 1})`,
  transform: `translateX(${Math.max(activeIndex.value, 0) * 100}%)`,
  opacity: activeIndex.value >= 0 ? 1 : 0,
}))

const select = (option: SegmentedOption) => {
  if (option.value === props.value) return
  emit('update:value', option.value)
  emit('change', option.value)
}
</script>

<template>
  <div
    class="segmented-control"
    :class="{ 'is-large': size === 'large' }"
    role="group"
    :aria-label="ariaLabel"
    :style="{ '--segmented-option-min-width': `${minOptionWidth}px` }"
  >
    <span class="segmented-slider" aria-hidden="true" :style="sliderStyle" />
    <button
      v-for="(option, index) in options"
      :key="option.value"
      type="button"
      class="segmented-option"
      :class="{ 'is-active': index === activeIndex }"
      :aria-pressed="index === activeIndex"
      @click="select(option)"
    >
      <slot
        name="label"
        :option="option"
        :value="option.value"
        :payload="option.payload"
        :active="index === activeIndex"
      >
        {{ option.label }}
      </slot>
    </button>
  </div>
</template>

<style scoped>
.segmented-control {
  --segmented-height: 34px;
  --segmented-padding: 3px;
  --segmented-radius: 11px;
  --segmented-slider-radius: 8px;
  --segmented-option-padding: 14px;
  --segmented-font-size: 13px;
  position: relative;
  display: inline-grid;
  grid-auto-flow: column;
  grid-auto-columns: 1fr;
  box-sizing: border-box;
  height: var(--segmented-height);
  padding: var(--segmented-padding);
  border: 1px solid var(--ant-color-border-secondary, #e5e7eb);
  border-radius: var(--segmented-radius);
  background: var(--ant-color-fill-quaternary, #f3f4f6);
  isolation: isolate;
}

.segmented-control.is-large {
  --segmented-height: 42px;
  --segmented-padding: 4px;
  --segmented-radius: 14px;
  --segmented-slider-radius: 10px;
  --segmented-option-padding: 18px;
  --segmented-font-size: 15px;
}

.segmented-slider {
  position: absolute;
  top: var(--segmented-padding);
  bottom: var(--segmented-padding);
  left: var(--segmented-padding);
  z-index: 0;
  border-radius: var(--segmented-slider-radius);
  background: var(--ant-color-bg-container, #fff);
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.08),
    0 2px 5px rgba(15, 23, 42, 0.05);
  pointer-events: none;
  transition:
    transform 260ms cubic-bezier(0.32, 0.72, 0, 1),
    opacity 160ms ease;
  will-change: transform;
}

.segmented-option {
  position: relative;
  z-index: 1;
  display: inline-flex;
  min-width: var(--segmented-option-min-width, 96px);
  height: 100%;
  margin: 0;
  padding: 0 var(--segmented-option-padding);
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--segmented-slider-radius);
  background: transparent;
  color: color-mix(in srgb, var(--ant-color-text, #1f2328) 45%, transparent);
  font: inherit;
  font-size: var(--segmented-font-size);
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: color 180ms cubic-bezier(0.22, 1, 0.36, 1);
  -webkit-tap-highlight-color: transparent;
}

.segmented-option:hover:not(.is-active) {
  color: color-mix(in srgb, var(--ant-color-text, #1f2328) 68%, transparent);
}

/* 视觉尺寸保持紧凑，实际点击热区向上下扩展到 44px 舒适线。 */
.segmented-option::after {
  position: absolute;
  inset: -9px 0;
  border-radius: inherit;
  content: '';
}

.segmented-option:focus-visible {
  outline: 2px solid var(--ant-color-primary-border, #1677ff);
  outline-offset: 2px;
}

.segmented-option.is-active {
  color: var(--ant-color-text, #1f2328);
  font-weight: 650;
}
</style>
