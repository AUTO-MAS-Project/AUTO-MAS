<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  AppstoreOutlined,
  CheckCircleFilled,
  ExclamationCircleFilled,
  LoadingOutlined,
  RightOutlined,
} from '@ant-design/icons-vue'
import AppModal from '@/shared/ui/AppModal.vue'
import OperationProgress from '@/core/plugins/OperationProgress.vue'
import { batchFailureReport, failureKind, isPreviewFailure } from '@/core/plugins/pluginFailure'
import { usePluginCenter } from '../usePluginCenter'
import PluginConflictPanel from '@/core/plugins/PluginConflictPanel.vue'
import { useNavigateTo } from '@/core/navigation/navigateTo'
import type { PluginBatchController } from '../usePluginBatch'
import PluginBatchReview from './PluginBatchReview.vue'

const navigateTo = useNavigateTo()

const { batch } = defineProps<{ batch: PluginBatchController }>()
const emit = defineEmits<{ showInstalled: [] }>()
const { t } = useI18n()
const state = batch.state
const { data } = usePluginCenter()
const names = computed(
  () => new Map(data.installed.value.map(row => [row.pluginId ?? '', row.name]))
)
const failedReport = computed(() =>
  state.value.phase === 'failed'
    ? batchFailureReport(state.value.report, state.value.selection)
    : undefined
)
const showMarket = computed(
  () => failedReport.value && failureKind(failedReport.value) === 'missing'
)
function openMarket() {
  batch.edit()
  void navigateTo('/plugins/market')
}
const policy = ref<'wait' | 'stop'>('wait')
const phase = computed(() => state.value.phase)
const editable = computed(() => ['idle', 'cancelled', 'failed'].includes(phase.value))
const reviewing = computed(() => editable.value || phase.value === 'confirm')
const canCancel = computed(() => ['planning', 'applying'].includes(phase.value))
const operation = computed(
  () => state.value.operationId ?? state.value.plan?.operationId ?? state.value.report?.operationId
)
const title = computed(() => {
  if (failedReport.value && isPreviewFailure(failedReport.value))
    return t('bootstrap.failure.previewBlocked')
  if (phase.value === 'failed' && state.value.report) return t('core.plugins.actionFailed')
  if (phase.value === 'cancelled' || phase.value === 'idle') return t('bootstrap.pluginBatch.title')
  return t(`bootstrap.pluginBatch.heading.${phase.value}`)
})
watch(
  () => state.value.plan,
  () => {
    policy.value = 'wait'
  }
)

function showInstalled() {
  batch.edit()
  emit('showInstalled')
}
function openRepair() {
  if (state.value.canEnterRepair)
    void navigateTo('/initialization', { query: { pluginBatchRepair: state.value.operationId } })
  else void window.electronAPI.appRestart()
}
</script>
<template>
  <AppModal
    :open="batch.open.value"
    :icon="AppstoreOutlined"
    :title="title"
    :size="reviewing || phase === 'repair' ? 'lg' : 'md'"
    footer="custom"
    :mask-closable="false"
    :closable="!batch.running.value"
    :keyboard="!batch.running.value"
    @cancel="batch.edit"
  >
    <div class="review" :key="phase">
      <template v-if="reviewing">
        <PluginConflictPanel v-if="failedReport" batch :report="failedReport" :names="names" />
        <div v-else-if="phase === 'failed'" class="warn" role="alert">
          <ExclamationCircleFilled />
          <div>
            <b>{{ state.message || t('core.plugins.actionFailed') }}</b>
            <p>{{ t('bootstrap.failure.otherNext') }}</p>
          </div>
        </div>
        <PluginBatchReview :batch="batch" v-model:policy="policy" />
      </template>
      <div v-else class="feedback" role="status">
        <CheckCircleFilled v-if="phase === 'done'" class="ok" />
        <ExclamationCircleFilled
          v-else-if="phase === 'rolled_back' || phase === 'repair'"
          :class="phase"
        />
        <LoadingOutlined v-else />
        <div v-if="phase === 'done'">
          <b>{{ t('bootstrap.pluginBatch.done') }}</b>
          <p>{{ t('bootstrap.pluginBatch.doneHint') }}</p>
        </div>
        <div v-else-if="phase === 'rolled_back' || phase === 'repair'">
          <b>{{
            t(
              phase === 'repair'
                ? 'bootstrap.pluginBatch.repair'
                : 'bootstrap.pluginBatch.rolledBack'
            )
          }}</b>
          <p v-if="state.message && !state.report">{{ state.message }}</p>
          <p v-if="phase === 'rolled_back'">{{ t('bootstrap.failure.rollbackNext') }}</p>
        </div>
        <div v-else>
          <b v-if="state.message">{{ state.message }}</b>
          <p>{{ t('bootstrap.pluginBatch.keepOpen') }}</p>
        </div>
      </div>
      <div
        v-if="phase === 'planning' || phase === 'applying' || phase === 'handoff'"
        class="batch-progress"
      >
        <OperationProgress :title="state.message || title" :progress="state.transfer?.percent" />
        <div v-if="state.transfer" class="transfer">
          <span>{{ state.transfer.item }}</span>
          <span v-if="state.transfer.source">
            {{
              t('bootstrap.pluginBatch.currentDownloadSource', { source: state.transfer.source })
            }}
          </span>
          <span v-if="state.transfer.bytesPerSecond != null">
            {{ (state.transfer.bytesPerSecond / 1024).toFixed(1) }} KiB/s
          </span>
          <strong v-if="state.transfer.percent != null"
            >{{ Math.round(state.transfer.percent) }}%</strong
          >
        </div>
      </div>
      <ul v-if="state.results?.length" class="results">
        <li v-for="item in state.results" :key="item.name">
          <b>{{ item.name }}</b> · {{ t(`bootstrap.pluginBatch.resultAction.${item.action}`) }} ·
          {{ t(`bootstrap.pluginBatch.resultStatus.${item.status}`) }}
          <span v-if="item.version"> · {{ item.version }}</span>
          <span v-if="item.unloadHook === 'not_mounted'">
            · {{ t('bootstrap.pluginBatch.skippedHook') }}</span
          >
        </li>
      </ul>
      <p v-if="state.cleanupPending">{{ t('bootstrap.pluginBatch.cleanupPending') }}</p>
      <p v-for="(error, index) in state.cleanupErrors" :key="index">{{ error }}</p>
      <PluginConflictPanel v-if="phase === 'repair' && state.report" :report="state.report" />
      <details
        v-if="operation && !failedReport && !(phase === 'repair' && state.report)"
        class="technical"
      >
        <summary><RightOutlined />{{ t('bootstrap.pluginBatch.details') }}</summary>
        <div class="meta">
          <div v-if="operation">{{ t('bootstrap.pluginBatch.operation', { id: operation }) }}</div>
          <div v-if="state.solverSource">
            {{ t('bootstrap.pluginBatch.actualSolverSource', { source: state.solverSource }) }}
          </div>
        </div>
      </details>
    </div>
    <template #footer>
      <a-space wrap>
        <template v-if="editable">
          <a-button @click="batch.edit">{{ t('bootstrap.pluginBatch.continue') }}</a-button>
          <a-button v-if="showMarket" type="primary" @click="openMarket">{{
            t('bootstrap.failure.market')
          }}</a-button>
          <a-button v-else type="primary" :disabled="!batch.count.value" @click="batch.preview()">{{
            t(phase === 'failed' ? 'bootstrap.pluginBatch.retry' : 'bootstrap.pluginBatch.preview')
          }}</a-button>
        </template>
        <template v-else-if="phase === 'confirm'">
          <a-button @click="batch.edit">{{ t('bootstrap.pluginBatch.edit') }}</a-button>
          <a-button
            type="primary"
            :disabled="!state.plan?.changes.lockSha256"
            @click="batch.confirm(policy)"
            >{{ t('bootstrap.pluginBatch.apply') }}</a-button
          >
        </template>
        <template v-else-if="phase === 'done' || phase === 'rolled_back'">
          <a-button @click="batch.edit">{{ t('bootstrap.comp.close') }}</a-button>
          <a-button v-if="phase === 'done'" type="primary" @click="showInstalled">{{
            t('bootstrap.pluginBatch.viewInstalled')
          }}</a-button>
        </template>
        <a-button v-else-if="phase === 'repair'" type="primary" @click="openRepair">{{
          t(state.canEnterRepair ? 'bootstrap.pluginBatch.openRepair' : 'bootstrap.misc.restartApp')
        }}</a-button>
        <a-button v-else-if="canCancel" @click="batch.cancel">{{
          t('bootstrap.pluginBatch.cancel')
        }}</a-button>
      </a-space>
    </template>
  </AppModal>
</template>
<style scoped>
.transfer {
  display: flex;
  gap: 16px;
  justify-content: space-between;
  font-size: 12px;
  color: var(--ant-color-text-secondary);
  margin-top: 8px;
  overflow-wrap: anywhere;
}

.results {
  padding-inline-start: 20px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}
.review {
  color: var(--ant-color-text);
  font-size: 14px;
  line-height: 1.55;
  padding: 4px 0;
  overflow-wrap: anywhere;
}
.review :deep(b) {
  font-weight: 600;
}
.review > .technical,
.review :deep(.dependencies) {
  margin-top: 16px;
  padding-top: 10px;
  border-top: 1px solid var(--ant-color-border-secondary);
}
.review :deep(.dependencies + .technical) {
  margin: 0;
  padding: 0;
  border: 0;
}
.review > .technical > summary,
.review :deep(.dependencies summary) {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  padding: 6px 0;
  font-size: 13px;
  color: var(--ant-color-text-secondary);
}
.review :deep(summary .anticon) {
  font-size: 10px;
}
.review :deep(details[open] summary .anticon) {
  transform: rotate(90deg);
}
.meta {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  padding: 4px 18px;
  user-select: text;
}
.feedback,
.warn {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 16px 0;
}
.feedback > .anticon {
  color: var(--ant-color-primary);
  font-size: 26px;
}
.feedback > .ok {
  color: var(--ant-color-success);
}
.feedback > .rolled_back {
  color: var(--ant-color-warning);
}
.feedback > .repair {
  color: var(--ant-color-error);
}
.warn {
  background: var(--ant-color-warning-bg);
  border-radius: var(--ant-border-radius);
  padding: 12px 16px;
  margin-bottom: 18px;
  align-items: flex-start;
}
.warn > .anticon {
  color: var(--ant-color-warning);
  font-size: 17px;
  margin-top: 2px;
}
p {
  font-size: 13px;
  margin: 3px 0 0;
  color: var(--ant-color-text-secondary);
}
</style>
