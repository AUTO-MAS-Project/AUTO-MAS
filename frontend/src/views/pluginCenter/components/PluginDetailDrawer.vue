<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { RightOutlined, SettingOutlined } from '@ant-design/icons-vue'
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
  showSettingsEntry,
  toggleState,
  updateActionLabel,
  type InstalledPluginView,
  type LifecycleAction,
  type MarketEntryView,
  type PluginView,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

/**
 * 统一的插件右侧详情抽屉：已安装、市场、更新页共用。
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

const diagnosticsOpen = ref(false)
watch(
  () => props.view?.uid,
  () => {
    diagnosticsOpen.value = false
  }
)

// 避让 Electron 顶部 32px 自定义标题栏；zIndex 写在 rootStyle 避免遮罩盖住内容。
const drawerRootStyle = computed(() => ({
  top: '32px',
  height: 'calc(100% - 32px)',
  zIndex: 900,
}))

const installedView = computed<InstalledPluginView | null>(() => {
  if (!props.view) return null
  if (props.view.kind === 'installed') return props.view
  if (!props.view.installed || !props.view.pluginId) return null
  return (
    data.installed.value.find(
      item => item.pluginId === props.view?.pluginId && item.drift !== 'package_removed'
    ) ?? null
  )
})

const marketEntry = computed<MarketEntryView | null>(() => {
  if (!props.view) return null
  if (props.view.kind === 'market') return props.view
  return props.view.upgrade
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
const installing = computed(() => isInstallPhaseActive(installTask.value?.phase))
const cancelable = computed(
  () =>
    installTask.value?.phase === 'running' ||
    (installTask.value?.phase === 'queued' && installTask.value.batch !== true)
)

const toggle = computed(() => (installedView.value ? toggleState(installedView.value) : null))
const switchDisabled = computed(() => {
  if (!installedView.value || !toggle.value) return true
  return busy.value || !toggle.value.visible || !toggle.value.editable
})
const switchTooltip = computed(() => {
  if (!installedView.value) return undefined
  if (installedView.value.core) return t('core.plugins.coreLockedHint')
  if (toggle.value && !toggle.value.editable) return t('core.plugins.toggleUnavailableHint')
  return undefined
})

const showSettings = computed(() =>
  installedView.value ? showSettingsEntry(data.settingsVisibility(installedView.value)) : false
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
  if (!props.view) return ''
  const version = props.view.version
  return joinSegments([version ? `v${version}` : null, props.view.author])
})

const releaseNotes = computed(() => {
  if (!props.view) return []
  if (props.view.kind === 'market')
    return props.view.updateAvailable ? props.view.updateNotes : props.view.releaseNotes
  return props.view.upgrade?.updateNotes.length
    ? props.view.upgrade.updateNotes
    : props.view.releaseNotes
})
const isUpgradeNotes = computed(() =>
  props.view?.kind === 'market' ? props.view.updateAvailable : props.view?.upgrade !== null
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

const handleToggle = () => {
  if (!installedView.value || !toggle.value || switchDisabled.value) return
  emit('lifecycle', installedView.value, toggle.value.action)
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
  <a-drawer
    :open="view !== null"
    :width="440"
    :title="t('core.plugins.details')"
    :root-style="drawerRootStyle"
    placement="right"
    class="plugin-detail-drawer"
    @close="emit('close')"
  >
    <div v-if="view" class="drawer-body">
      <div class="drawer-hero">
        <PluginAvatar :icon="view.icon" :size="48" />
        <div class="drawer-hero-info">
          <div class="drawer-hero-title">
            <h3 class="drawer-hero-name">{{ view.name }}</h3>
            <PluginOriginTag
              :official="view.official"
              :local="installedView ? installedView.local && !installedView.core : false"
            />
          </div>
          <div v-if="subtitle" class="drawer-hero-sub">{{ subtitle }}</div>
        </div>
      </div>

      <div v-if="installedView" class="drawer-status-bar">
        <div class="drawer-status-left">
          <PluginStatusTag :status="installedView.status" />
          <span v-if="installedView.core" class="drawer-core-hint">{{
            t('core.plugins.coreLocked')
          }}</span>
        </div>
        <div class="drawer-status-right">
          <a-button v-if="showSettings" size="small" @click="openSettings">
            <template #icon><SettingOutlined /></template>
            {{ t('core.plugins.settings') }}
          </a-button>
          <a-tooltip :title="switchTooltip">
            <a-switch
              size="small"
              :aria-label="`${installedView.name} ${t('core.plugins.attribute.enabled')}`"
              :checked="toggle?.checked ?? false"
              :loading="runningAction === 'enable' || runningAction === 'disable'"
              :disabled="switchDisabled"
              @change="handleToggle"
            />
          </a-tooltip>
        </div>
      </div>

      <a-alert v-if="installedView?.error" type="error" show-icon :message="installedView.error" />

      <MarketInstallStatus v-if="installTask" :task="installTask" />

      <PluginDetailFields :view="view" :min-column-width="160">
        <PluginReleaseNotes :key="view.uid" :notes="releaseNotes" :upgrade="isUpgradeNotes" />

        <div v-if="installedView?.diagnostics.length" class="drawer-diagnostics">
          <a-button
            type="text"
            size="small"
            class="drawer-diagnostics-toggle"
            :aria-expanded="diagnosticsOpen"
            @click="diagnosticsOpen = !diagnosticsOpen"
          >
            <template #icon>
              <RightOutlined
                class="drawer-diagnostics-chevron"
                :class="{ 'is-open': diagnosticsOpen }"
              />
            </template>
            {{ t('core.plugins.diagnostics') }}
          </a-button>
          <a-typography-paragraph
            v-if="diagnosticsOpen"
            class="drawer-diagnostics-text"
            :copyable="{ text: diagnosticsText }"
            >{{ diagnosticsText }}</a-typography-paragraph
          >
        </div>
      </PluginDetailFields>
    </div>

    <template v-if="view" #footer>
      <div class="drawer-footer">
        <a-button
          v-if="canUninstall"
          danger
          type="text"
          :loading="runningAction === 'uninstall'"
          :disabled="busy || !uninstallEditable"
          @click="handleUninstall"
          >{{ t('core.plugins.uninstall') }}</a-button
        >
        <span v-else />

        <div class="drawer-footer-right">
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
  </a-drawer>
</template>

<style scoped>
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-hero {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}

.drawer-hero-info {
  min-width: 0;
  flex: 1;
}

.drawer-hero-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.drawer-hero-name {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
  overflow-wrap: anywhere;
}

.drawer-hero-sub {
  margin-top: 2px;
  color: var(--ant-color-text-secondary);
  font-family: var(--font-monospace);
  font-size: 12px;
  line-height: 20px;
}

.drawer-status-bar {
  display: flex;
  padding: 10px 12px;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 10px;
  background: var(--ant-color-fill-quaternary);
}

.drawer-status-left,
.drawer-status-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.drawer-core-hint {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
}

.drawer-diagnostics {
  display: flex;
  padding-top: 12px;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  border-top: 1px solid var(--ant-color-border-secondary);
}

.drawer-diagnostics-toggle {
  padding-inline: 0;
  color: var(--ant-color-text-secondary);
}

.drawer-diagnostics-chevron {
  transition: transform 0.15s;
}

.drawer-diagnostics-chevron.is-open {
  transform: rotate(90deg);
}

.drawer-diagnostics-text {
  width: 100%;
  margin: 0;
  padding: 12px;
  box-sizing: border-box;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 6px;
  background: var(--ant-color-fill-tertiary);
  font-family: var(--font-monospace);
  font-size: 12px;
  line-height: 20px;
  white-space: pre-wrap;
}

.drawer-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.drawer-footer-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
