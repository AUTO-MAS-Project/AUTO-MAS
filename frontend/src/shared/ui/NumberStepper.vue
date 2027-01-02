<script setup lang="ts">
import { computed, ref } from 'vue'

const props = withDefaults(
  defineProps<{
    modelValue: number | null | undefined
    min?: number
    max?: number
    step?: number
    precision?: number
    unit?: string
    valueLabel?: string
    /** @deprecated 即将移除。旧面板传入的零值文案仍仅在数值为 0 时生效。 */
    zeroLabel?: string
    disabled?: boolean
    ariaLabel?: string
  }>(),
  {
    min: undefined,
    max: undefined,
    step: 1,
    precision: undefined,
    unit: undefined,
    valueLabel: undefined,
    zeroLabel: undefined,
    ariaLabel: undefined,
  }
)

const emit = defineEmits<{
  'update:modelValue': [value: number | null]
  change: [value: number | null]
  blur: []
  step: []
}>()

const focused = ref(false)
const displayLabel = computed(() => {
  if (focused.value || props.modelValue == null) return undefined
  return props.valueLabel ?? (props.modelValue === 0 ? props.zeroLabel : undefined)
})

function update(value: number | string | null) {
  const next = typeof value === 'number' && Number.isFinite(value) ? value : null
  emit('update:modelValue', next)
  emit('change', next)
}

function handleBlur() {
  focused.value = false
  emit('blur')
}
</script>

<template>
  <a-input-number
    class="number-stepper"
    :class="{ 'number-stepper--with-label': displayLabel }"
    :value="modelValue"
    :disabled="disabled"
    :min="min"
    :max="max"
    :step="step"
    :precision="precision"
    :addon-after="displayLabel || unit || undefined"
    :aria-label="ariaLabel"
    :aria-valuetext="
      displayLabel || (unit && modelValue != null ? `${modelValue} ${unit}` : undefined)
    "
    @update:value="update"
    @step="emit('step')"
    @focus="focused = true"
    @blur="handleBlur"
  />
</template>

<style scoped>
.number-stepper {
  width: 100%;
  max-width: 220px;
}

.number-stepper :deep(.ant-input-number-input) {
  font-variant-numeric: tabular-nums;
}
</style>
