<script setup lang="ts">
import { computed } from 'vue'
import { LockOutlined } from '@ant-design/icons-vue'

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

// AntDV Segmented 仅接受 string | number 作为 value，用索引映射以兼容 boolean 选项值。
const activeIndex = computed(() => props.options.findIndex(opt => opt.value === props.value))

const segmentedOptions = computed(() =>
  props.options.map((opt, idx) => ({
    value: idx,
    disabled: Boolean(props.disabled || opt.disabled),
    payload: opt,
  }))
)

function emitValue(next: OptionCapsuleValue) {
  if (props.disabled || next === props.value) return
  emit('update:value', next)
  emit('change', next)
}

function handleSegmentedChange(index: string | number) {
  const opt = props.options[Number(index)]
  if (!opt || opt.disabled) return
  emitValue(opt.value)
}
</script>

<template>
  <a-segmented
    v-if="variant === 'filled'"
    class="ui-option-capsule ui-option-capsule--filled"
    :value="activeIndex >= 0 ? activeIndex : undefined"
    :options="segmentedOptions"
    :size="size"
    :block="block"
    :disabled="disabled"
    :aria-label="ariaLabel"
    @change="handleSegmentedChange"
  >
    <template #label="{ payload }">
      <span
        class="ui-option-capsule__content"
        :title="payload.hint || payload.label"
      >
        <LockOutlined
          v-if="(disabled && payload.value === value) || (!disabled && payload.disabled)"
          class="ui-option-capsule__lock"
          aria-hidden="true"
        />
        <span>{{ payload.label }}</span>
        <a-tag
          v-if="payload.badge"
          color="success"
          :bordered="false"
          class="ui-option-capsule__badge"
        >
          {{ payload.badge }}
        </a-tag>
      </span>
    </template>
  </a-segmented>

  <div
    v-else
    class="ui-option-capsule ui-option-capsule--subtle"
    :class="{ 'ui-option-capsule--block': block }"
    role="radiogroup"
    :aria-label="ariaLabel"
    :aria-disabled="disabled || undefined"
  >
    <a-checkable-tag
      v-for="opt in options"
      :key="String(opt.value)"
      :checked="opt.value === value"
      :class="{
        'ui-option-capsule__tag--disabled': disabled || opt.disabled,
      }"
      :title="opt.hint || opt.label"
      @change="() => !(disabled || opt.disabled) && emitValue(opt.value)"
    >
      <span class="ui-option-capsule__content">
        <LockOutlined
          v-if="(disabled && opt.value === value) || (!disabled && opt.disabled)"
          class="ui-option-capsule__lock"
          aria-hidden="true"
        />
        <span>{{ opt.label }}</span>
        <a-tag
          v-if="opt.badge"
          color="success"
          :bordered="false"
          class="ui-option-capsule__badge"
        >
          {{ opt.badge }}
        </a-tag>
      </span>
    </a-checkable-tag>
  </div>
</template>

<style scoped>
.ui-option-capsule--subtle {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

.ui-option-capsule--block {
  display: flex;
  width: 100%;
}

.ui-option-capsule__content {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.ui-option-capsule__lock {
  font-size: 11px;
  opacity: 0.75;
}

.ui-option-capsule__badge {
  margin-inline-end: 0;
  padding-inline: 5px;
  font-size: 11px;
  line-height: 16px;
}

.ui-option-capsule__tag--disabled {
  cursor: not-allowed;
  opacity: 0.5;
}
</style>
