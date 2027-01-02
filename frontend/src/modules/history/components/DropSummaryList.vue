<template>
  <div class="drop-summary" :class="`drop-summary--${variant}`">
    <div v-if="scripts.length > 1" class="drop-summary-filter">
      <span class="filter-label">{{ t('core.history.stats.scriptFilter') }}</span>
      <a-select
        :value="selectedScript"
        size="small"
        class="script-select"
        :options="scriptOptions"
        @change="handleScriptChange"
      />
    </div>
    <div class="drop-summary-list">
      <div
        v-for="entry in entries"
        :key="entry.item"
        class="drop-summary-item"
        :title="sourceText(entry)"
      >
        <span class="drop-summary-name">{{ entry.item }}</span>
        <span class="drop-summary-count">×{{ entry.count }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, ref, watch } from 'vue'
import type { HistoryDropSummary } from '@/api'
import {
  dropSummaryEntries,
  dropSummaryScripts,
  type DropSummaryEntry,
} from '../dropSummary'

const { t } = useI18n()

interface Props {
  summary: HistoryDropSummary[]
  variant?: 'card' | 'popover'
}

const props = withDefaults(defineProps<Props>(), { variant: 'card' })

const selectedScript = ref('')

const scripts = computed(() => dropSummaryScripts(props.summary))

const scriptOptions = computed(() => [
  { value: '', label: t('core.history.stats.allScripts') },
  ...scripts.value.map(script => ({ value: script, label: script })),
])

const entries = computed(() =>
  dropSummaryEntries(props.summary, selectedScript.value || undefined)
)

// 切换分组/账号时组件会被复用：旧筛选不再适用或只剩一个托管时回到全部。
watch(scripts, scripts => {
  if (scripts.length <= 1 || !scripts.includes(selectedScript.value)) {
    selectedScript.value = ''
  }
})

const handleScriptChange = (value: string) => {
  selectedScript.value = value
}

const sourceText = (entry: DropSummaryEntry): string => {
  const parts: string[] = []
  const stages = Object.entries(entry.byStage)
  if (stages.length) {
    parts.push(
      `${t('core.history.stats.byStage')}: ${stages
        .map(([stage, count]) => `${stage} ×${count}`)
        .join(', ')}`
    )
  }
  const scripts = Object.entries(entry.byScript)
  if (scripts.length > 1 || (scripts.length === 1 && scripts[0][0])) {
    parts.push(
      `${t('core.history.stats.byScript')}: ${scripts
        .map(([script, count]) => `${script} ×${count}`)
        .join(', ')}`
    )
  }
  return parts.join(' | ')
}
</script>

<style scoped>
.drop-summary {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.drop-summary-filter {
  display: flex;
  align-items: center;
  gap: 8px;
}

.filter-label {
  font-size: 12px;
  color: var(--ant-color-text-secondary);
  white-space: nowrap;
}

.script-select {
  min-width: 140px;
}

.drop-summary-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-height: 180px;
  overflow-y: auto;
}

.drop-summary-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 10px;
  background: var(--ant-color-fill-quaternary);
  border-radius: 6px;
  font-size: 12px;
  max-width: 100%;
}

.drop-summary-name {
  color: var(--ant-color-text);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drop-summary-count {
  color: var(--ant-color-primary);
  font-weight: 600;
  white-space: nowrap;
}

.drop-summary--popover {
  max-width: 300px;
  max-height: 320px;
  overflow-y: auto;
}

.drop-summary--popover .drop-summary-list {
  flex-direction: column;
  flex-wrap: nowrap;
  max-height: none;
  overflow: visible;
}

.drop-summary--popover .drop-summary-item {
  justify-content: space-between;
}
</style>
