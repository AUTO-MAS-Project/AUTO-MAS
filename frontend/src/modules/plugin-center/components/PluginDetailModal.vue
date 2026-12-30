<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { DeleteOutlined, RightOutlined, SettingOutlined } from '@ant-design/icons-vue'
import { AppModal } from '@/shared/ui'
import PluginAvatar from './PluginAvatar.vue'
import PluginDetailFields from './PluginDetailFields.vue'
import PluginOriginTag from './PluginOriginTag.vue'
import PluginReleaseNotes from './PluginReleaseNotes.vue'
import PluginStatusTag from './PluginStatusTag.vue'
import MarketInstallStatus from '../market/MarketInstallStatus.vue'
import {
  actionEditable,
  actionVisible,
  isInstallPhaseActive,
  joinSegments,
  showPluginSettingsEntry,
  updateActionLabel,
  type InstalledPluginView,
  type LifecycleAction,
  type MarketEntryView,
  type PluginView,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

/**
 * 统一的插件详情居中弹窗：已安装、市场、更新页共用。
 * 若从市场点开已安装条目，自动关联已安装视图以提供状态开关、设置与卸载入口。
 */
const props = defineProps<{ view: PluginView | null }>()
const emit = defineEmits<{
  close: []
  lifecycle: [view: InstalledPluginView, action: LifecycleAction]
  install: [entry: MarketEntryView]
}>()

const { t } = useI18n()
const router = useRouter()
const { data, installation, lock } = usePluginCenter()

// 关闭动画期间保留最后一次的内容，避免弹窗还没淡出就整块空白。
const lastView = ref<PluginView | null>(null)
watch(
  () => props.view,
  value => {
    if (value) lastView.value = value
  },
  { immediate: true }
)
const shownView = computed<PluginView | null>(() => props.view ?? lastView.value)
const modalOpen = computed({
  get: () => props.view !== null,
  set: value => {
    if (!value) emit('close')
  },
})

const diagnosticsOpen = ref(false)
watch(
  () => props.view?.uid,
  () => {
    diagnosticsOpen.value = false
  }
)

const installedView = computed<InstalledPluginView | null>(() => {
  const view = shownView.value
  if (!view) return null
  if (view.kind === 'installed') return view
  if (!view.installed || !view.pluginId) return null
  return (
    data.installed.value.find(
      item => item.pluginId === view.pluginId && item.drift !== 'package_removed'
    ) ?? null
  )
})

const marketEntry = computed<MarketEntryView | null>(() => {
  const view = shownView.value
  if (!view) return null
  if (view.kind === 'market') return view
  return view.upgrade
})

const busy = computed(() => lock.busy.value)
const runningAction = computed(() =>
  installedView.value && lock.current.value?.uid === installedView.value.uid
    ? lock.current.value.action
    : null
)
const installTask = computed(() =>
  marketEntry.value ? installation.taskOf(marketEntry.value.uid) : null
)
/** 已成功或已取消的旧任务不再占用详情里的进度卡片（否则只剩一个蓝色空框）。 */
const detailInstallTask = computed(() => {
  const task = installTask.value
  if (!task || task.phase === 'succeeded' || task.phase === 'cancelled') return null
  return task
})
const installing = computed(() => isInstallPhaseActive(installTask.value?.phase))
const cancelable = computed(
  () =>
    installTask.value?.phase === 'running' ||
    (installTask.value?.phase === 'queued' && installTask.value.batch !== true)
)

const showSettings = computed(() =>
  installedView.value
    ? showPluginSettingsEntry(installedView.value, data.settingsVisibility(installedView.value))
    : false
)

const canUninstall = computed(
  () =>
    installedView.value !== null &&
    !installedView.value.core &&
    actionVisible(installedView.value, 'uninstall')
)
const uninstallEditable = computed(
  () => installedView.value !== null && actionEditable(installedView.value, 'uninstall')
)

const canUpgrade = computed(
  () =>
    marketEntry.value !== null &&
    marketEntry.value.updateAvailable &&
    actionVisible(marketEntry.value, 'install')
)
const canInstall = computed(
  () =>
    marketEntry.value !== null &&
    !marketEntry.value.installed &&
    actionVisible(marketEntry.value, 'install')
)
const upgradeLabel = computed(() => {
  const label = updateActionLabel(marketEntry.value?.version ?? null)
  return t(label.key, label.params)
})

const subtitle = computed(() => {
  const view = shownView.value
  if (!view) return ''
  return joinSegments([view.author, view.packageName])
})

const releaseNotes = computed(() => {
  const view = shownView.value
  if (!view) return []
  if (view.kind === 'market') return view.updateAvailable ? view.updateNotes : view.releaseNotes
  return view.upgrade?.updateNotes.length ? view.upgrade.updateNotes : view.releaseNotes
})
const isUpgradeNotes = computed(() =>
  shownView.value?.kind === 'market'
    ? shownView.value.updateAvailable
    : shownView.value?.upgrade !== null
)

const diagnosticsText = computed(() =>
  installedView.value
    ? installedView.value.diagnostics.map(item => `${t(item.labelKey)}  ${item.value}`).join('\n')
    : ''
)

const openSettings = () => {
  if (!installedView.value) return
  emit('close')
  void router.push({ name: 'PluginSettings', params: { pluginId: installedView.value.uid } })
}

const handleUninstall = () => {
  if (!installedView.value || !uninstallEditable.value || busy.value) return
  emit('lifecycle', installedView.value, 'uninstall')
}

const handleInstall = () => {
  if (
    !marketEntry.value ||
    installation.installBlocked.value ||
    !actionEditable(marketEntry.value, 'install')
  )
    return
  emit('install', marketEntry.value)
}

const handleCancel = () => {
  if (!marketEntry.value) return
  void installation.cancel(marketEntry.value.uid)
}
</script>

<template>
  <AppModal
    v-model:open="modalOpen"
    :width="760"
    :title="shownView?.name ?? t('core.plugins.details')"
    footer="custom"
    wrap-class-name="plugin-detail-modal-wrap"
  >
    <template #header>
      <div v-if="shownView" class="detail-modal-hero">
        <div class="detail-modal-avatar">
          <PluginAvatar :icon="shownView.icon" :size="52" />
        </div>
        <div class="detail-modal-hero-info">
          <span class="detail-modal-eyebrow">{{ t('core.plugins.details') }}</span>
          <div class="detail-modal-title-row">
            <h3 class="detail-modal-name">{{ shownView.name }}</h3>
            <PluginOriginTag
              :official="shownView.official"
              :local="installedView ? installedView.local && !installedView.core : false"
            />
            <span v-if="shownView.version" class="detail-modal-version"
              >v{{ shownView.version }}</span
            >
          </div>
          <div v-if="subtitle" class="detail-modal-subtitle" :title="subtitle">
            {{ subtitle }}
          </div>
        </div>
      </div>
    </template>

    <div v-if="shownView" class="detail-modal-body">
      <div v-if="installedView" class="detail-status-card">
        <div class="detail-status-left">
          <PluginStatusTag :status="installedView.status" />
          <span v-if="installedView.core" class="detail-core-hint">{{
            t('core.plugins.coreLocked')
          }}</span>
        </div>
        <div v-if="showSettings" class="detail-status-right">
          <a-button class="detail-settings-btn" @click="openSettings">
            <template #icon><SettingOutlined /></template>
            {{ t('core.plugins.settings') }}
          </a-button>
        </div>
      </div>

      <a-alert v-if="installedView?.error" type="error" show-icon :message="installedView.error" />

      <div v-if="detailInstallTask" class="detail-progress-card">
        <MarketInstallStatus :task="detailInstallTask" />
      </div>

      <div class="detail-info-card">
        <PluginDetailFields :view="shownView" :min-column-width="200">
          <PluginReleaseNotes
            :key="shownView.uid"
            :notes="releaseNotes"
            :upgrade="isUpgradeNotes"
          />

          <div v-if="installedView?.diagnostics.length" class="detail-diagnostics">
            <a-button
              type="text"
              size="small"
              class="detail-diagnostics-toggle"
              :aria-expanded="diagnosticsOpen"
              @click="diagnosticsOpen = !diagnosticsOpen"
            >
              <template #icon>
                <RightOutlined
                  class="detail-diagnostics-chevron"
                  :class="{ 'is-open': diagnosticsOpen }"
                />
              </template>
              {{ t('core.plugins.diagnostics') }}
            </a-button>
            <a-typography-paragraph
              v-if="diagnosticsOpen"
              class="detail-diagnostics-text"
              :copyable="{ text: diagnosticsText }"
              >{{ diagnosticsText }}</a-typography-paragraph
            >
          </div>
        </PluginDetailFields>
      </div>
    </div>

    <template v-if="shownView" #footer>
      <div class="detail-modal-footer">
        <div class="detail-modal-footer-left">
          <a-button
            v-if="canUninstall"
            danger
            type="text"
            class="detail-uninstall-btn"
            :loading="runningAction === 'uninstall'"
            :disabled="busy || !uninstallEditable"
            @click="handleUninstall"
          >
            <template #icon><DeleteOutlined /></template>
            {{ t('core.plugins.uninstall') }}
          </a-button>
        </div>

        <div class="detail-modal-footer-right">
          <a-button
            v-if="cancelable"
            danger
            :loading="installTask?.cancelling === true"
            :disabled="installTask?.cancelling === true"
            @click="handleCancel"
            >{{ t('core.common.cancel') }}</a-button
          >
          <a-button
            v-else-if="canUpgrade"
            type="primary"
            :loading="installing"
            :disabled="
              installation.installBlocked.value || !actionEditable(marketEntry!, 'install')
            "
            @click="handleInstall"
            >{{ upgradeLabel }}</a-button
          >
          <a-button
            v-else-if="canInstall"
            type="primary"
            :loading="installing"
            :disabled="
              installation.installBlocked.value || !actionEditable(marketEntry!, 'install')
            "
            @click="handleInstall"
            >{{ t('core.plugins.install') }}</a-button
          >
          <a-button v-else @click="emit('close')">{{ t('core.common.close') }}</a-button>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
:global(.plugin-detail-modal-wrap .ant-modal-mask) {
  background: rgba(15, 23, 42, 0.3);
  backdrop-filter: blur(2px);
}

:global(.plugin-detail-modal-wrap .ant-modal-content) {
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 20px;
  background: var(--ant-color-bg-container);
  box-shadow:
    var(--elevation-3),
    0 24px 64px -20px rgba(15, 23, 42, 0.28);
}

:global(.plugin-detail-modal-wrap .ant-modal-header) {
  margin: 0;
  padding: 22px 64px 18px 24px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
  background:
    radial-gradient(
      120% 180% at 0% 0%,
      color-mix(in srgb, var(--ant-color-primary-bg) 95%, transparent) 0%,
      transparent 62%
    ),
    var(--ant-color-bg-container);
}

:global(.plugin-detail-modal-wrap .ant-modal-title) {
  color: inherit;
  font-size: inherit;
  font-weight: inherit;
}

:global(.plugin-detail-modal-wrap .ant-modal-body) {
  padding: 20px 24px 22px;
}

:global(.plugin-detail-modal-wrap .ant-modal-footer) {
  margin: 0;
  padding: 14px 24px;
  border-top: 1px solid var(--ant-color-border-secondary);
  background: var(--ant-color-fill-quaternary);
}

:global(.plugin-detail-modal-wrap .ant-modal-close) {
  top: 10px;
  right: 10px;
  display: inline-flex;
  width: 44px;
  height: 44px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  color: var(--ant-color-text-secondary);
  transition:
    background-color var(--duration-micro) var(--ease-move),
    color var(--duration-micro) var(--ease-move);
}

:global(.plugin-detail-modal-wrap .ant-modal-close-x) {
  display: flex;
  width: 100%;
  height: 100%;
  align-items: center;
  justify-content: center;
  font-size: 15px;
  line-height: 1;
}

:global(.plugin-detail-modal-wrap .ant-modal-close:hover) {
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text);
}

.detail-modal-hero {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-4);
}

.detail-modal-avatar {
  display: grid;
  flex: 0 0 auto;
  padding: 4px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 18px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
  place-items: center;
}

.detail-modal-hero-info {
  min-width: 0;
  flex: 1;
}

.detail-modal-eyebrow {
  display: block;
  margin-bottom: 2px;
  color: var(--ant-color-primary);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  line-height: 16px;
}

.detail-modal-title-row {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.detail-modal-name {
  margin: 0;
  overflow-wrap: anywhere;
  font-size: 20px;
  font-weight: 650;
  line-height: 28px;
}

.detail-modal-version {
  display: inline-flex;
  height: 22px;
  padding: 0 var(--space-2);
  align-items: center;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  font-family: var(--font-monospace);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
}

.detail-modal-subtitle {
  margin-top: var(--space-1);
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.detail-modal-body {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

.detail-status-card {
  display: flex;
  padding: var(--space-3) var(--space-4);
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 14px;
  background: var(--ant-color-fill-quaternary);
}

.detail-status-left,
.detail-status-right {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-2);
}

.detail-status-right {
  flex: 0 0 auto;
}

.detail-core-hint {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 20px;
}

.detail-settings-btn {
  position: relative;
  border-radius: 999px;
}

.detail-settings-btn::after {
  position: absolute;
  inset: -8px 0;
  border-radius: inherit;
  content: '';
}

.detail-progress-card {
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 14px;
  background: color-mix(in srgb, var(--ant-color-primary-bg) 60%, var(--ant-color-bg-container));
}

.detail-info-card {
  padding: 18px 20px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background: var(--ant-color-fill-quaternary);
}

.detail-info-card :deep(.plugin-metadata-description) {
  color: var(--ant-color-text);
  font-size: 14px;
  line-height: 22px;
}

.detail-diagnostics {
  display: flex;
  padding-top: var(--space-3);
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-2);
  border-top: 1px solid var(--ant-color-border-secondary);
}

.detail-diagnostics-toggle {
  position: relative;
  padding-inline: 0;
  color: var(--ant-color-text-secondary);
}

.detail-diagnostics-toggle::after {
  position: absolute;
  inset: -11px 0;
  border-radius: inherit;
  content: '';
}

.detail-diagnostics-chevron {
  transition: transform var(--duration-micro) var(--ease-move);
}

.detail-diagnostics-chevron.is-open {
  transform: rotate(90deg);
}

.detail-diagnostics-text {
  width: 100%;
  margin: 0;
  padding: var(--space-3);
  box-sizing: border-box;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
  background: var(--ant-color-fill-tertiary);
  font-family: var(--font-monospace);
  font-size: 12px;
  line-height: 20px;
  white-space: pre-wrap;
}

.detail-modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}

.detail-modal-footer-left,
.detail-modal-footer-right {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.detail-modal-footer-left {
  min-width: 0;
  flex: 1;
}

.detail-modal-footer :deep(.ant-btn) {
  position: relative;
  height: 36px;
  border-radius: 10px;
  font-weight: 500;
}

.detail-modal-footer :deep(.ant-btn::after) {
  position: absolute;
  inset: -6px -1px;
  border-radius: inherit;
  content: '';
}

.detail-modal-footer-right :deep(.ant-btn) {
  min-width: 96px;
}

.detail-uninstall-btn {
  padding-inline: var(--space-2);
}

.detail-modal-footer :deep(.ant-btn-dangerous:not(.ant-btn-text)) {
  border-color: var(--ant-color-error-border);
  color: var(--ant-color-error);
}

@media (max-width: 560px) {
  :global(.plugin-detail-modal-wrap .ant-modal-header) {
    padding: 18px 52px 16px 18px;
  }

  :global(.plugin-detail-modal-wrap .ant-modal-body) {
    padding: 16px 18px 18px;
  }

  :global(.plugin-detail-modal-wrap .ant-modal-footer) {
    padding: 12px 18px;
  }

  .detail-modal-name {
    font-size: 18px;
    line-height: 26px;
  }

  .detail-info-card {
    padding: 16px;
  }
}
</style>
