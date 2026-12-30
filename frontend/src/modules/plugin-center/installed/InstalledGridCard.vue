<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginOriginTag from '../components/PluginOriginTag.vue'
import PluginStatusTag from '../components/PluginStatusTag.vue'
import MarketTagList from '../components/MarketTagList.vue'
import PluginUpdateDot from '../components/PluginUpdateDot.vue'
import {
  joinSegments,
  toggleState,
  type InstalledPluginView,
  type LifecycleAction,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

/** 已安装网格卡片：沿用插件市场的卡片形象，主操作由“安装”改为“插件管理”。 */
const props = defineProps<{
  view: InstalledPluginView
  selectionMode?: boolean
  selected?: boolean
  selectable?: boolean
  manageable?: boolean
}>()
const emit = defineEmits<{
  details: []
  manage: []
  lifecycle: [action: LifecycleAction]
  'toggle-select': []
}>()

const { t } = useI18n()
const { lock } = usePluginCenter()

const toggle = computed(() => toggleState(props.view))
const runningAction = computed(() =>
  lock.current.value?.uid === props.view.uid ? lock.current.value.action : null
)
const switchDisabled = computed(
  () => lock.busy.value || !toggle.value.visible || !toggle.value.editable
)
const switchTooltip = computed(() => {
  if (props.view.core) return t('core.plugins.coreLockedHint')
  if (!toggle.value.visible || !toggle.value.editable)
    return t('core.plugins.toggleUnavailableHint')
  return undefined
})
const toggleEnabled = () => {
  if (switchDisabled.value) return
  emit('lifecycle', toggle.value.action)
}

const subtitleText = computed(() =>
  joinSegments([props.view.author, props.view.version ? `v${props.view.version}` : null])
)
const descriptionText = computed(() => props.view.error ?? props.view.description ?? '')
const canToggleSelection = computed(
  () => props.selectionMode && props.selectable !== false && !lock.busy.value
)

const toggleSelection = () => {
  if (!canToggleSelection.value) return
  emit('toggle-select')
}
const handleCardClick = () => {
  if (props.selectionMode) toggleSelection()
}
const handleBodyClick = () => {
  if (props.selectionMode) toggleSelection()
  else emit('details')
}
const handleBodyKeydown = (event: KeyboardEvent) => {
  if (event.key !== 'Enter' && event.key !== ' ') return
  event.preventDefault()
  handleBodyClick()
}
const handleCardKeydown = (event: KeyboardEvent) => {
  if (!props.selectionMode || event.target !== event.currentTarget) return
  if (event.key !== 'Enter' && event.key !== ' ') return
  event.preventDefault()
  toggleSelection()
}
</script>

<template>
  <article
    class="installed-grid-card"
    :class="{
      'is-selected': selected,
      'is-selection-mode': selectionMode,
      'is-selectable': canToggleSelection,
      'is-disabled': !view.enabled && !view.fault,
      'is-fault': view.fault,
    }"
    :role="selectionMode ? 'checkbox' : undefined"
    :aria-checked="selectionMode ? selected === true : undefined"
    :aria-disabled="selectionMode ? !canToggleSelection : undefined"
    :tabindex="selectionMode && canToggleSelection ? 0 : undefined"
    @click="handleCardClick"
    @keydown="handleCardKeydown"
  >
    <a-checkbox
      v-if="selectionMode"
      class="installed-grid-card-check"
      :checked="selected"
      :disabled="!selectable || lock.busy.value"
      :aria-label="t('core.plugins.batch.selectPlugin', { name: view.name })"
      @click.stop
      @change="emit('toggle-select')"
    />

    <a-tooltip v-if="!selectionMode" :title="switchTooltip">
      <span class="installed-grid-card-switch" @click.stop @keydown.stop>
        <a-switch
          size="small"
          :aria-label="`${view.name} ${t('core.plugins.attribute.enabled')}`"
          :checked="toggle.checked"
          :loading="runningAction === 'enable' || runningAction === 'disable'"
          :disabled="switchDisabled"
          @change="toggleEnabled"
        />
      </span>
    </a-tooltip>

    <div
      class="installed-grid-card-body"
      role="button"
      tabindex="0"
      @click.stop="handleBodyClick"
      @keydown="handleBodyKeydown"
    >
      <div class="installed-grid-card-head">
        <PluginAvatar :icon="view.icon" :size="40" />
        <div class="installed-grid-card-title">
          <div class="installed-grid-card-name-row">
            <strong class="installed-grid-card-name" :title="view.name">{{ view.name }}</strong>
            <PluginUpdateDot v-if="view.upgrade" />
            <PluginOriginTag :official="view.official" :local="view.local && !view.core" />
          </div>
          <div class="installed-grid-card-sub" :title="subtitleText || undefined">
            {{ subtitleText }}
          </div>
        </div>
      </div>

      <p
        class="installed-grid-card-description"
        :class="{ 'is-error': Boolean(view.error) }"
        :title="descriptionText || undefined"
      >
        {{ descriptionText }}
      </p>

      <div class="installed-grid-card-meta">
        <PluginStatusTag :status="view.status" />
        <span v-if="view.upgrade" class="installed-grid-card-update">
          {{ t('core.plugins.filter.update') }}
        </span>
      </div>
    </div>

    <div class="installed-grid-card-footer">
      <div class="installed-grid-card-tags">
        <MarketTagList :tags="view.tags.slice(0, 3)" />
      </div>
      <button
        v-if="!selectionMode && manageable"
        type="button"
        class="installed-grid-card-manage"
        :disabled="lock.busy.value"
        @click.stop="emit('manage')"
      >
        {{ t('core.plugins.managePlugin') }}
      </button>
    </div>
  </article>
</template>

<style scoped>
.installed-grid-card {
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
  transition:
    border-color var(--duration-micro) var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    transform var(--duration-micro) var(--ease-move),
    background-color var(--duration-micro) var(--ease-move);
}

.installed-grid-card:hover {
  border-color: var(--ant-color-primary-border);
  background: var(--elevation-surface-highlight);
  box-shadow: var(--elevation-2);
  transform: translateY(-1px);
}

.installed-grid-card.is-selected {
  border-color: var(--ant-color-primary);
  background: color-mix(in srgb, var(--ant-color-primary-bg) 52%, var(--ant-color-bg-container));
}

.installed-grid-card.is-selection-mode.is-selectable {
  cursor: pointer;
}

.installed-grid-card.is-selection-mode.is-selectable:hover .installed-grid-card-name {
  color: var(--ant-color-primary);
}

.installed-grid-card.is-selection-mode:focus-visible {
  border-radius: 16px;
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.installed-grid-card.is-disabled {
  opacity: 0.78;
}

.installed-grid-card.is-fault {
  border-color: var(--ant-color-error-border);
}

.installed-grid-card-check {
  position: absolute;
  top: 2px;
  right: 2px;
  z-index: 2;
  display: inline-flex;
  width: 44px;
  height: 44px;
  margin: 0;
  align-items: center;
  justify-content: center;
}

.installed-grid-card.is-selection-mode .installed-grid-card-head {
  padding-right: 44px;
}

.installed-grid-card-body {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: var(--space-2);
  cursor: pointer;
}

.installed-grid-card-body:focus-visible {
  border-radius: 8px;
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.installed-grid-card.is-selection-mode .installed-grid-card-body {
  cursor: inherit;
}

.installed-grid-card-head {
  display: flex;
  min-width: 0;
  padding-right: 52px;
  align-items: center;
  gap: var(--space-2);
}

.installed-grid-card-title {
  min-width: 0;
  flex: 1;
}

.installed-grid-card-name-row {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-2);
}

.installed-grid-card-name {
  overflow: hidden;
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-grid-card-body:hover .installed-grid-card-name {
  color: var(--ant-color-primary);
}

.installed-grid-card-sub {
  min-height: 20px;
  overflow: hidden;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.installed-grid-card-description {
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

.installed-grid-card-description.is-error {
  color: var(--ant-color-error);
}

.installed-grid-card-meta {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.installed-grid-card-update {
  display: inline-flex;
  height: 22px;
  padding: 0 var(--space-2);
  align-items: center;
  border-radius: 999px;
  background: var(--ant-color-error-bg);
  color: var(--ant-color-error);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
}

.installed-grid-card-footer {
  display: flex;
  min-height: 40px;
  margin-top: auto;
  padding-top: var(--space-4);
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}

.installed-grid-card-tags {
  display: flex;
  min-width: 0;
  flex: 1;
  overflow: hidden;
  align-items: center;
}

.installed-grid-card-tags :deep(.market-tag-list) {
  width: 100%;
}

.installed-grid-card-switch {
  position: absolute;
  /* 轨道与卡片头部（40px 头像 / 44px 标题区）的垂直中心对齐，而不是贴顶。 */
  top: calc(var(--space-5) + 14px);
  right: var(--space-5);
  z-index: 2;
  display: inline-flex;
  align-items: center;
}

/* 开关视觉保持 28×16，实际热区扩到 44×44，且与头部中心垂直对齐。 */
.installed-grid-card-switch :deep(.ant-switch) {
  position: relative;
}

.installed-grid-card-switch :deep(.ant-switch::after) {
  position: absolute;
  inset: -14px -8px;
  border-radius: 999px;
  content: '';
}

.installed-grid-card-manage {
  position: relative;
  display: inline-flex;
  min-width: 88px;
  height: 36px;
  box-sizing: border-box;
  flex: 0 0 auto;
  padding: 0 var(--space-4);
  align-items: center;
  justify-content: center;
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--ant-color-primary);
  box-shadow: var(--elevation-1);
  color: #fff;
  font-family: inherit;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color 260ms var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    transform var(--duration-micro) var(--ease-move);
}

.installed-grid-card-manage:hover:not(:disabled) {
  background: var(--ant-color-primary-hover);
  box-shadow: var(--elevation-2);
  transform: translateY(-1px);
}

.installed-grid-card-manage::after {
  position: absolute;
  inset: -5px 0;
  border-radius: inherit;
  content: '';
}

.installed-grid-card-manage:active:not(:disabled) {
  background: var(--ant-color-primary-active);
  box-shadow: var(--elevation-0);
  transform: translateY(1px);
}

.installed-grid-card-manage:focus-visible {
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.installed-grid-card-manage:disabled {
  box-shadow: var(--elevation-0);
  cursor: not-allowed;
  opacity: 0.55;
  transform: none;
}
</style>
