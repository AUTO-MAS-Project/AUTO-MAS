<script setup lang="ts" generic="T extends number | null | undefined">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import FieldLabelWithHint from './FieldLabelWithHint.vue'

const MAX_VALUE = 9999

const props = defineProps<{
  kind: 'daily' | 'retry' | 'timeout'
  label: string
  hint: string
  enhanced?: boolean
}>()

const value = defineModel<T>({ required: true })
const emit = defineEmits<{
  save: [value: T]
  change: [value: number | string | null]
}>()

const { t } = useI18n()

const minValue = computed(() => (props.kind === 'daily' ? 0 : 1))
const stepValue = computed(() => (props.kind === 'timeout' ? 5 : 1))

function clampNumber(raw: unknown): number {
  const parsed =
    typeof raw === 'number' ? raw : typeof raw === 'string' && raw.trim() !== '' ? Number(raw) : NaN
  const numeric = Number.isFinite(parsed) ? Math.trunc(parsed) : minValue.value
  return Math.min(MAX_VALUE, Math.max(minValue.value, numeric))
}

const currentNumeric = computed(() => clampNumber(value.value))
const isUnlimited = computed(() => props.kind === 'daily' && currentNumeric.value === 0)
const addonAfter = computed(() => {
  if (isUnlimited.value) return t('core.edit.stepperUnlimited')
  if (props.kind === 'daily') return t('core.edit.stepperUnitDaily')
  if (props.kind === 'retry') return t('core.edit.stepperUnitRetry')
  return t('core.edit.stepperUnitTimeout')
})

function handleChange(next: number | string | null) {
  if (typeof next === 'number' && Number.isFinite(next)) {
    const clamped = clampNumber(next) as T
    value.value = clamped
    emit('change', clamped as number)
  }
}

function handleCommit() {
  const clamped = clampNumber(value.value) as T
  value.value = clamped
  emit('save', clamped)
}
</script>

<template>
  <a-form-item>
    <template #label>
      <FieldLabelWithHint :text="label" :hint="hint" variant="form" />
    </template>
    <a-input-number
      class="script-run-limit-input"
      :value="currentNumeric"
      :min="minValue"
      :max="MAX_VALUE"
      :step="stepValue"
      :precision="0"
      :addon-after="addonAfter"
      @update:value="handleChange"
      @blur="handleCommit"
      @press-enter="handleCommit"
      @step="handleCommit"
    />
  </a-form-item>
</template>

<style scoped>
.script-run-limit-input {
  width: 100%;
  max-width: 220px;
}

.script-run-limit-input :deep(.ant-input-number-input) {
  font-variant-numeric: tabular-nums;
}
</style>
