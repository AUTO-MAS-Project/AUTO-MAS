<script setup lang="ts">
import { computed } from 'vue'
import './declarativeGrid.css'
import { configurationFieldSpan } from './declarativeLayout'
import type { DeclarativeHint } from '@/plugin-panel/declarative/useDeclarativeOptions'
const ACCOUNT_SCRIPT_HOOK_FIELDS = new Set([
  'if_script_before_task',
  'script_before_task',
  'if_script_after_task',
  'script_after_task',
])

const props = defineProps<{
  hints: DeclarativeHint[]
}>()
const field = (name: string) => props.hints.find(hint => hint.field === name)
const rows = computed(() => {
  const names = [
    ['name', 'enabled', 'remained_day'],
    ['id', 'password'],
  ]
  const reserved = new Set([
    ...names.flat(),
    'notes',
    'mode',
    'if_quick_config',
    'tags',
    ...ACCOUNT_SCRIPT_HOOK_FIELDS,
  ])
  return [
    ...names.map(row => row.flatMap(name => (field(name) ? [field(name)!] : []))),
    props.hints.filter(hint => !reserved.has(hint.field ?? '')),
    field('notes') ? [field('notes')!] : [],
  ].filter(row => row.length)
})
const isDynamicRow = (row: DeclarativeHint[]) =>
  row.some(
    hint =>
      !['name', 'enabled', 'remained_day', 'id', 'password', 'notes'].includes(hint.field ?? '')
  )
</script>

<template>
  <div class="account-info-preset">
    <div
      v-for="(row, index) in rows"
      :key="index"
      :style="{ '--account-info-columns': row.length }"
      :class="isDynamicRow(row) ? 'config-field-grid' : 'account-info-row'"
    >
      <div
        v-for="hint in row"
        :key="hint.field"
        :class="{ 'config-field-grid-item': isDynamicRow(row) }"
        :style="
          isDynamicRow(row) ? { '--config-field-span': configurationFieldSpan(hint) } : undefined
        "
      >
        <slot name="field" :hint="hint" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.account-info-preset {
  container-type: inline-size;
  display: grid;
  gap: 24px;
}
.account-info-row {
  display: grid;
  grid-template-columns: repeat(var(--account-info-columns), minmax(0, 1fr));
  gap: 24px 32px;
}
.account-info-row > div {
  min-width: 0;
}
.account-info-row :deep(.number-stepper) {
  max-width: none;
}
@container (max-width: 640px) {
  .account-info-row {
    grid-auto-flow: row;
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
