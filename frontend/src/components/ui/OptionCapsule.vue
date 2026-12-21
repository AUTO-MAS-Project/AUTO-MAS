<script setup lang="ts">
import { computed, ref } from 'vue'

export type OptionCapsuleValue = string | number | boolean

export interface OptionCapsuleOption {
  label: string
  value: OptionCapsuleValue
  disabled?: boolean
  badge?: string
  hint?: string
}

const props = withDefaults(
  defineProps<{
    value?: OptionCapsuleValue | null
    options: readonly OptionCapsuleOption[]
    size?: 'middle' | 'small'
    variant?: 'filled' | 'subtle'
    block?: boolean
    disabled?: boolean
    ariaLabel?: string
  }>(),
  {
    value: undefined,
    size: 'middle',
    variant: 'filled',
    block: false,
    disabled: false,
    ariaLabel: undefined,
  }
)

const emit = defineEmits<{
  'update:value': [value: OptionCapsuleValue]
  change: [value: OptionCapsuleValue]
}>()

const itemRefs = ref<(HTMLButtonElement | null)[]>([])

const activeIndex = computed(() => props.options.findIndex(opt => opt.value === props.value))
const focusIndex = computed(() =>
  activeIndex.value < 0 || props.options[activeIndex.value]?.disabled
    ? props.options.findIndex(opt => !opt.disabled)
    : activeIndex.value
)

function selectOption(opt: OptionCapsuleOption) {
  if (props.disabled || opt.disabled) return
  if (opt.value === props.value) return
  emit('update:value', opt.value)
  emit('change', opt.value)
}

function handleKeydown(event: KeyboardEvent, currentIndex: number) {
  if (props.disabled) return
  const enabledIndices = props.options
    .map((opt, idx) => (opt.disabled ? -1 : idx))
    .filter(idx => idx >= 0)
  if (!enabledIndices.length) return

  let targetIndex = -1
  if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
    const pos = enabledIndices.indexOf(currentIndex)
    targetIndex = enabledIndices[(pos + 1) % enabledIndices.length]!
  } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
    const pos = enabledIndices.indexOf(currentIndex)
    targetIndex = enabledIndices[(pos - 1 + enabledIndices.length) % enabledIndices.length]!
  } else if (event.key === 'Home') {
    targetIndex = enabledIndices[0]!
  } else if (event.key === 'End') {
    targetIndex = enabledIndices[enabledIndices.length - 1]!
  } else {
    return
  }

  event.preventDefault()
  const targetOption = props.options[targetIndex]
  if (targetOption) {
    selectOption(targetOption)
    itemRefs.value[targetIndex]?.focus()
  }
}

function showDivider(idx: number): boolean {
  if (props.variant !== 'filled') return false
  return idx > 0 && idx !== activeIndex.value && idx - 1 !== activeIndex.value
}
</script>

<template>
  <div
    class="ui-option-capsule"
    :class="[
      `ui-option-capsule--${size}`,
      `ui-option-capsule--${variant}`,
      {
        'ui-option-capsule--block': block,
        'ui-option-capsule--disabled': disabled,
      },
    ]"
    role="radiogroup"
    :aria-label="ariaLabel"
    :aria-disabled="disabled || undefined"
  >
    <button
      v-for="(opt, idx) in options"
      :key="String(opt.value)"
      :ref="
        el => {
          itemRefs[idx] = el as HTMLButtonElement | null
        }
      "
      type="button"
      role="radio"
      class="ui-option-capsule__item"
      :class="{
        'ui-option-capsule__item--active': idx === activeIndex,
        'ui-option-capsule__item--opt-disabled': !disabled && Boolean(opt.disabled),
        'ui-option-capsule__item--divider': showDivider(idx),
      }"
      :aria-checked="idx === activeIndex"
      :tabindex="idx === focusIndex ? 0 : -1"
      :disabled="disabled || Boolean(opt.disabled)"
      :title="opt.hint || opt.label"
      @click="selectOption(opt)"
      @keydown="handleKeydown($event, idx)"
    >
      <svg
        v-if="(disabled && idx === activeIndex) || (!disabled && opt.disabled)"
        class="ui-option-capsule__lock"
        viewBox="0 0 16 16"
        width="11"
        height="11"
        fill="none"
        stroke="currentColor"
        stroke-width="1.6"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <rect x="3.5" y="7" width="9" height="6.5" rx="1.5" />
        <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" />
      </svg>
      <span class="ui-option-capsule__label">{{ opt.label }}</span>
      <span v-if="opt.badge" class="ui-option-capsule__badge">{{ opt.badge }}</span>
    </button>
  </div>
</template>

<style scoped>
.ui-option-capsule {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  user-select: none;
  vertical-align: middle;
}

.ui-option-capsule--block {
  display: flex;
  width: 100%;
}

.ui-option-capsule--filled {
  padding: 3px;
  border-radius: 999px;
  background: var(--ant-color-fill-tertiary);
}

.ui-option-capsule--filled.ui-option-capsule--small {
  padding: 2px;
}

.ui-option-capsule--subtle {
  gap: 3px;
  padding: 0;
  background: transparent;
}

.ui-option-capsule--filled.ui-option-capsule--disabled {
  padding: 2px;
  background: var(--ant-color-bg-container-disabled);
  border: 1px dashed var(--ant-color-border);
  cursor: not-allowed;
}

.ui-option-capsule__item {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 26px;
  padding: 0 12px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ant-color-text);
  font-size: 13px;
  font-weight: 500;
  line-height: 1.25;
  cursor: pointer;
  white-space: nowrap;
  min-width: 0;
  transition:
    background-color 150ms ease,
    color 150ms ease,
    box-shadow 150ms ease;
}

.ui-option-capsule--block .ui-option-capsule__item {
  flex: 1 1 auto;
  padding: 0 10px;
}

.ui-option-capsule--small .ui-option-capsule__item {
  height: 22px;
  padding: 0 9px;
  font-size: 12px;
}

.ui-option-capsule__item:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: 1px;
  z-index: 1;
}

.ui-option-capsule__item--divider::before {
  content: '';
  position: absolute;
  left: 0;
  top: 26%;
  height: 48%;
  width: 1px;
  background: var(--ant-color-split);
}

.ui-option-capsule--filled
  .ui-option-capsule__item:not(.ui-option-capsule__item--active):not(:disabled):hover {
  background: var(--ant-color-fill-secondary);
}

.ui-option-capsule--filled .ui-option-capsule__item--active {
  background: var(--ant-color-bg-elevated);
  color: var(--ant-color-primary);
  box-shadow:
    0 1px 3px rgba(15, 23, 42, 0.12),
    0 0 0 0.5px var(--ant-color-border-secondary);
  font-weight: 600;
}

/* Dark mode elevated primary-tinted thumb */
html.dark .ui-option-capsule--filled {
  background: var(--ant-color-fill-quaternary);
  box-shadow: inset 0 0 0 1px var(--ant-color-border-secondary);
}

html.dark .ui-option-capsule--filled.ui-option-capsule--disabled {
  background: var(--ant-color-bg-container-disabled);
  box-shadow: none;
}

html.dark
  .ui-option-capsule--filled:not(.ui-option-capsule--disabled)
  .ui-option-capsule__item--active {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-text-light-solid);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.14),
    0 1px 3px rgba(0, 0, 0, 0.4);
}

/* Subtle variant (dense tables) */
.ui-option-capsule--subtle .ui-option-capsule__item {
  border-radius: var(--ant-border-radius-sm);
  padding: 0 8px;
}

.ui-option-capsule--subtle
  .ui-option-capsule__item:not(.ui-option-capsule__item--active):not(:disabled):hover {
  background: var(--ant-color-fill-tertiary);
}

.ui-option-capsule--subtle .ui-option-capsule__item--active {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-weight: 600;
}

/* Whole-control disabled */
.ui-option-capsule--disabled .ui-option-capsule__item {
  cursor: not-allowed;
  color: var(--ant-color-text-disabled);
}

.ui-option-capsule--disabled .ui-option-capsule__item--active {
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  box-shadow: none;
  font-weight: 600;
}

/* Single-option disabled */
.ui-option-capsule__item--opt-disabled {
  cursor: not-allowed;
  color: var(--ant-color-text-disabled);
  background: repeating-linear-gradient(
    -45deg,
    transparent,
    transparent 4px,
    var(--ant-color-fill-quaternary) 4px,
    var(--ant-color-fill-quaternary) 8px
  );
}

.ui-option-capsule__lock {
  flex-shrink: 0;
  opacity: 0.78;
}

.ui-option-capsule__label {
  overflow: hidden;
  text-overflow: ellipsis;
}

.ui-option-capsule__badge {
  font-size: 10px;
  line-height: 15px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--ant-color-success-bg);
  color: var(--ant-color-success);
  font-weight: 600;
  flex-shrink: 0;
}
</style>
