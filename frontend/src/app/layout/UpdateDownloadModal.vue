<template>
  <AppModal
    v-model:open="modalVisible"
    :title="
      upgradePlan
        ? t('bootstrap.comp.upgradeConfirmation')
        : preflightFailed
          ? t('bootstrap.comp.upgradePreflightFailed')
          : t('core.comp.downloadUpdateVersion', { version: latestVersion })
    "
    :footer="upgradePlan && status === 'confirming' ? 'custom' : 'none'"
    :size="upgradePlan ? 'lg' : 'md'"
    :mask-closable="false"
    :submitting="installing"
    :closable="!restartRequired && (status === 'completed' || status === 'failed')"
    :keyboard="!restartRequired && (status === 'completed' || status === 'failed')"
    :z-index="9999"
    class="update-download-modal"
    @cancel="handleModalCancel"
  >
    <div class="download-container">
      <div v-if="status === 'confirming' && upgradePlan">
        <PluginConflictPanel
          :uninstall-choices="upgradePlan.choices"
          :changes="upgradePlan.changes"
        />
      </div>
      <div
        v-if="
          status === 'requesting' ||
          status === 'preparing' ||
          status === 'cancellingPreparation' ||
          status === 'installing'
        "
        class="main-progress"
      >
        <div class="progress-title"><a-spin size="small" />{{ downloadHint }}</div>
        <OperationProgress :title="downloadHint" />
        <div v-if="status === 'preparing'" class="download-actions">
          <a-button danger @click="cancel">{{ t('bootstrap.comp.cancel') }}</a-button>
          <a-button type="primary" ghost @click="background">{{
            t('core.comp.downloadBackground')
          }}</a-button>
        </div>
      </div>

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
        <a-result v-if="restartRequired" status="error" :title="failureReason">
          <template #extra>
            <div class="failed-actions">
              <a-button @click="viewLog">{{ t('bootstrap.launch.viewLog') }}</a-button>
              <a-button type="primary" @click="restart">{{
                t('bootstrap.misc.restartApp')
              }}</a-button>
            </div>
          </template>
        </a-result>
        <template v-else-if="conflictReport">
          <PluginConflictPanel
            :report="conflictReport"
            :changes="
              conflictPreview && 'changes' in conflictPreview ? conflictPreview.changes : undefined
            "
            :busy="previewBusy"
          />

          <div class="failed-actions">
            <a-button @click="reset">{{ t('core.comp.close') }}</a-button>
            <a-button
              v-if="conflictReport.outcome === 'unsolvable'"
              type="primary"
              @click="showPlugins"
              >{{ t('bootstrap.pluginBatch.viewInstalled') }}</a-button
            >
            <a-button
              v-else-if="
                conflictReport.retryable && !(conflictPreview && 'changes' in conflictPreview)
              "
              :disabled="previewBusy"
              type="primary"
              @click="conflictPreview ? retryPreflight() : retry()"
            >
              {{
                t(
                  conflictPreview
                    ? 'bootstrap.pluginConflict.retryOriginalPreview'
                    : 'core.comp.retryDownload'
                )
              }}
            </a-button>
          </div>
        </template>
        <a-result
          v-else
          status="error"
          :title="
            t(
              preflightFailed ? 'bootstrap.comp.upgradePreflightFailed' : 'core.comp.downloadFailed'
            )
          "
          :sub-title="failureReason"
        >
          <template #extra>
            <div class="failed-actions">
              <a-button type="primary" @click="retry">{{
                t(
                  preflightFailed
                    ? 'bootstrap.pluginConflict.retryQuery'
                    : 'core.comp.retryDownload'
                )
              }}</a-button>
              <a-button v-if="!preflightFailed && showBuiltinRetry" @click="retryWithBuiltin">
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
    <template v-if="upgradePlan && status === 'confirming'" #footer>
      <UpgradeActions
        :plan="upgradePlan"
        :version="latestVersion"
        :busy="previewBusy"
        @cancel="cancel"
        @confirm="confirmUpgrade"
      />
    </template>
  </AppModal>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, watch } from 'vue'
import { message } from 'ant-design-vue'
import {
  beginIntentionalBackendRestart,
  endIntentionalBackendRestart,
} from '@/platform/lifecycle/useAppLifecycle'
import AppModal from '@/shared/ui/AppModal.vue'
import OperationProgress from '../../platform/plugins/OperationProgress.vue'
import UpgradeActions from './UpgradeActions.vue'
import PluginConflictPanel from '@/platform/plugins/PluginConflictPanel.vue'
import { useConfirm } from '@/shared/composables/useConfirm'
import { useUpdateDownload } from '@/modules/update/public/useUpdateDownload'

const { t } = useI18n()
const { confirm } = useConfirm()

const {
  status,
  downloadHint,
  preflightFailed,
  restartRequired,
  upgradePlan,
  confirmUpgrade,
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
  retryPreflight,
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
} = useUpdateDownload()

// 后端按计划断开时，不让生命周期协调器抢先执行异常恢复。
watch(status, (current, previous) => {
  if (current === 'installing') beginIntentionalBackendRestart('整包升级交接')
  else if (previous === 'installing' && !restartRequired.value)
    endIntentionalBackendRestart('取消整包升级交接')
})
const restart = () => window.electronAPI.appRestart()
const viewLog = async () => {
  const result = await window.electronAPI.openLogWindow('frontend')
  if (!result.success && result.error) message.error(result.error)
}

// 后端在多次中断后会在失败原因里附上改用内置 (httpx) 的建议,此时给出显式选择按钮
const showBuiltinRetry = computed(() => (failureReason.value ?? '').includes('httpx'))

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

async function showPlugins() {
  const { navigateTo } = await import('@/app/router')
  reset()
  await navigateTo('/plugins')
}
const handleModalCancel = () => {
  if (status.value === 'failed') {
    reset()
  }
}
</script>

<style scoped src="./updateDownloadModal.css"></style>
