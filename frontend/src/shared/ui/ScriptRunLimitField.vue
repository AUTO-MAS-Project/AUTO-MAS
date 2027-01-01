<script setup lang="ts" generic="T extends number | null | undefined">
import { computed, ref } from 'vue'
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

const draft = ref<number | string | null>()
const currentNumeric = computed(() =>
  draft.value === undefined ? clampNumber(value.value) : draft.value
)
const isUnlimited = computed(() => props.kind === 'daily' && currentNumeric.value === 0)
const addonAfter = computed(() => {
  if (isUnlimited.value) return t('core.edit.stepperUnlimited')
  if (props.kind === 'daily') return t('core.edit.stepperUnitDaily')
  if (props.kind === 'retry') return t('core.edit.stepperUnitRetry')
  return t('core.edit.stepperUnitTimeout')
})

function handleCommit() {
  // AntDV 在同一轮触发 update:value 和 step/blur，此时父组件的值还未回刷。
  const next = draft.value
  draft.value = undefined
  if (next == null) return
  const clamped = clampNumber(next)
  if (clamped === value.value) return
  value.value = clamped as T
  emit('change', clamped)
  emit('save', clamped as T)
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
      @update:value="draft = $event"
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
