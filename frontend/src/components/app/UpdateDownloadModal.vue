<template>
  <AppModal
    v-model:open="modalVisible"
    :title="
      preparation || status === 'confirmed'
        ? downloadHint
        : review || status === 'prechecking' || conflictReport
          ? t('bootstrap.upgrade.title')
          : t('core.comp.downloadUpdateVersion', { version: latestVersion })
    "
    footer="none"
    :mask-closable="false"
    :submitting="installing"
    :closable="status === 'completed' || status === 'failed'"
    :keyboard="status === 'completed' || status === 'failed'"
    :z-index="9999"
    class="update-download-modal"
    @cancel="handleModalCancel"
  >
    <div class="download-container">
      <div v-if="status === 'prechecking'" class="download-progress-section" role="status">
        <a-spin />
        <p>{{ t('bootstrap.upgrade.checking') }}</p>
        <a-button :loading="previewBusy" @click="cancel">{{
          t('bootstrap.upgrade.cancel')
        }}</a-button>
      </div>
      <UpgradeReviewPanel
        v-if="review && (status === 'awaiting_confirmation' || status === 'confirmed')"
        :key="review.revision"
        :review="review"
        :busy="previewBusy"
        @confirm="confirmUpgrade"
        @undo="declineUpgrade"
        @recalculate="previewUninstalls([])"
      >
        <template v-if="preparation">
          <div v-if="preparation.phase === 'preparing'" class="preparation">
            <div>
              {{
                preparation.drained
                  ? t('bootstrap.upgrade.drained')
                  : preparation.stopping
                    ? t('bootstrap.upgrade.stopping')
                    : t('bootstrap.upgrade.wait')
              }}
            </div>
            <div>
              {{
                preparation.environmentReady
                  ? t('bootstrap.upgrade.environmentReady')
                  : t('bootstrap.upgrade.environment')
              }}
            </div>
            <div v-if="preparation.download === 'verified'">
              {{ t('bootstrap.upgrade.packageReady') }}
            </div>
            <div v-else-if="preparation.download === 'switchingSource'">
              {{ t('core.comp.switchingDownloadSource') }}
            </div>
            <template v-else>
              <div>
                {{ t('core.comp.downloadingFrom', { source: sourceLabel }) }} ·
                {{ formatBytes(downloadedSize) }} / {{ formatBytes(fileSize) }} ·
                {{ formatSpeed(speed) }}
              </div>
              <a-progress :percent="Math.floor(progressPercent)" :show-info="fileSize > 0" />
            </template>
          </div>
          <div v-if="preparation.phase !== 'launching'" class="upgrade-actions">
            <a-button :loading="preparation.phase === 'resuming'" @click="cancel">{{
              t('bootstrap.upgrade.undo')
            }}</a-button>
            <a-button
              v-if="
                preparation.download === 'downloading' &&
                source === 'GitHub' &&
                preparation.phase === 'preparing'
              "
              @click="switchToCnb"
              >{{ t('bootstrap.misc.switchCnbSource') }}</a-button
            >
            <a-button
              v-if="
                preparation.phase === 'preparing' && !preparation.stopping && !preparation.drained
              "
              danger
              @click="confirmStop"
              >{{ t('bootstrap.upgrade.stop') }}</a-button
            >
            <a-button v-if="preparation.phase === 'preparing'" @click="background">{{
              t('core.comp.close')
            }}</a-button>
          </div>
        </template>
      </UpgradeReviewPanel>
      <!-- 下载进度区域 -->
      <div
        v-if="status === 'downloading' || status === 'cancelling' || status === 'switchingSource'"
        class="download-progress-section"
      >
        <div class="main-progress">
          <div class="progress-header">
            <div class="progress-title">
              <a-spin :spinning="true" size="small" />
              <span class="download-title">
                {{
                  status === 'switchingSource'
                    ? t('core.comp.switchingDownloadSource')
                    : t('core.comp.downloadProgress')
                }}
              </span>
            </div>
            <div
              class="progress-percent"
              :class="{
                'animate-pulse': progressPercent > 0 && progressPercent < 100,
              }"
            >
              {{ progressPercent.toFixed(1) }}%
            </div>
          </div>

          <a-progress
            :percent="progressPercent"
            :show-info="false"
            stroke-color="var(--ant-color-primary)"
            trail-color="var(--ant-color-fill-secondary)"
            :stroke-width="8"
            class="progress-bar"
          />

          <div v-if="sourceLabel" class="download-source">
            {{ t('core.comp.downloadingFrom', { source: sourceLabel }) }}
          </div>

          <div class="progress-info-row">
            <div class="left-info">
              <span class="file-progress"
                >{{ formatBytes(downloadedSize) }} / {{ formatBytes(fileSize) }}</span
              >
              <span class="download-speed">{{ formatSpeed(speed) }}</span>
            </div>
            <div v-if="estimatedTimeRemaining" class="right-info">
              <span class="eta-label">{{ t('core.comp.estimatedTimeLeft') }}</span>
              <span class="eta-value">{{ estimatedTimeRemaining }}</span>
            </div>
          </div>

          <div class="download-actions">
            <a-button danger :loading="status === 'cancelling'" @click="confirmCancel">
              {{ t('core.comp.cancelDownload') }}
            </a-button>
            <a-button type="primary" ghost @click="background">{{
              t('core.comp.downloadBackground')
            }}</a-button>
          </div>
        </div>
      </div>

      <!-- 下载失败区域 -->
      <div v-if="status === 'failed'" class="download-failed-section">
        <template v-if="conflictReport">
          <PluginConflictPanel
            :report="conflictReport"
            :uninstall-choices="conflictPreview?.choices"
            :changes="
              conflictPreview && 'changes' in conflictPreview ? conflictPreview.changes : undefined
            "
            :request-preview="conflictPreview ? previewUninstalls : undefined"
            :busy="previewBusy"
            allow-cleared-selection
          />
          <div class="failed-actions">
            <a-button @click="reset">{{ t('core.comp.close') }}</a-button>
            <a-button
              v-if="
                !conflictPreview &&
                conflictReport.retryable &&
                conflictReport.message.includes('httpx')
              "
              @click="retryWithBuiltin"
              >{{ t('core.comp.retryWithBuiltin') }}</a-button
            >
            <a-button
              v-if="conflictReport.retryable && !(conflictPreview && 'changes' in conflictPreview)"
              :disabled="previewBusy"
              type="primary"
              @click="conflictPreview ? previewUninstalls() : retry()"
            >
              {{
                t(
                  conflictPreview
                    ? 'bootstrap.pluginConflict.retryOriginalPreview'
                    : 'bootstrap.upgrade.retry'
                )
              }}
            </a-button>
          </div>
        </template>
        <a-result
          v-else
          status="error"
          :title="t('core.comp.downloadFailed')"
          :sub-title="failureReason"
        >
          <template #extra>
            <div class="failed-actions">
              <a-button type="primary" @click="retry">{{ t('core.comp.retryDownload') }}</a-button>
              <a-button v-if="showBuiltinRetry" @click="retryWithBuiltin">
                {{ t('core.comp.retryWithBuiltin') }}
              </a-button>
              <a-button @click="reset">{{ t('core.comp.close') }}</a-button>
            </div>
          </template>
        </a-result>
      </div>

      <!-- 下载成功区域 -->
      <div v-if="status === 'completed'" class="download-success-section">
        <a-result
          status="success"
          :title="t('core.comp.downloadFinished')"
          :sub-title="t('core.comp.updateHasFinishedDownloading')"
        >
          <template #extra>
            <div class="success-actions">
              <a-button type="primary" :loading="installing" @click="install">{{
                t('core.comp.installNow')
              }}</a-button>
              <a-button :disabled="installing" @click="installLater">{{
                t('core.comp.installLater')
              }}</a-button>
            </div>
          </template>
        </a-result>
      </div>
    </div>
  </AppModal>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed } from 'vue'
import AppModal from '@/components/ui/AppModal.vue'
import PluginConflictPanel from '@/components/app/PluginConflictPanel.vue'
import UpgradeReviewPanel from './UpgradeReviewPanel.vue'
import { useConfirm } from '@/composables/useConfirm'
import { useUpdateDownload } from '@/composables/useUpdateDownload'

const { t } = useI18n()
const { confirm } = useConfirm()

const {
  status,
  modalVisible,
  installing,
  sourceLabel,
  downloadedSize,
  fileSize,
  speed,
  progressPercent,
  estimatedTimeRemaining,
  failureReason,
  conflictReport,
  conflictPreview,
  previewBusy,
  review,
  preparation,
  source,
  downloadHint,
  switchToCnb,
  stopTasks,
  confirmUpgrade,
  previewUninstalls,
  latestVersion,
  formatBytes,
  formatSpeed,
  cancel,
  background,
  retry,
  retryWithBuiltin,
  reset,
  install,
  installLater,
  declineUpgrade,
} = useUpdateDownload()

// 后端在多次中断后会在失败原因里附上改用内置 (httpx) 的建议,此时给出显式选择按钮
const showBuiltinRetry = computed(() => (failureReason.value ?? '').includes('httpx'))

const confirmStop = () =>
  void confirm({
    tone: 'danger',
    title: t('bootstrap.upgrade.stop'),
    description: t('bootstrap.upgrade.stopNotice'),
    okText: t('bootstrap.upgrade.stop'),
    cancelText: t('bootstrap.upgrade.wait'),
    zIndex: 10001,
    onOk: stopTasks,
  })

const confirmCancel = () => {
  void confirm({
    tone: 'danger',
    title: t('core.comp.cancelUpdateDownload'),
    description: t('core.comp.cancellingDeletesUnfinishedDownload'),
    okText: t('core.comp.confirmCancellation'),
    cancelText: t('core.comp.continueDownload'),
    zIndex: 10001,
    onOk: cancel,
  })
}

const handleModalCancel = () => {
  if (status.value === 'failed') {
    reset()
  }
}
</script>

<style scoped>
.preparation {
  display: grid;
  gap: 6px;
}
.upgrade-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}
.update-download-modal :deep(.ant-modal-header) {
  border-bottom: 1px solid var(--ant-color-border-secondary);
  padding: 20px 24px 16px;
}

.update-download-modal :deep(.ant-modal-title) {
  font-size: 18px;
  font-weight: 600;
  color: var(--ant-color-text);
}

.update-download-modal :deep(.ant-modal-body) {
  padding: 16px 24px;
  background: var(--ant-color-bg-container);
}

.update-download-modal :deep(.ant-modal-content) {
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 6px 30px rgba(0, 0, 0, 0.12);
}

.download-container {
  display: flex;
  flex-direction: column;
}

.download-progress-section {
  padding: 0;
}

.main-progress {
  padding: 12px 0;
}

.progress-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.progress-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.download-title {
  font-size: 16px;
  font-weight: 500;
  color: var(--ant-color-text);
}

.progress-percent {
  font-size: 24px;
  font-weight: 700;
  color: var(--ant-color-primary);
  transform-origin: right center;
  font-family:
    'SF Pro Display',
    -apple-system,
    BlinkMacSystemFont,
    'Segoe UI',
    'Roboto',
    sans-serif;
}

.progress-bar {
  margin-inline-end: 0;
  margin-bottom: 6px;
}

.progress-bar :deep(.ant-progress-bg) {
  border-radius: 4px;
  background: linear-gradient(90deg, var(--ant-color-primary), var(--ant-color-primary-active));
  box-shadow: 0 1px 4px rgba(22, 119, 255, 0.15);
}

.progress-bar :deep(.ant-progress-outer) {
  border-radius: 4px;
}

.download-source {
  font-size: 13px;
  color: var(--ant-color-text-secondary);
  margin-bottom: 8px;
}

.progress-info-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 14px;
  line-height: 1.4;
  margin-top: 2px;
}

.left-info {
  display: flex;
  align-items: center;
  gap: 16px;
}

.file-progress {
  color: var(--ant-color-text);
  font-weight: 500;
  font-family: 'SF Mono', 'Monaco', 'Consolas', monospace;
}

.download-speed {
  color: var(--ant-color-success);
  font-weight: 600;
  font-family: 'SF Mono', 'Monaco', 'Consolas', monospace;
  padding: 2px 8px;
  background: var(--ant-color-success-bg);
  border-radius: 4px;
  border: 1px solid var(--ant-color-success-border);
  font-size: 13px;
}

.right-info {
  display: flex;
  align-items: center;
  gap: 6px;
}

.eta-label {
  color: var(--ant-color-text-tertiary);
  font-size: 13px;
}

.eta-value {
  color: var(--ant-color-warning);
  font-weight: 600;
  font-family: 'SF Mono', 'Monaco', 'Consolas', monospace;
  padding: 2px 8px;
  background: var(--ant-color-warning-bg);
  border-radius: 4px;
  border: 1px solid var(--ant-color-warning-border);
  font-size: 13px;
}

.download-actions {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--ant-color-border-secondary);
}

.animate-pulse {
  animation: pulse 2s ease-in-out infinite;
}

@keyframes pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }

  50% {
    opacity: 0.8;
    transform: scale(1.05);
  }
}

.download-failed-section,
.download-success-section {
  text-align: center;
  padding: 20px 0;
}

.download-failed-section :deep(.ant-result-title) {
  color: var(--ant-color-error) !important;
  font-size: 20px;
  margin-bottom: 8px;
}

.download-success-section :deep(.ant-result-title) {
  color: var(--ant-color-success) !important;
  font-size: 20px;
  margin-bottom: 8px;
}

.failed-actions,
.success-actions {
  display: flex;
  justify-content: center;
  gap: 16px;
  margin-top: 24px;
}

.failed-actions .ant-btn,
.success-actions .ant-btn {
  min-width: 120px;
  height: 40px;
  border-radius: 8px;
  font-weight: 500;
}
</style>
