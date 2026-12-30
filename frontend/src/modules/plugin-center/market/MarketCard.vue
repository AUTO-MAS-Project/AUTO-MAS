<script setup lang="ts">
import { computed, ref, shallowRef, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { DownloadOutlined, FileZipOutlined } from '@ant-design/icons-vue'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginOriginTag from '../components/PluginOriginTag.vue'
import PluginUpdateDot from '../components/PluginUpdateDot.vue'
import MarketInstallStatus from './MarketInstallStatus.vue'
import MarketTagList from '../components/MarketTagList.vue'
import type { InstallTask } from '../usePluginInstallation'
import {
  formatBytes,
  formatDownloadCount,
  formatDownloadedBytes,
  installProgressPercent,
} from '../pluginMetrics'
import {
  actionEditable,
  actionVisible,
  installPhaseLabelKey,
  isInstallPhaseActive,
  joinSegments,
  marketAction,
  updateActionLabel,
  type InstallPhase,
  type MarketEntryView,
} from '../pluginCenterModel'

/**
 * 市场卡片：点击头部或简介打开右侧详情抽屉；作者与版本合并在标题下方，
 * 标签与安装/更新按钮并排放在底部栏，卡片纵向保持紧凑。
 */
const props = defineProps<{ entry: MarketEntryView; task: InstallTask | null; busy: boolean }>()
const emit = defineEmits<{ details: []; install: []; cancel: [] }>()
const i18n = useI18n()
const { t, locale } = i18n
const te = typeof i18n.te === 'function' ? i18n.te.bind(i18n) : () => false
const nameId = useId()
const progressLayers = ['base', 'filled'] as const

const action = computed(() => marketAction(props.entry))
const installing = computed(() => isInstallPhaseActive(props.task?.phase))
/** 运行中可取消；本页点选排队的条目也可取消（「全部更新」批处理项由其统一管理）。 */
const cancelable = computed(
  () =>
    props.task?.phase === 'running' || (props.task?.phase === 'queued' && props.task.batch !== true)
)
const showButton = computed(
  () => action.value !== 'installed' && !installing.value && actionVisible(props.entry, 'install')
)
const showStatus = computed(
  () => props.task !== null && props.task.phase !== 'succeeded' && props.task.phase !== 'cancelled'
)
const buttonText = computed(() => {
  if (action.value !== 'update') return t('core.plugins.install')
  const label = updateActionLabel(props.entry.version)
  return t(label.key, label.params)
})
const versionText = computed(() =>
  joinSegments([
    props.entry.version ? `v${props.entry.version}` : null,
    props.entry.updateAvailable && props.entry.installedVersion
      ? t('core.plugins.installedVersion', { version: props.entry.installedVersion })
      : null,
  ])
)
const subtitleText = computed(() => joinSegments([props.entry.author, versionText.value]))
const sizeText = computed(() => formatBytes(props.entry.sizeBytes))
const downloadsText = computed(() => formatDownloadCount(props.entry.totalDownloads, locale.value))
const progressActive = computed(() => installing.value && props.task !== null)
/** 退出进度态时保留最后一次进度快照，让收起动画里的文字不会闪成“已取消”或空白。 */
const frozenTask = shallowRef<InstallTask | null>(null)
watch(
  () => [
    props.task?.phase,
    props.task?.cancelling,
    props.task?.progressPercent,
    props.task?.downloadedBytes,
    props.task?.totalBytes,
    props.task?.detail,
    props.task?.upgrade,
  ],
  () => {
    if (progressActive.value && props.task) frozenTask.value = { ...props.task }
  },
  { immediate: true }
)
const progressTask = computed(() =>
  progressActive.value ? props.task : (frozenTask.value ?? props.task)
)
const progressPhase = computed<InstallPhase | null>(() => progressTask.value?.phase ?? null)
const progressLabel = computed(() => {
  const task = progressTask.value
  if (!task) return ''
  if (task.cancelling)
    return te('core.plugins.installCancelling')
      ? t('core.plugins.installCancelling')
      : t('core.plugins.actionCancelled')
  const detail = isInstallPhaseActive(task.phase) ? task.detail : null
  if (detail) return detail
  const key = installPhaseLabelKey(task.phase, task.upgrade)
  if (te(key)) return t(key)
  return task.phase === 'cancelled' ? t('core.plugins.actionCancelled') : t(key)
})
/** 与下载中心和更新详情共用同一百分比口径，真实进度由任务源保证不回退。 */
const progressPercent = computed(() =>
  installProgressPercent(progressTask.value?.phase, progressTask.value?.progressPercent)
)
const progressBytes = computed(() => {
  const task = progressTask.value
  if (!task || task.phase !== 'running' || task.cancelling) return null
  return formatDownloadedBytes(task.downloadedBytes)
})
const progressDisplayLabel = computed(() => {
  if (progressBytes.value)
    return te('core.plugins.downloading') ? t('core.plugins.downloading') : '下载中'
  return progressLabel.value
})
const progressIndeterminate = computed(() => progressPercent.value === undefined)
const progressCentered = computed(() => progressPhase.value === 'queued')
const progressSpinner = computed(
  () =>
    progressPhase.value === 'running' ||
    progressPhase.value === 'queued' ||
    progressPhase.value === 'restarting' ||
    progressPhase.value === 'recovering'
)
const progressRecovering = computed(() => progressPhase.value === 'recovering')
const progressStyle = computed(() => ({
  '--market-progress': `${progressPercent.value ?? 0}%`,
}))
const progressTitle = computed(() => {
  const task = progressTask.value
  const parts = [
    progressLabel.value,
    progressBytes.value,
    progressPercent.value !== undefined ? `${progressPercent.value}%` : null,
    cancelable.value && task && !task.cancelling ? t('core.common.cancel') : null,
  ]
  return parts.filter(Boolean).join(' · ')
})
const actionButtonClass = computed(() => {
  if (progressActive.value) {
    return [
      'is-progress',
      {
        'is-indeterminate': progressIndeterminate.value,
        'is-cancelling': props.task?.cancelling === true,
        'is-error': progressRecovering.value,
      },
    ]
  }
  return action.value === 'update' ? 'is-update' : 'is-install'
})
const actionDisabled = computed(() =>
  progressActive.value
    ? !cancelable.value || props.task?.cancelling === true
    : props.busy || !actionEditable(props.entry, 'install')
)
const actionArea = ref<HTMLElement | null>(null)
/** 点击安装前记录原按钮宽度，作为弹性展开的起点，避免 flex-basis 从 auto 跳变。 */
const actionStartWidth = ref<number | null>(null)
const actionAreaStyle = computed(() =>
  progressActive.value && actionStartWidth.value
    ? { '--market-action-start': `${actionStartWidth.value}px` }
    : undefined
)
const handleActionClick = () => {
  if (progressActive.value) {
    if (cancelable.value && props.task?.cancelling !== true) emit('cancel')
    return
  }
  if (typeof actionArea.value?.getBoundingClientRect === 'function') {
    const width = actionArea.value.getBoundingClientRect().width
    if (width > 0) actionStartWidth.value = width
  }
  emit('install')
}
/** 按钮外的上下 4px 透明热区被点击时，沿用按钮本身的动作。 */
const handleHitAreaClick = () => {
  if (progressActive.value || showButton.value) {
    if (actionDisabled.value) return
    handleActionClick()
    return
  }
  if (action.value === 'installed') emit('details')
}
</script>

<template>
  <article class="market-card" :aria-labelledby="nameId">
    <div
      class="market-card-body"
      role="button"
      tabindex="0"
      @click="emit('details')"
      @keydown.enter.prevent="emit('details')"
    >
      <div class="market-card-head">
        <PluginAvatar :icon="entry.icon" :size="40" />
        <div class="market-card-title">
          <div class="market-card-name-row">
            <strong :id="nameId" class="market-card-name" :title="entry.name">{{
              entry.name
            }}</strong>
            <PluginUpdateDot v-if="entry.updateAvailable" />
            <PluginOriginTag :official="entry.official" />
          </div>
          <div class="market-card-sub" :title="subtitleText || undefined">{{ subtitleText }}</div>
        </div>
      </div>

      <p class="market-card-description" :title="entry.description ?? undefined">
        {{ entry.description }}
      </p>

      <div v-if="sizeText || downloadsText" class="market-card-meta">
        <span
          v-if="sizeText"
          class="market-card-meta-item"
          :title="t('core.plugins.marketPackageSize')"
        >
          <FileZipOutlined aria-hidden="true" />
          <span class="market-card-meta-value">{{ sizeText }}</span>
        </span>
        <span
          v-if="downloadsText"
          class="market-card-meta-item"
          :title="t('core.plugins.marketTotalDownloads')"
        >
          <DownloadOutlined aria-hidden="true" />
          <span class="market-card-meta-label">{{
            t('core.plugins.marketTotalDownloadsShort')
          }}</span>
          <span class="market-card-meta-value">{{ downloadsText }}</span>
        </span>
      </div>
    </div>

    <div class="market-card-footer" :class="{ 'is-progress': progressActive }">
      <div class="market-card-footer-tags">
        <MarketInstallStatus v-if="!progressActive && showStatus" :task="task" inline />
        <MarketTagList v-else :tags="entry.tags.slice(0, 3)" />
      </div>
      <div ref="actionArea" class="market-card-actions" :style="actionAreaStyle">
        <div
          v-if="progressActive || showButton || action === 'installed'"
          class="market-action-hit"
          @click.self="handleHitAreaClick"
        >
          <button
            v-if="progressActive || showButton"
            type="button"
            class="market-action-btn"
            :class="actionButtonClass"
            :disabled="actionDisabled"
            :title="progressActive ? progressTitle : undefined"
            :aria-label="progressActive ? progressTitle : undefined"
            :style="progressStyle"
            @click="handleActionClick"
          >
            <span class="market-action-label">{{ buttonText }}</span>
            <span class="market-progress-fill" aria-hidden="true"></span>
            <span class="market-progress-shine" aria-hidden="true"></span>
            <span
              v-for="layer in progressLayers"
              :key="layer"
              class="market-progress-content"
              :class="[
                layer === 'filled'
                  ? 'market-progress-content--filled'
                  : 'market-progress-content--base',
                { 'is-centered': progressCentered },
              ]"
              aria-hidden="true"
            >
              <span
                v-if="progressSpinner"
                class="market-progress-spinner"
                aria-hidden="true"
              ></span>
              <span class="market-progress-label">{{ progressDisplayLabel }}</span>
              <span v-if="progressBytes" class="market-progress-bytes">{{ progressBytes }}</span>
              <span v-if="progressPercent !== undefined" class="market-progress-percent"
                >{{ progressPercent }}%</span
              >
            </span>
          </button>
          <button
            v-else-if="action === 'installed'"
            type="button"
            class="market-action-btn is-installed"
            @click="emit('details')"
          >
            {{ t('core.plugins.alreadyInstalled') }}
          </button>
        </div>
      </div>
    </div>
  </article>
</template>

<style scoped>
.market-card {
  position: relative;
  display: flex;
  min-width: 0;
  box-sizing: border-box;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-5);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
  animation: market-card-reveal var(--duration-component) var(--ease-enter) backwards;
  animation-delay: calc(var(--card-stagger-index, 0) * 32ms);
  transition:
    border-color var(--duration-micro) var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    transform var(--duration-micro) var(--ease-move),
    background-color var(--duration-micro) var(--ease-move);
}

.market-card:hover {
  border-color: var(--ant-color-primary-border);
  background: var(--elevation-surface-highlight);
  box-shadow: var(--elevation-2);
  transform: translateY(-1px);
}

.market-card-body {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-2);
  cursor: pointer;
}

.market-card-body:focus-visible {
  border-radius: 8px;
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.market-card-head {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.market-card-title {
  min-width: 0;
  flex: 1;
}

.market-card-name-row {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-2);
}

.market-card-name {
  overflow: hidden;
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-card-body:hover .market-card-name {
  color: var(--ant-color-primary);
}

.market-card-sub {
  min-height: 20px;
  overflow: hidden;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-card-description {
  display: -webkit-box;
  min-height: 44px;
  margin: 0;
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  line-height: 22px;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.market-card-meta {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-1) var(--space-3);
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 18px;
}

.market-card-meta-item {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-1);
  white-space: nowrap;
}

.market-card-meta-item :deep(.anticon) {
  flex-shrink: 0;
  color: var(--ant-color-text-quaternary);
  font-size: 12px;
}

.market-card-meta-label {
  color: var(--ant-color-text-tertiary);
}

.market-card-meta-value {
  color: var(--ant-color-text-secondary);
  font-variant-numeric: tabular-nums;
  font-weight: 500;
}

.market-card-footer {
  display: flex;
  min-height: 40px;
  margin-top: auto;
  padding-top: var(--space-4);
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  transition: gap 460ms var(--ease-move);
}

.market-card-footer.is-progress {
  gap: 0;
}

.market-card-footer-tags {
  display: flex;
  min-width: 0;
  flex: 1 1 0%;
  overflow: hidden;
  align-items: center;
  transform-origin: left center;
  transition:
    flex-grow 460ms var(--ease-move),
    opacity 220ms 100ms var(--ease-enter),
    transform 460ms var(--ease-move);
}

.market-card-footer.is-progress .market-card-footer-tags {
  flex-grow: 0;
  opacity: 0;
  transform: translateX(-10px) scale(0.96);
  pointer-events: none;
  transition:
    flex-grow 460ms var(--ease-move),
    opacity 140ms var(--ease-exit),
    transform 460ms var(--ease-move);
}

.market-card-footer-tags :deep(.market-tag-list) {
  width: 100%;
}

.market-card-actions {
  display: flex;
  min-width: 0;
  flex: 0 1 auto;
  align-items: center;
  justify-content: flex-end;
  gap: var(--space-2);
  transition: flex-grow 460ms var(--ease-move);
}

.market-card-footer.is-progress .market-card-actions {
  flex: 1 1 var(--market-action-start, 70px);
}

.market-action-hit {
  display: flex;
  min-width: 0;
  height: 44px;
  margin-block: -4px;
  flex: 1 1 auto;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.market-action-hit:has(.market-action-btn:disabled) {
  cursor: not-allowed;
}

.market-action-btn {
  position: relative;
  display: inline-flex;
  min-width: 70px;
  height: 36px;
  box-sizing: border-box;
  flex: 1 1 auto;
  padding: 0 var(--space-5);
  align-items: center;
  justify-content: center;
  border: 1px solid transparent;
  border-radius: 999px;
  isolation: isolate;
  font-family: inherit;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color 260ms var(--ease-move),
    border-color 260ms var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    color 220ms var(--ease-move),
    transform var(--duration-micro) var(--ease-move);
}

.market-action-btn:focus-visible {
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.market-action-label {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  opacity: 1;
  transform: scale(1);
  transition:
    opacity 220ms 90ms var(--ease-enter),
    transform 220ms 90ms var(--ease-enter);
}

.market-action-btn.is-progress .market-action-label {
  opacity: 0;
  transform: scale(0.96);
  transition:
    opacity 120ms var(--ease-exit),
    transform 120ms var(--ease-exit);
}

.market-action-btn.is-install {
  background: var(--ant-color-primary);
  box-shadow: var(--elevation-1);
  color: #fff;
}

.market-action-btn.is-install:hover:not(:disabled) {
  background: var(--ant-color-primary-hover);
  box-shadow: var(--elevation-2);
  transform: translateY(-1px);
}

.market-action-btn.is-install:active:not(:disabled) {
  background: var(--ant-color-primary-active);
  box-shadow: var(--elevation-0);
  transform: translateY(1px);
}

.market-action-btn.is-update {
  border-color: var(--ant-color-primary-border);
  background: var(--ant-color-primary-bg);
  box-shadow: var(--elevation-0);
  color: var(--ant-color-primary);
}

.market-action-btn.is-update:hover:not(:disabled) {
  border-color: var(--ant-color-primary);
  background: var(--ant-color-primary);
  box-shadow: var(--elevation-1);
  color: #fff;
  transform: translateY(-1px);
}

.market-action-btn.is-update:active:not(:disabled) {
  box-shadow: var(--elevation-0);
  transform: translateY(1px);
}

.market-action-btn.is-installed {
  min-width: 80px;
  padding: 0 var(--space-4);
  border-color: var(--ant-color-border-secondary);
  background: var(--ant-color-fill-quaternary);
  box-shadow: var(--elevation-0);
  color: var(--ant-color-text-secondary);
  font-weight: 500;
}

.market-action-btn.is-installed:hover {
  border-color: var(--ant-color-primary-border);
  box-shadow: var(--elevation-1);
  color: var(--ant-color-primary);
  transform: translateY(-1px);
}

.market-action-btn.is-installed:active {
  box-shadow: var(--elevation-0);
  transform: translateY(1px);
}

.market-action-btn:disabled {
  box-shadow: var(--elevation-0);
  cursor: not-allowed;
  opacity: 0.55;
  transform: none;
}

.market-action-btn.is-progress {
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
  width: auto;
  padding: 0 calc(var(--space-5) + 1px);
  overflow: hidden;
  isolation: isolate;
  border: 0;
  border-radius: 999px;
  background: #fff;
  box-shadow: var(--elevation-1);
  color: var(--ant-color-primary-active);
}

.market-action-btn.is-progress::after {
  position: absolute;
  inset: 0;
  z-index: 3;
  border-radius: inherit;
  box-shadow: inset 0 0 0 1px
    color-mix(in srgb, var(--ant-color-primary) 26%, var(--ant-color-border-secondary));
  content: '';
  pointer-events: none;
  transition: box-shadow 220ms var(--ease-move);
}

.market-action-btn.is-progress:hover:not(:disabled) {
  background: #fff;
  box-shadow: var(--elevation-2);
  color: var(--ant-color-primary-active);
  transform: none;
}

.market-action-btn.is-progress:hover:not(:disabled)::after {
  box-shadow: inset 0 0 0 1px var(--ant-color-primary);
}

.market-action-btn.is-progress:active:not(:disabled) {
  box-shadow: var(--elevation-1);
  transform: none;
}

.market-action-btn.is-progress:disabled {
  opacity: 1;
  cursor: default;
  box-shadow: var(--elevation-1);
  transform: none;
}

.market-action-btn.is-progress.is-cancelling:disabled {
  cursor: progress;
}

.market-action-btn.is-progress.is-error {
  color: var(--ant-color-error);
}

.market-action-btn.is-progress.is-error::after {
  box-shadow: inset 0 0 0 1px
    color-mix(in srgb, var(--ant-color-error) 36%, var(--ant-color-border-secondary));
}

.market-action-btn.is-progress.is-error:hover:not(:disabled) {
  color: var(--ant-color-error);
}

.market-action-btn.is-progress.is-error:hover:not(:disabled)::after {
  box-shadow: inset 0 0 0 1px var(--ant-color-error);
}

.market-progress-fill {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  z-index: 0;
  width: var(--market-progress, 0%);
  background: linear-gradient(
    90deg,
    var(--ant-color-primary-active) 0%,
    var(--ant-color-primary) 58%,
    color-mix(in srgb, var(--ant-color-primary) 78%, #67c7ff) 100%
  );
  opacity: 0;
  pointer-events: none;
  transition:
    opacity 120ms var(--ease-exit),
    width 280ms var(--ease-enter);
}

.market-action-btn.is-progress .market-progress-fill {
  opacity: 1;
  transition:
    opacity 160ms var(--ease-enter),
    width 280ms var(--ease-enter);
}

.market-action-btn.is-progress:not(.is-indeterminate) .market-progress-fill {
  min-width: 2px;
}

.market-progress-shine {
  position: absolute;
  inset: 0;
  z-index: 0;
  overflow: hidden;
  border-radius: inherit;
  opacity: 0;
  pointer-events: none;
  clip-path: inset(0 calc(100% - var(--market-progress, 0%)) 0 0);
  transition:
    opacity 120ms var(--ease-exit),
    clip-path 280ms var(--ease-enter);
}

.market-progress-shine::before {
  position: absolute;
  inset: 0;
  width: 100%;
  background: linear-gradient(
    105deg,
    transparent 28%,
    rgba(255, 255, 255, 0.2) 48%,
    transparent 68%
  );
  content: '';
  transform: translateX(-100%);
  animation: market-progress-sheen 2.6s linear infinite;
  animation-play-state: paused;
}

.market-action-btn.is-progress .market-progress-shine {
  opacity: 1;
  transition:
    opacity 160ms var(--ease-enter),
    clip-path 280ms var(--ease-enter);
}

.market-action-btn.is-progress .market-progress-shine::before {
  animation-play-state: running;
}

.market-action-btn.is-progress.is-error .market-progress-fill {
  background: linear-gradient(
    90deg,
    var(--ant-color-error) 0%,
    color-mix(in srgb, var(--ant-color-error) 76%, #ffb4a8) 100%
  );
}

.market-progress-content {
  position: absolute;
  inset: 0;
  z-index: 1;
  display: flex;
  min-width: 0;
  box-sizing: border-box;
  padding: 0 calc(var(--space-5) + 1px);
  align-items: center;
  gap: var(--space-2);
  opacity: 0;
  pointer-events: none;
  transition: opacity 120ms var(--ease-exit);
}

.market-action-btn.is-progress .market-progress-content {
  opacity: 1;
  transition: opacity 200ms 60ms var(--ease-enter);
}

.market-progress-content--base {
  color: var(--ant-color-primary-active);
}

.market-progress-content.is-centered {
  justify-content: center;
}

.market-progress-content--filled {
  z-index: 2;
  color: #fff;
  clip-path: inset(0 calc(100% - var(--market-progress, 0%)) 0 0);
  transition:
    opacity 120ms var(--ease-exit),
    clip-path 280ms var(--ease-enter);
}

.market-action-btn.is-progress .market-progress-content--filled {
  transition:
    opacity 200ms 60ms var(--ease-enter),
    clip-path 280ms var(--ease-enter);
}

.market-action-btn.is-progress.is-error .market-progress-content--base {
  color: var(--ant-color-error);
}

.market-progress-spinner {
  width: 13px;
  height: 13px;
  box-sizing: border-box;
  flex-shrink: 0;
  border: 2px solid color-mix(in srgb, var(--ant-color-primary) 24%, transparent);
  border-top-color: var(--ant-color-primary);
  border-radius: 50%;
  animation: market-progress-spin 0.8s linear infinite;
}

.market-action-btn.is-progress.is-error .market-progress-spinner {
  border-color: color-mix(in srgb, var(--ant-color-error) 24%, transparent);
  border-top-color: var(--ant-color-error);
}

.market-progress-content--filled .market-progress-spinner {
  border-color: rgba(255, 255, 255, 0.36);
  border-top-color: #fff;
}

.market-progress-label {
  min-width: 0;
  flex: 0 1 auto;
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-progress-bytes {
  flex-shrink: 0;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  line-height: 20px;
  white-space: nowrap;
}

.market-progress-content--base .market-progress-bytes {
  color: var(--ant-color-text-secondary);
}

.market-progress-content--filled .market-progress-bytes {
  color: rgba(255, 255, 255, 0.86);
}

.market-progress-percent {
  flex-shrink: 0;
  margin-left: auto;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 700;
  line-height: 20px;
  white-space: nowrap;
}

.market-progress-content.is-centered .market-progress-percent {
  margin-left: 0;
}

@keyframes market-progress-sheen {
  from {
    transform: translateX(-100%);
  }

  to {
    transform: translateX(100%);
  }
}

@keyframes market-progress-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes market-card-reveal {
  from {
    opacity: 0;
    transform: translateY(4px);
  }

  to {
    opacity: 1;
    transform: translateY(0);
  }
}
</style>
