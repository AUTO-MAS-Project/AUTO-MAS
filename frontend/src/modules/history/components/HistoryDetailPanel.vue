<template>
  <div class="detail-panel">
    <!-- 未选择用户时的空状态 -->
    <div v-if="!hasUserSelected" class="empty-state">
      <NoData :image-style="{ height: '56px' }">
        <template #description>
          <div>{{ t('core.history.selectUser') }}</div>
          <div>{{ t('core.history.selectUserDesc') }}</div>
        </template>
      </NoData>
    </div>

    <!-- 已选择用户时显示详情 -->
    <div v-else class="detail-content">
      <a-alert
        v-if="aggregateErrors.length"
        type="warning"
        show-icon
        class="aggregate-warning"
        :message="t('core.history.aggregateWarning')"
        :description="aggregateErrors.map(error => `${error.key}: ${error.message}`).join('; ')"
      />
      <!-- 统计信息卡片 -->
      <UserStatisticsCard
        :recruit-statistics="recruitStatistics"
        :drop-statistics="dropStatistics"
        :matrix-statistics="matrixStatistics"
        :pull-count-statistics="pullCountStatistics"
      />

      <!-- 执行摘要 KPI 卡片与快速日志预览 -->
      <div v-if="records.length" class="history-kpi-grid">
        <div class="history-kpi-card">
          <span class="history-kpi-label">{{ t('core.history.recordList') }}</span>
          <span class="history-kpi-value">{{ records.length }}</span>
        </div>
        <div class="history-kpi-card">
          <span class="history-kpi-label">{{ t('core.history.done') }}</span>
          <span class="history-kpi-value history-kpi-value--success">
            {{ summaryCounts.ok }} ({{ summaryCounts.rate }}%)
          </span>
        </div>
        <div class="history-kpi-card">
          <span class="history-kpi-label">{{ t('core.history.failed') }}</span>
          <span
            class="history-kpi-value"
            :class="{ 'history-kpi-value--error': summaryCounts.fail > 0 }"
          >
            {{ summaryCounts.fail }}
          </span>
        </div>
      </div>

      <div v-if="records.length" class="history-summary-bar">
        <div class="history-summary-left">
          <span class="app-pill app-pill-info">
            {{
              t('bootstrap.uiEnhance.historySummary', {
                total: records.length,
                ok: summaryCounts.ok,
                fail: summaryCounts.fail,
              })
            }}
          </span>
          <span
            v-if="summaryCounts.storageWarningRecords > 0"
            class="app-pill app-pill-warning"
          >
            {{
              t('bootstrap.uiEnhance.historyStorageWarnings', {
                count: summaryCounts.storageWarningRecords,
              })
            }}
          </span>
          <span v-if="previewRecord" class="history-preview-text" :title="previewSummaryTitle">
            <strong>
              {{
                isManualSelection
                  ? t('bootstrap.uiEnhance.historySelectedPreview')
                  : t('bootstrap.uiEnhance.historyLatestPreview')
              }}:
            </strong>
            <span class="history-preview-time">{{ previewRecord.time }}</span>
            · {{ previewRecord.script_name }} · {{ previewRecord.message }}
          </span>
        </div>
        <a-button
          v-if="previewRecord"
          size="small"
          type="primary"
          ghost
          @click="$emit('select-record', previewIndex, previewRecord)"
        >
          {{ t('bootstrap.uiEnhance.historyOpenLog') }}
        </a-button>
      </div>

      <!-- 记录列表 -->
      <HistoryRecordList
        :records="records"
        :selected-index="selectedRecordIndex"
        @select="(index, record) => $emit('select-record', index, record)"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import HistoryRecordList from './HistoryRecordList.vue'
import UserStatisticsCard from './UserStatisticsCard.vue'
import type { PullCountStatistics } from '@/modules/history/history'
import type { HistoryIndexItem, HistoryAggregateError } from '@/api'

const { t } = useI18n()

interface Props {
  hasUserSelected: boolean
  aggregateErrors: HistoryAggregateError[]
  records: HistoryIndexItem[]
  selectedRecordIndex: number
  recruitStatistics: Record<string, number> | null
  dropStatistics: Record<string, Record<string, number>> | null
  matrixStatistics: Record<string, string> | null
  pullCountStatistics: PullCountStatistics | null
}

const props = defineProps<Props>()

const summaryCounts = computed(() => {
  let ok = 0
  let fail = 0
  let storageWarningRecords = 0
  for (const r of props.records) {
    if (r.status === 'success') ok += 1
    else if (r.status === 'error') fail += 1
    if (r.storage_error_count) storageWarningRecords += 1
  }
  const rate = props.records.length ? Math.round((ok / props.records.length) * 100) : 0
  return { ok, fail, storageWarningRecords, rate }
})

const latestIndex = computed(() => {
  if (!props.records.length) return -1
  let bestIdx = 0
  let bestTime = props.records[0]?.time ?? ''
  for (let idx = 1; idx < props.records.length; idx++) {
    const candidateTime = props.records[idx]?.time ?? ''
    if (candidateTime > bestTime) {
      bestTime = candidateTime
      bestIdx = idx
    }
  }
  return bestIdx
})

const isManualSelection = computed(
  () => props.selectedRecordIndex >= 0 && props.selectedRecordIndex < props.records.length
)

const previewIndex = computed(() =>
  isManualSelection.value ? props.selectedRecordIndex : Math.max(0, latestIndex.value)
)

const previewRecord = computed(() => props.records[previewIndex.value] ?? null)

const previewSummaryTitle = computed(() =>
  previewRecord.value
    ? `${previewRecord.value.time} · ${previewRecord.value.script_name} · ${previewRecord.value.message}`
    : ''
)

defineEmits<{
  'select-record': [number, HistoryIndexItem]
}>()
</script>

<style scoped>
.aggregate-warning {
  margin-bottom: 12px;
  flex-shrink: 0;
}

.detail-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.empty-state {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--ant-color-bg-container);
  border-radius: 12px;
  border: 1px solid var(--ant-color-border-secondary);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.04);
  min-height: 300px;
}

.detail-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
}

.history-kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  flex-shrink: 0;
}

.history-kpi-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 14px;
  border-radius: var(--app-radius-card, 12px);
  border: 1px solid var(--app-page-surface-border-color, var(--app-border));
  background: var(--app-appearance-surface-bg, var(--app-surface-panel));
  box-shadow: var(--app-shadow-card);
}

.history-kpi-label {
  font-size: 12px;
  color: var(--ant-color-text-secondary);
}

.history-kpi-value {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--ant-color-text);
}

.history-kpi-value--success {
  color: var(--app-success-text, var(--ant-color-success));
}

.history-kpi-value--error {
  color: var(--app-error-text, var(--ant-color-error));
}

.history-summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 14px;
  border-radius: var(--app-radius-card, 12px);
  border: 1px solid var(--app-page-surface-border-color, var(--app-border));
  background: var(--app-appearance-surface-bg, var(--app-surface-panel));
  box-shadow: var(--app-shadow-card);
  flex-shrink: 0;
}

.history-summary-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.history-preview-text {
  font-size: 12.5px;
  color: var(--ant-color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.history-preview-time {
  font-variant-numeric: tabular-nums;
  color: var(--ant-color-text);
  margin-left: 4px;
}
</style>
