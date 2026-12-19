<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'
import { message } from 'ant-design-vue'
import { ArrowRightOutlined, CloseOutlined, DownloadOutlined } from '@ant-design/icons-vue'
import PluginAvatar from '@/views/pluginCenter/components/PluginAvatar.vue'
import { useActivePluginInstalls } from '@/composables/useActivePluginInstalls'
import { usePluginApi } from '@/composables/usePluginApi'
import { useAppearanceTryOnStore } from '@/stores/appearanceTryOn'
import { normalizeLocale } from '@/i18n'
import { apiErrorMessage } from '@/utils/apiResult'
import { marketPluginIconSrc } from '@/utils/pluginIcon'
import {
  installPhaseLabelKey,
  resolvePluginIcon,
  type InstallPhase,
  type PluginIcon,
} from '@/views/pluginCenter/pluginCenterModel'
import {
  usePluginDownloadCenter,
  type PluginDownloadTask,
} from '@/views/pluginCenter/pluginDownloadCenter'
import { pluginCatalogQueryKey } from '@/views/pluginCenter/usePluginQuery'
import type { ActivePluginInstall } from '@/composables/useActivePluginInstalls'

defineOptions({ name: 'DownloadCenterDock' })

interface DockTask extends PluginDownloadTask {
  /** 本地任务来自插件中心安装队列；trigger 为后台仍在执行、本地已离页的任务。 */
  source: 'local' | 'trigger'
  /** 依赖已下载完成、等待重启后端才能生效的安装记录。 */
  waitingRestart?: boolean
}

const STAGE_PERCENT: Partial<Record<InstallPhase, number>> = {
  waiting: 67,
  restarting: 67,
  recovering: 67,
}

const { t, te, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const tryOn = useAppearanceTryOnStore()
const api = usePluginApi()
const { activeTasks: hubTasks } = usePluginDownloadCenter()
const { installs: activeInstalls, refetch: refetchActiveInstalls } = useActivePluginInstalls()

const root = ref<HTMLElement | null>(null)
const open = ref(false)
const cancellingUid = ref<string | null>(null)
const cancellingTriggerUids = ref<Set<string>>(new Set())
const continuing = ref<{
  uid: string
  stage: 'running' | 'cancelling' | 'waiting' | 'restarting' | 'recovering'
  detail: string | null
} | null>(null)

const activeInstallByUid = computed(
  () => new Map(activeInstalls.value.map(install => [install.configUid, install]))
)
const localTasks = computed<DockTask[]>(() =>
  hubTasks.value.map(task => {
    const external = activeInstallByUid.value.get(task.uid)
    return {
      ...task,
      source: 'local' as const,
      detail: task.detail ?? (task.phase === 'running' ? (external?.message ?? null) : null),
      cancelling: task.cancelling || external?.cancelling === true,
    }
  })
)
const missingTriggerUids = computed(() =>
  activeInstalls.value
    .map(install => install.configUid)
    .filter(uid => !localTasks.value.some(task => task.uid === uid))
)

// 离页后仅保留当前真实运行的任务：按后端在途安装补回条目，名称/图标从共享市场目录缓存读取。
const catalogQuery = useQuery({
  queryKey: computed(() => pluginCatalogQueryKey(locale.value)),
  queryFn: async () => {
    const value = await api.getCatalog(normalizeLocale(locale.value))
    return { value, uiSources: value.uiSources }
  },
  enabled: computed(() => missingTriggerUids.value.length > 0),
  staleTime: 30_000,
})
const catalog = computed(() => catalogQuery.data.value?.value ?? null)

const triggerTask = (uid: string, install: ActivePluginInstall): DockTask => {
  const info = catalog.value?.data?.[uid]?.info ?? null
  const pluginId = info?.plugin_name ?? null
  const textKey = pluginId ? `plugins.${pluginId}.display_name` : null
  const displayName = (textKey && te(textKey) ? t(textKey) : null) ?? info?.display_name ?? null
  const icon: PluginIcon = resolvePluginIcon({
    uid,
    pluginId,
    displayName,
    core: false,
    appIcon: '',
    imageSrc: marketPluginIconSrc(info?.icon_png),
  })
  const waitingRestart = install.state === 'waiting_restart'
  return {
    uid,
    pluginId,
    name: displayName ?? pluginId ?? uid,
    icon,
    upgrade: info?.update_available === true,
    version: info?.version ?? null,
    installedVersion: info?.installed_version ?? null,
    phase: waitingRestart ? 'waiting' : 'running',
    detail: install.message,
    cancelling: waitingRestart ? false : install.cancelling,
    batch: false,
    startedAt: 0,
    updatedAt: 0,
    source: 'trigger',
    waitingRestart,
  }
}

const activeTasks = computed<DockTask[]>(() => [
  ...localTasks.value,
  ...missingTriggerUids.value.flatMap(uid => {
    const install = activeInstallByUid.value.get(uid)
    return install ? [triggerTask(uid, install)] : []
  }),
])
const activeCount = computed(() => activeTasks.value.length)
const badgeText = computed(() => (activeCount.value > 9 ? '9+' : String(activeCount.value)))
const panelBottom = computed(() => (tryOn.active ? '88px' : '24px'))
const showCenterLink = computed(() => !route.path.startsWith('/plugins'))

const safeText = (key: string, fallback: string, params?: Record<string, unknown>) =>
  te(key) ? t(key, params ?? {}) : fallback

const titleText = computed(() => safeText('core.plugins.downloadCenter', '下载与更新'))
const countText = computed(() =>
  safeText('core.plugins.downloadCenterActive', `${activeCount.value} 项进行中`, {
    count: activeCount.value,
  })
)
const openCenterText = computed(() => safeText('core.plugins.downloadCenterOpen', '前往插件中心'))

const cancelText = computed(() => safeText('core.common.cancel', '取消'))
const continueText = computed(() => safeText('core.plugins.downloadCenterContinue', '继续安装'))
const continuingText = computed(() =>
  safeText('core.plugins.downloadCenterContinuing', '正在继续…')
)
const isCancelling = (task: DockTask): boolean =>
  task.cancelling || cancellingTriggerUids.value.has(task.uid)
const phaseLabel = (task: DockTask): string => {
  if (isCancelling(task)) {
    return safeText('core.plugins.installCancelling', '正在取消安装…')
  }
  const ongoing = continuing.value?.uid === task.uid ? continuing.value : null
  if (ongoing) {
    if (ongoing.stage === 'restarting')
      return safeText(
        'core.plugins.installProgress.restarting',
        '正在重启后端，加载并确认插件安装结果'
      )
    if (ongoing.stage === 'recovering')
      return safeText(
        'core.plugins.installProgress.recovering',
        '新环境启动失败，正在恢复原插件环境'
      )
    if (ongoing.stage === 'cancelling')
      return safeText('core.plugins.installCancelling', '正在取消安装…')
    return (
      ongoing.detail ??
      safeText(
        'core.plugins.installProgress.waiting',
        '依赖已准备，正在等待当前任务结束，随后重启后端完成插件安装'
      )
    )
  }
  const detail = task.phase === 'running' || task.waitingRestart ? task.detail : null
  if (detail) return detail
  const key = installPhaseLabelKey(task.phase, task.upgrade)
  return te(key) ? t(key) : task.upgrade ? '更新中' : '安装中'
}
const modeLabel = (task: DockTask): string =>
  task.upgrade
    ? te('core.plugins.tab.updates')
      ? t('core.plugins.tab.updates')
      : '更新'
    : te('core.plugins.install')
      ? t('core.plugins.install')
      : '安装'
const versionText = (task: DockTask): string => {
  if (task.upgrade && task.installedVersion && task.version)
    return `${task.installedVersion} → ${task.version}`
  return task.version ?? ''
}
const percent = (task: DockTask): number | undefined => STAGE_PERCENT[task.phase]
const cancelable = (task: DockTask): boolean => {
  if (task.waitingRestart) return false
  if (task.source === 'trigger') return task.phase === 'running'
  return !!task.cancel && (task.phase === 'running' || (task.phase === 'queued' && !task.batch))
}

const toggle = () => {
  open.value = !open.value
}
const close = () => {
  open.value = false
}
const markTriggerCancelling = (uid: string, cancelling: boolean) => {
  const next = new Set(cancellingTriggerUids.value)
  if (cancelling) next.add(uid)
  else next.delete(uid)
  cancellingTriggerUids.value = next
}
const cancelTask = async (task: DockTask) => {
  if (cancellingUid.value || isCancelling(task)) return
  cancellingUid.value = task.uid
  const fromTrigger = task.source === 'trigger' || !task.cancel
  if (fromTrigger) markTriggerCancelling(task.uid, true)
  try {
    if (fromTrigger) {
      await api.cancelInstall(task.uid)
      void refetchActiveInstalls()
      window.setTimeout(() => void refetchActiveInstalls(), 900)
      window.setTimeout(() => void refetchActiveInstalls(), 2200)
    } else if (task.cancel) {
      await task.cancel()
    }
  } catch (error) {
    if (fromTrigger) {
      markTriggerCancelling(task.uid, false)
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    }
  } finally {
    if (cancellingUid.value === task.uid) cancellingUid.value = null
  }
}
const continueTask = async (task: DockTask) => {
  if (continuing.value) return
  continuing.value = { uid: task.uid, stage: 'waiting', detail: null }
  try {
    // 复用原安装命令：它先读取待完成记录，再走重启交接，不重新下载插件。
    await api.runCommand('install', task.uid, (stage, detail) => {
      if (continuing.value?.uid !== task.uid) return
      continuing.value = { uid: task.uid, stage, detail: detail ?? null }
    })
    void refetchActiveInstalls()
  } catch (error) {
    message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    void refetchActiveInstalls()
  } finally {
    if (continuing.value?.uid === task.uid) continuing.value = null
  }
}
const openPluginCenter = () => {
  open.value = false
  if (route.path !== '/plugins/market') void router.push('/plugins/market')
}

const onDocumentPointerDown = (event: PointerEvent) => {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && root.value?.contains(target)) return
  open.value = false
}
const onWindowKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape' && open.value) open.value = false
}

watch(
  () => route.path,
  () => {
    open.value = false
  }
)
watch(activeCount, count => {
  if (count === 0) open.value = false
})
watch(activeTasks, tasks => {
  if (!cancellingTriggerUids.value.size) return
  const visible = new Set(tasks.map(task => task.uid))
  const next = new Set([...cancellingTriggerUids.value].filter(uid => visible.has(uid)))
  if (next.size !== cancellingTriggerUids.value.size) cancellingTriggerUids.value = next
})
onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown, true)
  window.addEventListener('keydown', onWindowKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  window.removeEventListener('keydown', onWindowKeydown)
})
</script>

<template>
  <div v-if="activeCount > 0" ref="root" class="download-dock" :style="{ bottom: panelBottom }">
    <Transition name="download-panel">
      <section
        v-if="open"
        class="download-panel"
        role="dialog"
        :aria-label="titleText"
        aria-live="polite"
      >
        <header class="download-panel-header">
          <div class="download-panel-heading">
            <span class="download-panel-mark"><DownloadOutlined /></span>
            <div class="download-panel-titles">
              <span class="download-panel-title">{{ titleText }}</span>
              <span class="download-panel-count">{{ countText }}</span>
            </div>
          </div>
          <button type="button" class="download-panel-close" :aria-label="titleText" @click="close">
            <CloseOutlined />
          </button>
        </header>

        <div class="download-list">
          <article v-for="task in activeTasks" :key="task.uid" class="download-row">
            <PluginAvatar :icon="task.icon" :size="36" />
            <div class="download-row-main">
              <div class="download-row-head">
                <strong class="download-row-name" :title="task.name">{{ task.name }}</strong>
                <span
                  class="download-row-mode"
                  :class="{ 'download-row-mode--update': task.upgrade }"
                >
                  {{ modeLabel(task) }}
                </span>
              </div>
              <div v-if="versionText(task)" class="download-row-versions">
                {{ versionText(task) }}
              </div>
              <div
                class="download-row-status"
                :class="{ 'download-row-status--warning': isCancelling(task) }"
                :title="phaseLabel(task)"
              >
                {{ phaseLabel(task) }}
              </div>
              <div
                v-if="task.phase === 'running'"
                class="download-row-progress download-row-progress--indeterminate"
                aria-hidden="true"
              >
                <span></span>
              </div>
              <div
                v-else-if="percent(task) !== undefined"
                class="download-row-progress download-row-progress--staged"
                role="progressbar"
                :aria-valuenow="percent(task)"
                aria-valuemin="0"
                aria-valuemax="100"
                aria-hidden="true"
              >
                <span
                  :class="{ 'download-row-progress-error': task.phase === 'recovering' }"
                  :style="{ width: `${percent(task)}%` }"
                ></span>
              </div>
            </div>
            <button
              v-if="cancelable(task)"
              type="button"
              class="download-row-cancel"
              :disabled="isCancelling(task)"
              :aria-label="cancelText"
              :title="cancelText"
              @click="cancelTask(task)"
            >
              <CloseOutlined />
            </button>
            <button
              v-else-if="task.waitingRestart"
              type="button"
              class="download-row-continue"
              :disabled="continuing?.uid === task.uid"
              @click="continueTask(task)"
            >
              {{ continuing?.uid === task.uid ? continuingText : continueText }}
            </button>
          </article>
        </div>

        <footer v-if="showCenterLink" class="download-panel-footer">
          <button type="button" class="download-panel-link" @click="openPluginCenter">
            <span>{{ openCenterText }}</span>
            <ArrowRightOutlined />
          </button>
        </footer>
      </section>
    </Transition>

    <button
      type="button"
      class="download-fab"
      :class="{ 'download-fab--active': activeCount > 0 }"
      aria-haspopup="dialog"
      :aria-expanded="open"
      :aria-label="titleText"
      :title="titleText"
      @click="toggle"
    >
      <span class="download-fab-ring" aria-hidden="true"></span>
      <DownloadOutlined class="download-fab-icon" />
      <span class="download-fab-badge" aria-hidden="true">{{ badgeText }}</span>
    </button>
  </div>
</template>

<style scoped>
.download-dock {
  position: fixed;
  right: 24px;
  z-index: 940;
  width: 50px;
  height: 50px;
  transition: bottom 0.22s ease;
}

.download-fab {
  position: relative;
  display: inline-flex;
  width: 50px;
  height: 50px;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 1px solid color-mix(in srgb, var(--ant-color-primary) 82%, #fff);
  border-radius: 50%;
  color: #fff;
  background: var(--ant-color-primary);
  box-shadow:
    0 8px 20px rgba(0, 0, 0, 0.16),
    0 2px 6px rgba(0, 0, 0, 0.1);
  cursor: pointer;
  transition:
    transform 0.18s cubic-bezier(0.2, 0.8, 0.2, 1),
    box-shadow 0.18s ease,
    background 0.16s ease;
}

.download-fab:hover {
  background: var(--ant-color-primary-hover);
  box-shadow:
    0 10px 24px rgba(0, 0, 0, 0.2),
    0 3px 8px rgba(0, 0, 0, 0.12);
  transform: translateY(-2px);
}

.download-fab:active {
  transform: translateY(0) scale(0.95);
}

.download-fab:focus-visible {
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: 3px;
}

.download-fab-ring {
  position: absolute;
  inset: -6px;
  border: 2px solid color-mix(in srgb, var(--ant-color-primary) 16%, transparent);
  border-top-color: var(--ant-color-primary);
  border-right-color: color-mix(in srgb, var(--ant-color-primary) 72%, transparent);
  border-radius: 50%;
  pointer-events: none;
  animation: download-fab-spin 1.05s linear infinite;
}

.download-fab-icon {
  position: relative;
  z-index: 2;
  display: flex;
  font-size: 22px;
  line-height: 1;
  animation: download-fab-arrow 1.25s ease-in-out infinite;
}

.download-fab--active::after {
  position: absolute;
  inset: -4px;
  border: 2px solid color-mix(in srgb, var(--ant-color-primary) 46%, transparent);
  border-radius: 50%;
  content: '';
  pointer-events: none;
  animation: download-fab-pulse 1.9s ease-out infinite;
}

.download-fab-badge {
  position: absolute;
  z-index: 3;
  top: -6px;
  right: -7px;
  display: inline-flex;
  min-width: 20px;
  height: 20px;
  align-items: center;
  justify-content: center;
  padding: 0 5px;
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 999px;
  color: var(--ant-color-primary);
  background: var(--ant-color-bg-container);
  box-shadow: 0 2px 5px rgba(0, 0, 0, 0.14);
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
}

@keyframes download-fab-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes download-fab-arrow {
  0%,
  100% {
    transform: translateY(-1px);
  }

  55% {
    transform: translateY(2px);
  }
}

@keyframes download-fab-pulse {
  0% {
    opacity: 0.9;
    transform: scale(0.94);
  }

  75%,
  100% {
    opacity: 0;
    transform: scale(1.24);
  }
}

.download-panel {
  position: absolute;
  right: 0;
  bottom: calc(100% + 12px);
  display: flex;
  width: 360px;
  max-width: calc(100vw - 48px);
  max-height: min(70vh, 520px);
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background: var(--ant-color-bg-elevated);
  box-shadow:
    0 16px 40px rgba(0, 0, 0, 0.14),
    0 4px 12px rgba(0, 0, 0, 0.06);
  transform-origin: right bottom;
}

.download-panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 14px 12px 16px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.download-panel-heading {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
}

.download-panel-mark {
  display: inline-flex;
  width: 32px;
  height: 32px;
  flex: none;
  align-items: center;
  justify-content: center;
  border-radius: 10px;
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
  font-size: 16px;
}

.download-panel-titles {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 1px;
}

.download-panel-title {
  color: var(--ant-color-text);
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
}

.download-panel-count {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 18px;
}

.download-panel-close {
  display: inline-flex;
  width: 28px;
  height: 28px;
  flex: none;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 0;
  border-radius: 50%;
  color: var(--ant-color-text-tertiary);
  background: transparent;
  cursor: pointer;
  transition:
    color 0.15s ease,
    background 0.15s ease;
}

.download-panel-close:hover {
  color: var(--ant-color-text);
  background: var(--ant-color-fill-secondary);
}

.download-list {
  display: flex;
  min-height: 0;
  flex-direction: column;
  gap: 2px;
  overflow-y: auto;
  padding: 6px;
  scrollbar-width: thin;
  scrollbar-color: var(--ant-color-border) transparent;
}

.download-list::-webkit-scrollbar {
  width: 6px;
}

.download-list::-webkit-scrollbar-thumb {
  border-radius: 999px;
  background: var(--ant-color-border-secondary);
}

.download-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 10px;
  border-radius: 12px;
  transition: background 0.15s ease;
}

.download-row:hover {
  background: var(--ant-color-fill-quaternary);
}

.download-row-main {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 4px;
}

.download-row-head {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 6px;
}

.download-row-name {
  min-width: 0;
  overflow: hidden;
  color: var(--ant-color-text);
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.download-row-mode {
  display: inline-flex;
  height: 18px;
  flex: none;
  align-items: center;
  padding: 0 6px;
  border-radius: 999px;
  color: var(--ant-color-text-secondary);
  background: var(--ant-color-fill-secondary);
  font-size: 11px;
  line-height: 18px;
}

.download-row-mode--update {
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
}

.download-row-cancel {
  display: inline-flex;
  width: 22px;
  height: 22px;
  flex: none;
  align-self: center;
  align-items: center;
  justify-content: center;
  margin-left: 2px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  color: var(--ant-color-error);
  background: transparent;
  font-size: 11px;
  line-height: 1;
  cursor: pointer;
  transition:
    color 0.15s ease,
    background 0.15s ease;
}

.download-row-cancel:hover:not(:disabled) {
  color: color-mix(in srgb, var(--ant-color-error) 82%, #000);
  background: color-mix(in srgb, var(--ant-color-error) 12%, transparent);
}

.download-row-cancel:disabled {
  opacity: 0.4;
  cursor: default;
}

.download-row-continue {
  display: inline-flex;
  height: 24px;
  flex: none;
  align-self: center;
  align-items: center;
  padding: 0 10px;
  border: 0;
  border-radius: 999px;
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
  font-size: 12px;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background 0.15s ease,
    opacity 0.15s ease;
}

.download-row-continue:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ant-color-primary) 16%, transparent);
}

.download-row-continue:disabled {
  opacity: 0.55;
  cursor: default;
}

.download-row-versions {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 18px;
}

.download-row-status {
  overflow: hidden;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.download-row-status--warning {
  color: var(--ant-color-warning-text);
}

.download-row-progress {
  position: relative;
  height: 5px;
  margin-top: 2px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
}

.download-row-progress > span {
  position: absolute;
  inset: 0 auto 0 0;
  border-radius: 999px;
  background: var(--ant-color-primary);
  transition: width 0.25s ease;
}

.download-row-progress > .download-row-progress-error {
  background: var(--ant-color-error);
}

.download-row-progress--indeterminate > span {
  left: 0;
  width: 38%;
  transition: none;
  animation: download-row-indeterminate 1.15s cubic-bezier(0.45, 0.05, 0.55, 0.95) infinite;
}

@keyframes download-row-indeterminate {
  0% {
    transform: translateX(-115%);
  }

  100% {
    transform: translateX(275%);
  }
}

.download-row-progress--staged > span {
  overflow: hidden;
}

.download-row-progress--staged > span::after {
  position: absolute;
  inset: 0;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.58), transparent);
  content: '';
  transform: translateX(-100%);
  animation: download-row-shimmer 1.3s linear infinite;
}

@keyframes download-row-shimmer {
  to {
    transform: translateX(100%);
  }
}

.download-panel-footer {
  padding: 6px;
  border-top: 1px solid var(--ant-color-border-secondary);
}

.download-panel-link {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border: 0;
  border-radius: 10px;
  color: var(--ant-color-primary);
  background: transparent;
  font-size: 12px;
  cursor: pointer;
  transition: background 0.15s ease;
}

.download-panel-link:hover {
  background: var(--ant-color-primary-bg);
}

.download-panel-enter-active,
.download-panel-leave-active {
  transition:
    opacity 0.18s ease,
    transform 0.18s cubic-bezier(0.2, 0.8, 0.2, 1);
}

.download-panel-enter-from,
.download-panel-leave-to {
  opacity: 0;
  transform: translateY(6px) scale(0.97);
}
</style>
