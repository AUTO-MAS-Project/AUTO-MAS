<script setup lang="ts">
/**
 * 「已安装」页签：顶部一键更新与可展开更新详情，批量管理模式，
 * 以及按插件主标签可折叠分组的紧凑卡片网格。
 */
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import {
  AppstoreOutlined,
  CheckCircleOutlined,
  CloudDownloadOutlined,
  DeleteOutlined,
  DownOutlined,
  PauseCircleOutlined,
  RightOutlined,
  UnorderedListOutlined,
  UpOutlined,
} from '@ant-design/icons-vue'
import { SegmentedControl } from '@/shared/ui'
import PluginDetailModal from '../components/PluginDetailModal.vue'
import PluginEmptyState from '../components/PluginEmptyState.vue'
import {
  MARKET_CARD_GAP,
  groupInstalled,
  installPhaseLabelKey,
  isInstallPhaseActive,
  matchesInstalledStatus,
  matchesInstalledTag,
  matchesSearch,
  showPluginSettingsEntry,
  type InstalledPluginView,
  type MarketEntryView,
} from '../pluginCenterModel'
import { primaryTagLabel, type MarketPrimaryTagId } from '../pluginMarketTags'
import { usePluginCenter, type InstalledViewMode } from '../usePluginCenter'
import { restartTask, updateAllState } from '../updates/updatesModel'
import { useMarketGrid } from '../market/useMarketGrid'
import InstalledGridCard from './InstalledGridCard.vue'
import InstalledRow from './InstalledRow.vue'
import InstalledUpdatesPanel from './InstalledUpdatesPanel.vue'
import LifecycleGuardDialog from './LifecycleGuardDialog.vue'
import {
  batchDisableTargets,
  batchEnableTargets,
  batchUninstallTargets,
  batchUpdateTargets,
  canBatchSelect,
} from './installedModel'
import { useInstalledActions } from './useInstalledActions'

const SKELETON_CARDS = 4

const { t, locale } = useI18n()
const router = useRouter()
const {
  data,
  installation,
  lock,
  installedQuery,
  installedTag,
  installedStatus,
  installedViewMode,
} = usePluginCenter()
const actions = useInstalledActions()

const groupLabel = (tagId: MarketPrimaryTagId) => primaryTagLabel(tagId, locale.value)
const collapsed = reactive<Record<string, boolean>>({})
const toggleGroup = (tagId: MarketPrimaryTagId) => {
  collapsed[tagId] = !collapsed[tagId]
}

// 详情跟随列表回读：记录 uid，卸载/消失时自动关闭弹窗。
const detailUid = ref<string | null>(null)
const detailView = computed(
  () => data.installed.value.find(view => view.uid === detailUid.value) ?? null
)
const viewMode = installedViewMode
const viewModeOptions: { value: InstalledViewMode }[] = [{ value: 'grid' }, { value: 'list' }]
const gridContainer = ref<HTMLElement | null>(null)
const openDetails = (uid: string) => {
  if (batchMode.value) return
  detailUid.value = uid
}
const canManage = (view: InstalledPluginView) =>
  showPluginSettingsEntry(view, data.settingsVisibility(view))
const managePlugin = (view: InstalledPluginView) => {
  if (batchMode.value || !canManage(view)) return
  void router.push({ name: 'PluginSettings', params: { pluginId: view.uid } })
}

const firstLoad = computed(() => data.registry.loading.value && !data.registry.loaded.value)
const unfiltered = computed(
  () => !installedTag.value && installedStatus.value === 'all' && !installedQuery.value.trim()
)
const groups = computed(() =>
  groupInstalled(
    data.installed.value.filter(
      view =>
        matchesInstalledTag(view, installedTag.value) &&
        matchesInstalledStatus(view, installedStatus.value) &&
        matchesSearch(view, installedQuery.value)
    )
  )
)
/** 读取失败且从没拿到过列表时只显示外壳的失败条，不伪装成没有插件。 */
const empty = computed<'none' | 'noMatch' | 'onlyCore' | null>(() => {
  if (!data.registry.loaded.value) return null
  const installed = data.installed.value
  if (!installed.length) return data.registry.error.value ? null : 'none'
  if (!groups.value.length) return 'noMatch'
  return unfiltered.value && installed.every(view => view.core) ? 'onlyCore' : null
})
/** 只有能对上托管类型的专项才用得上用量；没有这类插件时读取失败不打扰。 */
const usageFailed = computed(
  () => data.usageSource.value.state === 'error' && data.installed.value.some(view => view.binding)
)

// ---------- 更新概览与可展开更新详情 ----------

const updates = computed(() => data.updates.value)
const installedCount = computed(() => data.installed.value.length)
const showOverview = computed(() => data.registry.loaded.value && installedCount.value > 0)
const updateOverview = computed(() => updateAllState(updates.value))
const updatingAll = ref(false)
const updateDetailsOpen = ref(false)
const activeUpdateCount = computed(
  () =>
    updates.value.filter(item => isInstallPhaseActive(installation.taskOf(item.entry.uid)?.phase))
      .length
)
const updateDetailsAvailable = computed(
  () => updates.value.length > 0 || activeUpdateCount.value > 0
)
watch(activeUpdateCount, count => {
  if (count > 0) updateDetailsOpen.value = true
})

const runUpdateAll = async () => {
  if (updatingAll.value || lock.busy.value || !updateOverview.value.targets.length) return
  updateDetailsOpen.value = true
  updatingAll.value = true
  try {
    await installation.installSequence(updateOverview.value.targets)
  } finally {
    updatingAll.value = false
  }
}
const runUpdateOne = (entry: MarketEntryView) => {
  updateDetailsOpen.value = true
  void installation.install(entry.document)
}

const restarting = computed(() => restartTask(installation.active.value))
const restartName = computed(() => {
  const task = restarting.value
  if (!task) return null
  return (
    data.market.value.find(entry => entry.uid === task.uid)?.name ??
    data.installed.value.find(view => view.upgrade?.uid === task.uid)?.name ??
    task.pluginId
  )
})
const restartText = computed(() => {
  const task = restarting.value
  if (!task) return ''
  if (task.cancelling) return t('core.plugins.installCancelling')
  if (task.phase === 'restarting' && task.detail) return task.detail
  return t(installPhaseLabelKey(task.phase, task.upgrade))
})

// ---------- 批量管理 ----------

const batchMode = ref(false)
const selectedUids = ref<Set<string>>(new Set())
const batchAction = ref<'update' | 'enable' | 'disable' | 'uninstall' | null>(null)
const batchBusy = computed(() => batchAction.value !== null || lock.busy.value)

const visibleViews = computed(() => groups.value.flatMap(group => group.views))
const gridColumns = useMarketGrid(
  gridContainer,
  computed(() => visibleViews.value.length)
)
const gridStyle = computed(() => ({
  gridTemplateColumns: `repeat(${gridColumns.value}, minmax(0, 1fr))`,
  gap: `${MARKET_CARD_GAP}px`,
}))
const selectableViews = computed(() => visibleViews.value.filter(canBatchSelect))
const canBatchManage = computed(() => data.installed.value.some(canBatchSelect))
const selectedViews = computed(() =>
  data.installed.value.filter(view => selectedUids.value.has(view.uid) && canBatchSelect(view))
)
const selectedUpdateTargets = computed(() => batchUpdateTargets(selectedViews.value))
const selectedEnableTargets = computed(() => batchEnableTargets(selectedViews.value))
const selectedDisableTargets = computed(() => batchDisableTargets(selectedViews.value))
const selectedUninstallTargets = computed(() => batchUninstallTargets(selectedViews.value))
const allSelectableSelected = computed(
  () =>
    selectableViews.value.length > 0 &&
    selectableViews.value.every(view => selectedUids.value.has(view.uid))
)
const someSelectableSelected = computed(
  () => selectedViews.value.length > 0 && !allSelectableSelected.value
)

const toggleBatchMode = () => {
  batchMode.value = !batchMode.value
  if (batchMode.value) detailUid.value = null
  else selectedUids.value = new Set()
}
const toggleSelected = (uid: string) => {
  const next = new Set(selectedUids.value)
  if (next.has(uid)) next.delete(uid)
  else next.add(uid)
  selectedUids.value = next
}
const toggleSelectAll = () => {
  const next = new Set(selectedUids.value)
  if (allSelectableSelected.value) {
    for (const view of selectableViews.value) next.delete(view.uid)
  } else {
    for (const view of selectableViews.value) next.add(view.uid)
  }
  selectedUids.value = next
}
// 筛选、搜索或数据回读后，自动移除不再可见或不再可选的勾选项。
watch(selectableViews, views => {
  const allowed = new Set(views.map(view => view.uid))
  const next = new Set([...selectedUids.value].filter(uid => allowed.has(uid)))
  if (next.size !== selectedUids.value.size || [...next].some(uid => !selectedUids.value.has(uid)))
    selectedUids.value = next
})

const runBatchUpdate = async () => {
  if (batchBusy.value || !selectedUpdateTargets.value.length) return
  batchAction.value = 'update'
  updateDetailsOpen.value = true
  try {
    const result = await installation.installSequence(
      selectedUpdateTargets.value.map(entry => entry.document)
    )
    if (result.succeeded.length) selectedUids.value = new Set()
  } finally {
    batchAction.value = null
  }
}
const runBatchEnable = async () => {
  if (batchBusy.value || !selectedEnableTargets.value.length) return
  batchAction.value = 'enable'
  try {
    if (await actions.batchEnable(selectedEnableTargets.value)) selectedUids.value = new Set()
  } finally {
    batchAction.value = null
  }
}
const runBatchDisable = async () => {
  if (batchBusy.value || !selectedDisableTargets.value.length) return
  batchAction.value = 'disable'
  try {
    if (await actions.batchDisable(selectedDisableTargets.value)) selectedUids.value = new Set()
  } finally {
    batchAction.value = null
  }
}
const runBatchUninstall = async () => {
  if (batchBusy.value || !selectedUninstallTargets.value.length) return
  batchAction.value = 'uninstall'
  try {
    if (await actions.batchUninstall(selectedUninstallTargets.value)) selectedUids.value = new Set()
  } finally {
    batchAction.value = null
  }
}

const goMarket = () => router.push({ name: 'PluginMarket' })
const resetInstalledFilters = () => {
  installedTag.value = null
  installedStatus.value = 'all'
  installedQuery.value = ''
}
const handleDrawerInstall = (entry: MarketEntryView) => {
  void installation.install(entry.document)
}
</script>

<template>
  <div class="installed-pane">
    <a-alert
      v-if="usageFailed"
      type="warning"
      show-icon
      :message="t('core.plugins.usageLoadFailed')"
    >
      <template #action>
        <a-button size="small" :loading="data.usage.loading.value" @click="actions.retryUsage">{{
          t('core.common.retry')
        }}</a-button>
      </template>
    </a-alert>

    <div v-if="firstLoad" class="installed-grid" aria-busy="true">
      <div v-for="index in SKELETON_CARDS" :key="index" class="installed-skeleton-card">
        <a-skeleton active :avatar="{ shape: 'square', size: 40 }" :paragraph="{ rows: 1 }" />
      </div>
    </div>

    <template v-else>
      <a-alert
        v-if="restarting"
        :type="restarting.phase === 'restarting' ? 'info' : 'warning'"
        show-icon
        role="status"
      >
        <template #message>
          <span class="installed-restart">
            <strong v-if="restartName">{{ restartName }}</strong>
            <span>{{ restartText }}</span>
          </span>
        </template>
      </a-alert>

      <div v-if="showOverview" class="installed-overview-sticky">
        <div class="installed-overview">
          <div class="installed-overview-summary">
            <span class="installed-overview-title">{{
              t('core.plugins.installedSummary', { count: installedCount })
            }}</span>
            <span v-if="updates.length" class="installed-overview-pill is-update">
              {{ t('core.plugins.updates.availableShort', { count: updates.length }) }}
            </span>
            <span
              v-else-if="data.catalog.loaded.value && installedCount"
              class="installed-overview-pill"
              >{{ t('core.plugins.updates.upToDate') }}</span
            >
          </div>
          <div class="installed-overview-actions">
            <SegmentedControl
              v-model:value="viewMode"
              class="installed-view-toggle"
              :options="viewModeOptions"
              :min-option-width="76"
            >
              <template #label="{ value }">
                <span class="installed-view-option">
                  <UnorderedListOutlined v-if="value === 'list'" />
                  <AppstoreOutlined v-else />
                  <span>{{ t(`core.plugins.view.${value}`) }}</span>
                </span>
              </template>
            </SegmentedControl>
            <a-button
              v-if="updateDetailsAvailable"
              :aria-expanded="updateDetailsOpen"
              @click="updateDetailsOpen = !updateDetailsOpen"
            >
              {{
                t(
                  updateDetailsOpen
                    ? 'core.plugins.updates.hideDetails'
                    : 'core.plugins.updates.details'
                )
              }}
              <UpOutlined v-if="updateDetailsOpen" />
              <DownOutlined v-else />
            </a-button>
            <a-button
              v-if="updates.length && updateOverview.targets.length"
              type="primary"
              :loading="updatingAll"
              :disabled="updatingAll || lock.busy.value || !updateOverview.editable"
              @click="runUpdateAll"
            >
              {{ t('core.plugins.updates.oneClick') }} ({{ updateOverview.targets.length }})
            </a-button>
            <a-button v-if="canBatchManage" @click="toggleBatchMode">
              {{ t(batchMode ? 'core.plugins.batch.done' : 'core.plugins.batch.manage') }}
            </a-button>
          </div>
        </div>
      </div>

      <InstalledUpdatesPanel
        v-if="updateDetailsOpen && updates.length"
        :updates="updates"
        @update="runUpdateOne"
      />

      <div v-if="batchMode && canBatchManage" class="installed-batch-bar">
        <div class="installed-batch-select">
          <a-checkbox
            :checked="allSelectableSelected"
            :indeterminate="someSelectableSelected"
            :disabled="!selectableViews.length || batchBusy"
            @change="toggleSelectAll"
            >{{ t('core.plugins.batch.selectAll') }}</a-checkbox
          >
          <span class="installed-batch-count">{{
            t('core.plugins.batch.selected', { count: selectedViews.length })
          }}</span>
        </div>
        <div class="installed-batch-actions">
          <a-button
            class="installed-batch-btn is-update"
            :loading="batchAction === 'update'"
            :disabled="!selectedUpdateTargets.length || (batchBusy && batchAction !== 'update')"
            @click="runBatchUpdate"
          >
            <template #icon><CloudDownloadOutlined /></template>
            <span class="installed-batch-btn-label">{{ t('core.plugins.batch.update') }}</span>
            <span class="installed-batch-btn-count">{{ selectedUpdateTargets.length }}</span>
          </a-button>
          <a-button
            class="installed-batch-btn is-enable"
            :loading="batchAction === 'enable'"
            :disabled="!selectedEnableTargets.length || (batchBusy && batchAction !== 'enable')"
            @click="runBatchEnable"
          >
            <template #icon><CheckCircleOutlined /></template>
            <span class="installed-batch-btn-label">{{ t('core.plugins.batch.enable') }}</span>
            <span class="installed-batch-btn-count">{{ selectedEnableTargets.length }}</span>
          </a-button>
          <a-button
            class="installed-batch-btn is-disable"
            :loading="batchAction === 'disable'"
            :disabled="!selectedDisableTargets.length || (batchBusy && batchAction !== 'disable')"
            @click="runBatchDisable"
          >
            <template #icon><PauseCircleOutlined /></template>
            <span class="installed-batch-btn-label">{{ t('core.plugins.batch.disable') }}</span>
            <span class="installed-batch-btn-count">{{ selectedDisableTargets.length }}</span>
          </a-button>
          <a-button
            class="installed-batch-btn is-uninstall"
            :loading="batchAction === 'uninstall'"
            :disabled="
              !selectedUninstallTargets.length || (batchBusy && batchAction !== 'uninstall')
            "
            @click="runBatchUninstall"
          >
            <template #icon><DeleteOutlined /></template>
            <span class="installed-batch-btn-label">{{ t('core.plugins.batch.uninstall') }}</span>
            <span class="installed-batch-btn-count">{{ selectedUninstallTargets.length }}</span>
          </a-button>
        </div>
      </div>

      <div ref="gridContainer" class="installed-groups">
        <div v-if="viewMode === 'grid'" class="installed-grid is-grid-view" :style="gridStyle">
          <InstalledGridCard
            v-for="view in visibleViews"
            :key="view.uid"
            :view="view"
            :selection-mode="batchMode"
            :selected="selectedUids.has(view.uid)"
            :selectable="canBatchSelect(view)"
            :manageable="canManage(view)"
            @details="openDetails(view.uid)"
            @manage="managePlugin(view)"
            @lifecycle="action => actions.request(view, action)"
            @toggle-select="toggleSelected(view.uid)"
          />
        </div>
        <template v-else>
          <section v-for="group in groups" :key="group.tagId" class="installed-group">
            <button
              type="button"
              class="installed-group-header"
              :aria-expanded="!collapsed[group.tagId]"
              @click="toggleGroup(group.tagId)"
            >
              <RightOutlined v-if="collapsed[group.tagId]" class="installed-group-chevron" />
              <DownOutlined v-else class="installed-group-chevron" />
              <span class="installed-group-title">{{ groupLabel(group.tagId) }}</span>
              <span class="installed-group-count">{{ group.views.length }}</span>
            </button>

            <div v-show="!collapsed[group.tagId]" class="installed-grid">
              <InstalledRow
                v-for="view in group.views"
                :key="view.uid"
                :view="view"
                :selection-mode="batchMode"
                :selected="selectedUids.has(view.uid)"
                :selectable="canBatchSelect(view)"
                @details="openDetails(view.uid)"
                @lifecycle="action => actions.request(view, action)"
                @upgrade="actions.upgrade(view)"
                @toggle-select="toggleSelected(view.uid)"
              />
            </div>
          </section>
        </template>
      </div>

      <PluginEmptyState
        v-if="empty"
        :title="
          empty === 'noMatch'
            ? t('core.plugins.noMatchTitle')
            : t(empty === 'none' ? 'core.plugins.empty' : 'core.plugins.onlyCore')
        "
        :description="empty === 'noMatch' ? t('core.plugins.noMatchDesc') : undefined"
      >
        <a-button v-if="empty === 'noMatch'" type="primary" @click="resetInstalledFilters">{{
          t('core.plugins.showAllInstalled')
        }}</a-button>
        <a-button v-else type="primary" @click="goMarket">{{
          t('core.plugins.goMarket')
        }}</a-button>
      </PluginEmptyState>
    </template>

    <PluginDetailModal
      :view="detailView"
      @close="detailUid = null"
      @lifecycle="(view, action) => actions.request(view, action)"
      @install="handleDrawerInstall"
    />

    <LifecycleGuardDialog
      :view="actions.guardView.value"
      :action="actions.guardAction.value"
      :decision="actions.guardDecision.value"
      :usage-loading="data.usage.loading.value"
      @close="actions.closeGuard"
      @retry="actions.retryUsage"
    />
  </div>
</template>

<style scoped>
.installed-pane {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 20px;
}

.installed-restart {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 8px;
}

.installed-overview-sticky {
  position: sticky;
  top: calc(var(--plugin-center-header-height, 120px) - var(--app-page-content-padding));
  z-index: 3;
  margin-inline: calc(-1 * var(--app-page-content-padding));
  padding-inline: var(--app-page-content-padding);
  background: var(--app-appearance-surface-bg, var(--ant-color-bg-container));
}

:global(html.appearance-background-custom) .installed-overview-sticky {
  -webkit-backdrop-filter: blur(20px) saturate(1.2);
  backdrop-filter: blur(20px) saturate(1.2);
}

.installed-overview {
  display: flex;
  padding: 12px 16px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
}

.installed-overview-summary {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.installed-overview-title {
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
}

.installed-overview-pill {
  display: inline-flex;
  height: 22px;
  padding: 0 8px;
  align-items: center;
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 1;
}

.installed-overview-pill.is-update {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-weight: 500;
}

.installed-overview-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.installed-overview-actions :deep(.ant-btn) {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.installed-overview-actions :deep(.ant-btn::after) {
  position: absolute;
  inset: -8px 0;
  border-radius: inherit;
  content: '';
}

.installed-view-option {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  line-height: 1;
}

.installed-view-option :deep(.anticon) {
  font-size: 12px;
}

.installed-batch-bar {
  display: flex;
  padding: 10px 12px;
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 12px;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  background: var(--ant-color-primary-bg);
  box-shadow: var(--elevation-1);
}

.installed-batch-select {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.installed-batch-select :deep(.ant-checkbox-wrapper) {
  position: relative;
}

.installed-batch-select :deep(.ant-checkbox-wrapper::after) {
  position: absolute;
  inset: -11px 0;
  display: block;
  width: auto;
  max-width: none;
  height: auto;
  clear: none;
  content: '';
}

.installed-batch-count {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 18px;
}

.installed-batch-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}

/* 批量操作按钮：胶囊形 + 语义图标 + 独立数量徽标，未选中任何插件时也保持干净的禁用态。 */
.installed-batch-actions :deep(.installed-batch-btn) {
  position: relative;
  display: inline-flex;
  height: 32px;
  padding: 0 10px 0 12px;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 999px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  transition:
    background-color var(--duration-micro) var(--ease-move),
    border-color var(--duration-micro) var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    color var(--duration-micro) var(--ease-move),
    transform var(--duration-micro) var(--ease-move);
}

.installed-batch-actions :deep(.installed-batch-btn::after) {
  position: absolute;
  inset: -8px 0;
  border-radius: 999px;
  content: '';
}

.installed-batch-actions :deep(.installed-batch-btn .ant-btn-icon) {
  display: inline-flex;
  align-items: center;
  font-size: 14px;
  line-height: 1;
}

.installed-batch-actions :deep(.installed-batch-btn:focus-visible) {
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: var(--space-1);
}

.installed-batch-btn-label {
  white-space: nowrap;
}

.installed-batch-btn-count {
  display: inline-flex;
  min-width: 20px;
  height: 20px;
  padding: 0 6px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: color-mix(in srgb, currentColor 12%, transparent);
  font-family: inherit;
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1;
  transition:
    background-color var(--duration-micro) var(--ease-move),
    color var(--duration-micro) var(--ease-move);
}

/* 更新：有可更新项时作为主操作使用实心主色。 */
.installed-batch-actions :deep(.installed-batch-btn.is-update:not(:disabled)) {
  border-color: transparent;
  background: var(--ant-color-primary);
  box-shadow: var(--elevation-1);
  color: #fff;
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-update:not(:disabled) .installed-batch-btn-count) {
  background: rgb(255 255 255 / 22%);
  color: #fff;
}

/* 启用 / 停用 / 卸载：各自使用语义色浅底，有可选项时一眼可辨。 */
.installed-batch-actions :deep(.installed-batch-btn.is-enable:not(:disabled)) {
  border-color: var(--ant-color-success-border);
  background: var(--ant-color-success-bg);
  color: color-mix(in srgb, var(--ant-color-success) 78%, var(--ant-color-text));
}

.installed-batch-actions :deep(.installed-batch-btn.is-disable:not(:disabled)) {
  border-color: var(--ant-color-warning-border);
  background: var(--ant-color-warning-bg);
  color: color-mix(in srgb, var(--ant-color-warning) 64%, var(--ant-color-text));
}

.installed-batch-actions :deep(.installed-batch-btn.is-uninstall:not(:disabled)) {
  border-color: var(--ant-color-error-border);
  background: var(--ant-color-error-bg);
  color: var(--ant-color-error);
}

/* 悬停 / 按下：仅对可点击状态生效，禁用态不位移不浮起。 */
.installed-batch-actions :deep(.installed-batch-btn:not(:disabled):not(.ant-btn-loading):hover) {
  box-shadow: var(--elevation-2);
  transform: translateY(-1px);
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-update:not(:disabled):not(.ant-btn-loading):hover) {
  background: var(--ant-color-primary-hover);
  color: #fff;
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-enable:not(:disabled):not(.ant-btn-loading):hover) {
  border-color: var(--ant-color-success);
  background: var(--ant-color-success-bg-hover);
  color: color-mix(in srgb, var(--ant-color-success) 78%, var(--ant-color-text));
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-disable:not(:disabled):not(.ant-btn-loading):hover) {
  border-color: var(--ant-color-warning);
  background: var(--ant-color-warning-bg-hover);
  color: color-mix(in srgb, var(--ant-color-warning) 64%, var(--ant-color-text));
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-uninstall:not(:disabled):not(.ant-btn-loading):hover) {
  border-color: var(--ant-color-error);
  background: var(--ant-color-error-bg-hover);
  color: var(--ant-color-error);
}

.installed-batch-actions :deep(.installed-batch-btn:not(:disabled):not(.ant-btn-loading):active) {
  box-shadow: var(--elevation-0);
  transform: translateY(0);
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-update:not(:disabled):not(.ant-btn-loading):active) {
  background: var(--ant-color-primary-active);
}

.installed-batch-actions
  :deep(.installed-batch-btn.is-enable:not(:disabled):not(.ant-btn-loading):active),
.installed-batch-actions
  :deep(.installed-batch-btn.is-disable:not(:disabled):not(.ant-btn-loading):active),
.installed-batch-actions
  :deep(.installed-batch-btn.is-uninstall:not(:disabled):not(.ant-btn-loading):active) {
  background: var(--ant-color-bg-container);
}

/* 禁用态：去掉重灰底和投影，用轻透明白底 + 弱化图标，保持按钮形状可读。 */
.installed-batch-actions :deep(.installed-batch-btn:disabled),
.installed-batch-actions :deep(.installed-batch-btn.ant-btn-disabled) {
  border-color: var(--ant-color-border-secondary);
  background: color-mix(in srgb, var(--ant-color-bg-container) 68%, transparent);
  box-shadow: none;
  color: var(--ant-color-text-tertiary);
  cursor: not-allowed;
  transform: none;
}

.installed-batch-actions :deep(.installed-batch-btn:disabled .ant-btn-icon) {
  color: var(--ant-color-text-quaternary);
}

.installed-batch-actions :deep(.installed-batch-btn:disabled .installed-batch-btn-count) {
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-tertiary);
}

.installed-groups {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 28px;
}

.installed-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.installed-group-header {
  position: relative;
  display: inline-flex;
  width: fit-content;
  padding: 2px 4px;
  align-items: center;
  gap: 8px;
  border: 0;
  border-radius: 6px;
  background: none;
  color: var(--ant-color-text);
  cursor: pointer;
  transition: color 0.15s;
}

.installed-group-header:hover {
  color: var(--ant-color-primary);
}

.installed-group-header::after {
  position: absolute;
  inset: -10px -8px;
  border-radius: 8px;
  content: '';
}

.installed-group-chevron {
  color: var(--ant-color-text-tertiary);
  font-size: 11px;
}

.installed-group-title {
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
}

.installed-group-count {
  display: inline-flex;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 1;
}

.installed-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 380px), 1fr));
  gap: 12px;
}

.installed-skeleton-card {
  padding: 14px 16px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  box-shadow: var(--elevation-1);
}
</style>
