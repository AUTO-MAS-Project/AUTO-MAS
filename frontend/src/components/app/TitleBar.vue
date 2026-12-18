<template>
  <div
    class="title-bar"
    :class="{
      'title-bar-dark': isDark,
      'title-bar-macos': isMacOS,
      'title-bar-effects-paused': performanceStore.isBackgrounded,
    }"
  >
    <!-- 左侧：Logo和软件名 -->
    <div class="title-bar-left">
      <div class="logo-section">
        <!-- 新增虚化主题色圆形阴影 -->
        <span class="logo-glow" aria-hidden="true"></span>
        <img src="@/assets/AUTO-MAS.ico" alt="AUTO-MAS" class="title-logo" />
        <span class="title-text">AUTO-MAS</span>
        <span class="version-text">
          {{ version }}
          <span v-if="isBootstrapping" class="startup-status">
            <LoadingOutlined />
            {{ t('bootstrap.comp.backendStarting') }}
          </span>
          <span v-if="downloadHint" class="update-hint clickable" @click="openDownloadModal">
            {{ downloadHint }}
          </span>
          <span
            v-else-if="updateInfo?.if_need_update"
            class="update-hint clickable"
            @click="handleAppUpdateClick"
          >
            {{ t('bootstrap.comp.updateAvailableHint', { version: updateInfo.latest_version }) }}
          </span>
          <span
            v-if="backendUpdateInfo?.if_need_update && isRuntimeDevelopment"
            class="update-hint disabled"
            :title="t('bootstrap.comp.backendUpdateDevUnsupported')"
          >
            {{ t('bootstrap.comp.backendUpdateDevUnsupported') }}
          </span>
          <span
            v-else-if="isRuntimeManaged && runtimeBackendUpdateBlocked"
            class="update-hint clickable"
            :title="runtimeBackendUpdateBlocked.reason"
            @click="handleBlockedBackendUpdateClick"
          >
            {{
              t(
                runtimeBackendUpdateBlocked.requiresFullUpgrade
                  ? 'bootstrap.comp.backendUpdateNeedsFullUpgrade'
                  : 'bootstrap.comp.backendUpdateBlocked'
              )
            }}
          </span>
          <span
            v-else-if="
              isRuntimeManaged &&
              (runtimeBackendUpdateAvailable || backendUpdateInfo?.if_need_update)
            "
            class="update-hint clickable"
            @click="handleBackendUpdateClick"
          >
            {{
              t(
                runtimeBackendUpdateAvailable
                  ? 'bootstrap.comp.backendUpdateReady'
                  : 'bootstrap.comp.backendUpdateAvailableClick'
              )
            }}
          </span>
        </span>
      </div>
    </div>

    <!-- 中间：可拖拽区域 -->
    <div class="title-bar-center drag-region"></div>

    <WindowControls :show-controls="!isMacOS" />

    <!-- Runtime 链路的后端更新进度与失败处置 -->
    <AppModal
      v-model:open="updateModalVisible"
      :title="t('bootstrap.comp.backendUpdateTitle', { version: updateTargetVersion })"
      :width="620"
      footer="none"
      :mask-closable="false"
      :submitting="updateRunning"
      :z-index="9999"
      @cancel="closeUpdateModal"
    >
      <div class="backend-update-body">
        <template v-if="updateRunning">
          <a-progress :percent="updateOverallPercent" :show-info="false" :stroke-width="8" />
          <p class="backend-update-message">
            <LoadingOutlined />
            {{ updateCurrentMessage }}
          </p>
          <div class="backend-update-actions">
            <a-button danger :loading="updateCancelling" @click="cancelUpdate">
              {{ t('bootstrap.comp.backendUpdateCancelAction') }}
            </a-button>
          </div>
        </template>

        <template v-else-if="updateOutcome">
          <a-alert
            :type="updateAlertType"
            :message="updateAlertMessage"
            :description="updateOutcome.error"
            show-icon
          />
          <p v-if="updateOutcome.code" class="backend-update-meta">
            {{ t('bootstrap.comp.backendUpdateErrorCode') }}: {{ updateOutcome.code }}
          </p>
          <p v-if="updateOutcome.logPath" class="backend-update-meta">
            {{ t('bootstrap.comp.backendUpdateLogPath') }}: {{ updateOutcome.logPath }}
          </p>
          <pre v-if="updateOutcome.logs" class="backend-update-logs">{{ updateOutcome.logs }}</pre>
          <p v-if="updateActions.showContactSupport" class="backend-update-meta">
            {{ t('bootstrap.comp.backendUpdateContactSupport') }}
          </p>

          <div class="backend-update-actions">
            <a-button
              v-for="action in updateActions.retryActions"
              :key="action"
              type="primary"
              @click="retryUpdate(action)"
            >
              {{ retryActionLabel(action) }}
            </a-button>
            <a-button
              v-if="updateActions.showRestartBackend"
              type="primary"
              :loading="updateRestartingBackend"
              @click="restartBackendAfterUpdate"
            >
              {{ t('bootstrap.comp.backendUpdateRestartBackend') }}
            </a-button>
            <a-button @click="closeUpdateModal">{{ t('bootstrap.comp.close') }}</a-button>
          </div>
        </template>
      </div>
    </AppModal>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useTheme } from '@/composables/useTheme'
import { usePerformanceStore } from '@/stores/performance'
import {
  updateInfo,
  backendUpdateInfo,
  runtimeBackendUpdateAvailable,
  runtimeBackendUpdateCommitMessage,
  runtimeBackendUpdateConfirmAtStartup,
  runtimeBackendUpdateBlocked,
  checkRuntimeBackendUpdate,
} from '@/composables/useVersionService'
import { useUpdateModal } from '@/composables/useUpdateChecker'
import { useAppInitialization } from '@/composables/useAppInitialization'
import { useUpdateDownload } from '@/composables/useUpdateDownload'
import { useBackendRuntimeUpdate } from '@/composables/useBackendRuntimeUpdate'
import {
  confirmCloseIfRunningTasks,
  hasRunningTasks,
} from '@/composables/useQueueCloseConfirmation'
import { resolveBackendUpdateActions } from '@/utils/backendUpdateActions'
import { LoadingOutlined } from '@ant-design/icons-vue'
import { computed, h, onBeforeUnmount, onMounted } from 'vue'
import AppModal from '@/components/ui/AppModal.vue'
import WindowControls from '@/components/app/TitleBarControls.vue'
import { useConfirm } from '@/composables/useConfirm'

import type { RuntimeUpdateRetryAction } from '@/types/electron'

const { t } = useI18n()
const { confirm } = useConfirm()

const logger = window.electronAPI.getLogger('标题栏')
const isMacOS = window.electronAPI.isMacOS
const { isBootstrapping } = useAppInitialization()
const { showUpdateModal } = useUpdateModal()
let removeTrayActionListener: (() => void) | undefined

const { downloadHint, open: openDownloadModal } = useUpdateDownload()

const {
  ensureLaunchMode,
  isRuntimeManaged,
  isRuntimeDevelopment,
  modalVisible: updateModalVisible,
  running: updateRunning,
  cancelling: updateCancelling,
  restartingBackend: updateRestartingBackend,
  targetVersion: updateTargetVersion,
  currentMessage: updateCurrentMessage,
  overallPercent: updateOverallPercent,
  outcome: updateOutcome,
  start: startRuntimeUpdate,
  retry: retryUpdate,
  cancel: cancelUpdate,
  restartBackend: restartBackendAfterUpdate,
  close: closeUpdateModal,
} = useBackendRuntimeUpdate()

const updateAlertType = computed(() => {
  const result = updateOutcome.value
  if (!result) return 'info'
  if (result.success) return 'success'
  return result.cancelled ? 'warning' : 'error'
})

// 三类失败结局各有各的后果，文案不能共用一句「更新失败」。
const updateAlertMessage = computed(() => {
  const result = updateOutcome.value
  if (!result) return ''
  if (result.success) return t('bootstrap.comp.backendUpdateSucceeded')
  if (result.cancelled) return t('bootstrap.comp.backendUpdateCancelled')
  if (result.unsupported) return t('bootstrap.comp.backendUpdateUnsupportedMode')

  if (result.phase === 'shutdown') return t('bootstrap.comp.backendUpdateFailedShutdown')
  if (result.phase === 'restart') return t('bootstrap.comp.backendUpdateFailedRestart')
  return t('bootstrap.comp.backendUpdateFailedBootstrap')
})

// 不可重试（retryable=false / INTERNAL_ERROR / contact-support）时一个重试按钮都不给。
const updateActions = computed(() => resolveBackendUpdateActions(updateOutcome.value))

// 常量数组要放进 computed，否则切换语言后按钮文案不跟着变。
const retryActionLabels = computed<Record<RuntimeUpdateRetryAction, string>>(() => ({
  bootstrap: t('bootstrap.comp.backendUpdateRetryBootstrap'),
  'workspace-sync': t('bootstrap.comp.backendUpdateRetryWorkspaceSync'),
  'dependencies-sync': t('bootstrap.comp.backendUpdateRetryDependenciesSync'),
  'dependencies-rebuild': t('bootstrap.comp.backendUpdateRetryDependenciesRebuild'),
  repair: t('bootstrap.comp.backendUpdateRetryRepair'),
}))

const retryActionLabel = (action: RuntimeUpdateRetryAction): string =>
  retryActionLabels.value[action]

const { isDark } = useTheme()
const performanceStore = usePerformanceStore()

// 使用 import.meta.env 或直接定义版本号，确保打包后可用
const version = computed(
  () => import.meta.env.VITE_APP_VERSION || t('bootstrap.comp.versionUnavailable')
)

// 处理版本更新点击
const handleAppUpdateClick = () => {
  if (!updateInfo.value?.if_need_update) return

  showUpdateModal(updateInfo.value.update_info || {}, updateInfo.value.latest_version || '')
}

/**
 * Runtime 链路的目标版本。
 *
 * `/api/update/check` 返回的 `latest_version` 就是发布标签；还没查到时退回应用自身版本，
 * 主进程会再做一次规范化与合法性校验。
 */
const resolveRuntimeUpdateVersion = (): string => updateInfo.value?.latest_version || version.value

// 同 SDK 热更被拒绝：说明原因。SDK 变化只能整包升级，不能退回旧的后端更新入口。
const handleBlockedBackendUpdateClick = () => {
  const blocked = runtimeBackendUpdateBlocked.value
  if (!blocked) return
  const fullUpgrade = blocked.requiresFullUpgrade && !!updateInfo.value?.if_need_update
  void confirm({
    title: t(
      blocked.requiresFullUpgrade
        ? 'bootstrap.comp.backendUpdateNeedsFullUpgrade'
        : 'bootstrap.comp.backendUpdateBlocked'
    ),
    description: blocked.reason,
    okText: fullUpgrade
      ? t('bootstrap.comp.updateAvailableHint', { version: updateInfo.value?.latest_version })
      : t('bootstrap.comp.backendUpdateCheckAgain'),
    cancelText: t('bootstrap.comp.cancel'),
    onOk: async () => {
      if (fullUpgrade) handleAppUpdateClick()
      else await checkRuntimeBackendUpdate()
    },
  })
}

// 处理后端更新点击
const handleBackendUpdateClick = () => {
  const readyConfirm = () =>
    runtimeBackendUpdateConfirmAtStartup.value
      ? [
          h('p', t('bootstrap.comp.backendUpdateReadyConfirm')),
          h('p', t('bootstrap.comp.backendUpdateConfirmAtStartupNote')),
        ]
      : [h('p', t('bootstrap.comp.backendUpdateReadyConfirm'))]
  void confirm({
    title: t('bootstrap.comp.restartBackendUpdate'),
    description:
      runtimeBackendUpdateAvailable.value && runtimeBackendUpdateCommitMessage.value
        ? h('div', [
            ...readyConfirm(),
            h('strong', t('bootstrap.comp.backendUpdateLatestCommit')),
            h(
              'div',
              {
                style: {
                  whiteSpace: 'pre-wrap',
                  overflowWrap: 'anywhere',
                  maxHeight: '200px',
                  overflowY: 'auto',
                },
              },
              runtimeBackendUpdateCommitMessage.value
            ),
          ])
        : runtimeBackendUpdateAvailable.value
          ? h('div', readyConfirm())
          : t('bootstrap.comp.backendAboutUpdateWhich'),
    okText: t('bootstrap.comp.confirm'),
    cancelText: t('bootstrap.comp.cancel'),
    onOk: async () => {
      // 同一 release 分支有新 Commit 时，重启应用让启动 bootstrap 在停机窗口完成同步。
      if (isRuntimeManaged.value && runtimeBackendUpdateAvailable.value) {
        await window.electronAPI.appRestart()
        return
      }
      // 跨版本更新仍走完整的 Runtime 更新编排。
      if (isRuntimeManaged.value) {
        await startRuntimeUpdate(resolveRuntimeUpdateVersion())
        return
      }
    },
  })
}

// 先由主进程隐藏窗口，再让生命周期协调器在后台执行关闭流程
const doCloseWindow = async () => {
  try {
    logger.info('开始关闭应用...')
    await window.electronAPI?.windowClose()
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`关闭应用失败: ${errorMsg}`)
  }
}

// 托盘触发退出：按任务运行状态确认。
const handleTrayQuit = () => {
  if (hasRunningTasks()) {
    // 窗口可能隐藏在托盘，先恢复窗口确保确认窗可见
    window.electronAPI?.windowFocus?.()
  }
  void confirmCloseIfRunningTasks().then(confirmed => {
    if (confirmed) return doCloseWindow()
  })
}

// 退出需要标题栏的确认流程；任务启动由应用作用域接收。
const handleTrayActionRequest = (request: {
  action: 'quit' | 'startTask'
  taskId?: string
  label?: string
}) => {
  if (request.action === 'quit') {
    handleTrayQuit()
  }
}

onMounted(async () => {
  // 监听托盘退出请求
  removeTrayActionListener = window.electronAPI?.onTrayActionRequest?.(handleTrayActionRequest)

  // 后端更新入口按启动链路分流，模式一个生命周期只查一次
  await ensureLaunchMode()
})

onBeforeUnmount(() => {
  removeTrayActionListener?.()
  removeTrayActionListener = undefined
})
</script>

<style scoped>
.title-bar {
  height: 32px;
  background: var(--app-appearance-elevated-surface-bg, var(--ant-color-bg-elevated));
  border-bottom: 1px solid var(--ant-color-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  user-select: none;
  position: relative;
  z-index: 1000;
  overflow: hidden;
  /* 新增：裁剪超出顶栏的发光 */
  /* 与 antd 组件同一字体栈；否则继承 reset.css 的 sans-serif，Windows 上落到 Arial，连字符偏低 */
  font-family:
    -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, 'Noto Sans',
    sans-serif, 'Apple Color Emoji', 'Segoe UI Emoji', 'Segoe UI Symbol', 'Noto Color Emoji';
}

.title-bar-dark {
  background: var(--app-appearance-elevated-surface-bg, var(--ant-color-bg-elevated));
  border-bottom: 1px solid var(--ant-color-border);
}

.title-bar-left {
  display: flex;
  align-items: center;
  padding-left: 12px;
  min-width: 64px;
  height: 100%;
  -webkit-app-region: drag;
}

.title-bar-macos .title-bar-left {
  padding-left: 80px;
}

.logo-section {
  display: flex;
  align-items: center;
  gap: 8px;
  position: relative;
  /* 使阴影绝对定位基准 */
}

/* 新增：主题色虚化圆形阴影 */
.logo-glow {
  position: absolute;
  left: 55px;
  /* 调整：更贴近图标 */
  top: 50%;
  transform: translate(-50%, -50%);
  width: 200px;
  /* 缩小尺寸以适配 32px 高度 */
  height: 100px;
  pointer-events: none;
  border-radius: 50%;
  background: radial-gradient(circle at 50% 50%, var(--ant-color-primary) 0%, rgba(0, 0, 0, 0) 70%);
  filter: blur(24px);
  /* 降低模糊避免越界过多 */
  opacity: 0.4;
  z-index: 0;
}

.title-bar-dark .logo-glow {
  opacity: 0.7;
  filter: blur(24px);
}

.title-logo {
  width: 20px;
  height: 20px;
  position: relative;
  z-index: 1;
  /* 确保在阴影上方 */
}

/* 文字盒裁到大写字母顶端到基线，flex 居中时 logo 两侧尖角对准字的中线 */
.title-text,
.version-text {
  text-box: trim-both cap alphabetic;
}

.title-text {
  font-size: 13px;
  font-weight: 600;
  color: var(--ant-color-text);
  position: relative;
  z-index: 1;
}

.version-text {
  font-size: 13px;
  font-weight: 400;
  opacity: 0.8;
  position: relative;
  z-index: 1;
  margin-left: 4px;
}

.title-bar-dark .title-text {
  color: var(--ant-color-text);
}

/* 保持行内排版：inline-flex 会以图标基线对齐，文字比版本号高出一截；图标与文字间距由模板空白提供 */
.startup-status {
  margin-left: 8px;
  color: var(--ant-color-primary);
}

.title-bar-dark .version-text {
  color: var(--ant-color-text);
}

.title-bar-center {
  flex: 1;
  height: 100%;
}

.drag-region {
  -webkit-app-region: drag;
}

.backend-update-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.backend-update-message {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--ant-color-text-secondary);
}

.backend-update-meta {
  margin: 0;
  font-size: 12px;
  word-break: break-all;
  color: var(--ant-color-text-secondary);
}

.backend-update-logs {
  max-height: 220px;
  margin: 0;
  padding: 8px;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-all;
  background: var(--ant-color-fill-quaternary);
  border-radius: 6px;
}

.backend-update-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
}
</style>

<style scoped src="./titleBarUpdateHint.css"></style>
