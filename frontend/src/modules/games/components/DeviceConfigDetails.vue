<template>
  <a-descriptions :column="narrow ? 1 : 2" size="small" bordered>
    <a-descriptions-item v-for="field in fields" :key="field.key" :label="label(field)">
      {{ formatValue(field.value) }}
    </a-descriptions-item>
  </a-descriptions>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { GameDeviceRow } from '@/platform/games/games'
import { deviceReadOnlyFields } from '../gamePresentation'

const props = defineProps<{ device: GameDeviceRow; narrow?: boolean }>()
const { t, te } = useI18n()
const fields = computed(() => deviceReadOnlyFields(props.device))
function label(field: (typeof fields.value)[number]): string {
  const key = `core.games.options.${field.field}`
  return te(key) ? t(key) : field.description || field.field
}
function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return t(value ? 'core.common.yes' : 'core.common.no')
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
</script>
