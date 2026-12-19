<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons-vue'
import { AppPage, PageHeader, PageSurface } from '@/components/ui'
import ApiRetryAlert from '@/components/ui/internal/ApiRetryAlert.vue'
import AppModal from '@/components/ui/AppModal.vue'
import PluginConflictPanel from '@/components/app/PluginConflictPanel.vue'
import { apiErrorMessage } from '@/utils/apiResult'
import { isRemoteWeb } from '@/utils/environment'
import InstalledPane from '@/views/pluginCenter/installed/InstalledPane.vue'
import MarketPane from '@/views/pluginCenter/market/MarketPane.vue'
import UpdatesPane from '@/views/pluginCenter/updates/UpdatesPane.vue'
import {
  INSTALLED_CATEGORY_FILTERS,
  INSTALLED_STATUS_FILTERS,
  collectMarketTags,
  type InstalledCategoryFilter,
  type InstalledStatusFilter,
} from '@/views/pluginCenter/pluginCenterModel'
import { providePluginCenter, type PluginCenterTab } from '@/views/pluginCenter/usePluginCenter'

/** 插件中心外壳：/plugins、/plugins/market、/plugins/updates 共用一个实例，页签跟随路由。 */
const ROUTE_BY_TAB: Record<PluginCenterTab, string> = {
  installed: 'Plugins',
  market: 'PluginMarket',
  updates: 'PluginUpdates',
}

const INSTALLED_CATEGORY_LABELS: Record<InstalledCategoryFilter, string> = {
  all: 'core.plugins.filter.all',
  core: 'core.plugins.group.core',
  specialized: 'core.plugins.group.specialized',
  extension: 'core.plugins.group.extension',
  local: 'core.plugins.group.local',
}

const INSTALLED_STATUS_LABELS: Record<InstalledStatusFilter, string> = {
  all: 'core.plugins.statusFilter.all',
  enabled: 'core.plugins.statusFilter.enabled',
  disabled: 'core.plugins.statusFilter.disabled',
  update: 'core.plugins.statusFilter.update',
  fault: 'core.plugins.statusFilter.fault',
}

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const center = providePluginCenter()
const {
  data,
  lock,
  installedQuery,
  installedCategory,
  installedStatus,
  marketQuery,
  marketTag,
  marketHideInstalled,
} = center
const {
  conflictFailure,
  previewBusy,
  canRetryPreview,
  closeConflict,
  retryConflict,
  previewUninstalls,
} = center.installation

const tab = computed<PluginCenterTab>(() =>
  route.name === 'PluginMarket'
    ? 'market'
    : route.name === 'PluginUpdates'
      ? 'updates'
      : 'installed'
)
const tabOptions = computed(() => [
  {
    value: 'installed',
    payload: {
      count: data.registry.loaded.value ? data.installed.value.length : null,
      accent: false,
    },
  },
  { value: 'market', payload: { count: null, accent: false } },
  {
    value: 'updates',
    payload: {
      count: data.updates.value.length || null,
      accent: data.updates.value.length > 0,
    },
  },
])
const selectTab = (value: string | number) => {
  const next = ROUTE_BY_TAB[value as PluginCenterTab]
  if (next && next !== route.name) void router.push({ name: next })
}
const activeTabIndex = computed(() =>
  tabOptions.value.findIndex(option => option.value === tab.value)
)

const query = computed({
  get: () => (tab.value === 'market' ? marketQuery.value : installedQuery.value),
  set: value => {
    if (tab.value === 'market') marketQuery.value = value
    else installedQuery.value = value
  },
})

const installedCategoryCounts = computed(() => {
  const counts: Record<InstalledCategoryFilter, number> = {
    all: data.installed.value.length,
    core: 0,
    specialized: 0,
    extension: 0,
    local: 0,
  }
  for (const view of data.installed.value) counts[view.category] += 1
  return counts
})
const installedCategoryOptions = computed(() =>
  INSTALLED_CATEGORY_FILTERS.filter(
    value => value === 'all' || installedCategoryCounts.value[value] > 0
  ).map(value => ({
    value,
    label: t(INSTALLED_CATEGORY_LABELS[value]),
    count: installedCategoryCounts.value[value],
    active: installedCategory.value === value,
    pick: () => (installedCategory.value = value),
  }))
)
watch(installedCategoryOptions, options => {
  if (
    installedCategory.value !== 'all' &&
    !options.some(option => option.value === installedCategory.value)
  ) {
    installedCategory.value = 'all'
  }
})
const installedStatusOptions = computed(() =>
  INSTALLED_STATUS_FILTERS.map(value => ({
    value,
    label: t(INSTALLED_STATUS_LABELS[value]),
  }))
)
const marketTagPool = computed(() =>
  marketHideInstalled.value
    ? data.market.value.filter(entry => !entry.installed)
    : data.market.value
)
const marketTagOptions = computed(() =>
  collectMarketTags(marketTagPool.value).map(item => ({
    value: item.tag,
    label: `${item.tag} (${item.count})`,
  }))
)
const filterTagOption = (input: string, option?: { label?: unknown; value?: unknown }) => {
  const needle = input.trim().toLowerCase()
  if (!needle) return true
  const text = String(option?.label ?? option?.value ?? '').toLowerCase()
  return text.includes(needle)
}
watch(marketTagOptions, options => {
  if (marketTag.value && !options.some(option => option.value === marketTag.value)) {
    marketTag.value = null
  }
})

const loading = computed(() => data.registry.loading.value || data.catalog.loading.value)
const loadError = computed(() =>
  tab.value === 'market'
    ? data.catalog.error.value
    : data.registry.error.value || data.catalog.error.value
)
const refresh = async () => {
  // 从发行目录检查更新（市场页签为刷新目录），再回读安装状态与可执行操作。
  try {
    if (await data.refreshCatalog())
      message.success(
        t(tab.value === 'market' ? 'core.plugins.marketRefreshed' : 'core.plugins.updatesChecked')
      )
  } catch (error) {
    message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
  }
}

watch(
  tab,
  current => {
    // 进入市场先显示本机目录，再从发行源刷新；慢网或失败时保留已有列表。
    if (current === 'market') void data.autoRefreshCatalog()
  },
  { immediate: true }
)
</script>

<template>
  <AppPage layout="fill" class="plugins-page">
    <PageHeader :title="t('core.plugins.title')">
      <template #actions>
        <a-button
          :loading="data.catalogRefreshing.value || loading"
          :disabled="lock.busy.value"
          @click="refresh"
          ><template #icon><ReloadOutlined /></template
          >{{
            t(tab === 'market' ? 'core.plugins.refreshCatalog' : 'core.plugins.checkUpdates')
          }}</a-button
        >
      </template>
    </PageHeader>
    <PageSurface>
      <div class="plugin-center">
        <div class="plugin-center-header">
          <!-- 自绘胶囊页签：选中态由路由决定，蓝色胶囊滑块带切换动画；不走分段控件内部动画，避免选中态空窗闪烁。 -->
          <div class="plugin-center-tabs-row">
            <div class="plugin-center-tabs" role="tablist" aria-label="plugin center tabs">
              <span
                class="plugin-center-tabs-thumb"
                :style="{ transform: `translateX(${activeTabIndex * 100}%)` }"
                aria-hidden="true"
              />
              <button
                v-for="option in tabOptions"
                :key="option.value"
                type="button"
                role="tab"
                class="plugin-center-tab-button"
                :class="{ 'is-active': tab === option.value }"
                :aria-selected="tab === option.value"
                @click="selectTab(option.value)"
              >
                <span class="plugin-center-tab">
                  <span>{{ t(`core.plugins.tab.${option.value}`) }}</span>
                  <span
                    v-if="option.payload.count !== null && option.payload.count !== undefined"
                    class="plugin-center-tab-badge"
                    :class="{ 'is-accent': option.payload.accent }"
                    >{{ option.payload.count }}</span
                  >
                </span>
              </button>
            </div>
          </div>

          <div v-if="tab !== 'updates'" class="plugin-center-toolbar">
            <div v-if="tab === 'installed'" class="plugin-center-filters">
              <button
                v-for="option in installedCategoryOptions"
                :key="option.value"
                type="button"
                class="plugin-filter-pill"
                :class="{ 'is-active': option.active }"
                :aria-pressed="option.active"
                @click="option.pick()"
              >
                <span>{{ option.label }}</span>
                <span class="plugin-filter-pill-count">{{ option.count }}</span>
              </button>
            </div>
            <div v-else class="plugin-center-filters">
              <a-select
                v-if="marketTagOptions.length"
                v-model:value="marketTag"
                size="middle"
                allow-clear
                show-search
                class="plugin-tag-select"
                :placeholder="t('core.plugins.filterByTag')"
                :filter-option="filterTagOption"
                :options="marketTagOptions"
              />
              <a-checkbox v-model:checked="marketHideInstalled" class="plugin-hide-installed">{{
                t('core.plugins.hideInstalled')
              }}</a-checkbox>
            </div>

            <div class="plugin-center-controls">
              <a-select
                v-if="tab === 'installed'"
                v-model:value="installedStatus"
                size="middle"
                class="plugin-status-select"
                :options="installedStatusOptions"
              />
              <a-input
                v-model:value="query"
                class="plugin-center-search"
                allow-clear
                :aria-label="
                  t(tab === 'market' ? 'core.plugins.searchMarket' : 'core.plugins.searchInstalled')
                "
                :placeholder="
                  t(tab === 'market' ? 'core.plugins.searchMarket' : 'core.plugins.searchInstalled')
                "
              >
                <template #prefix><SearchOutlined /></template>
              </a-input>
            </div>
          </div>
        </div>

        <ApiRetryAlert :error="loadError" :loading="loading" @retry="data.reload" />
        <a-alert
          v-if="isRemoteWeb"
          type="info"
          show-icon
          :message="t('core.plugins.remoteReadOnly')"
        />
        <InstalledPane v-if="tab === 'installed'" />
        <MarketPane v-else-if="tab === 'market'" />
        <UpdatesPane v-else @check-updates="refresh" />
      </div>
    </PageSurface>
    <AppModal
      :open="Boolean(conflictFailure)"
      :title="t('core.plugins.actionFailed')"
      footer="none"
      @cancel="closeConflict"
    >
      <template v-if="conflictFailure">
        <PluginConflictPanel
          :report="conflictFailure.report"
          :uninstall-choices="conflictFailure.preview?.choices"
          :changes="
            conflictFailure.preview && 'changes' in conflictFailure.preview
              ? conflictFailure.preview.changes
              : undefined
          "
          :request-preview="previewUninstalls"
          :busy="previewBusy"
          allow-cleared-selection
        />
        <a-alert
          v-if="conflictFailure.preview && 'availability' in conflictFailure.preview"
          type="info"
          :message="t('bootstrap.pluginConflict.runtimeUnsupported')"
        />
        <div class="conflict-actions">
          <a-button @click="closeConflict">{{ t('bootstrap.comp.close') }}</a-button>
          <a-button
            v-if="
              conflictFailure.report.retryable &&
              !(conflictFailure.preview && 'changes' in conflictFailure.preview)
            "
            :disabled="previewBusy"
            type="primary"
            @click="retryConflict"
          >
            {{
              t(
                canRetryPreview
                  ? 'bootstrap.pluginConflict.retryOriginalPreview'
                  : 'bootstrap.pluginConflict.retryInstall'
              )
            }}
          </a-button>
        </div>
      </template>
    </AppModal>
  </AppPage>
</template>

<style scoped>
.conflict-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}

/* 直角全宽布局：去掉页面外壳圆角，始终预留滚动条槽位，切换列表时宽度不跳动。 */
.plugins-page :deep(.page-surface) {
  border-radius: 0;
  scrollbar-gutter: stable;
}

.plugin-center {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 16px;
}

/* 无光影磨砂顶栏：52% 背景遮罩 + 24px 模糊，直角贴边铺满；下层内容从栏下穿过。 */
.plugin-center-header {
  position: sticky;
  top: -16px;
  z-index: 20;
  display: flex;
  margin: -16px -16px 0;
  padding: 12px 16px 10px;
  flex-direction: column;
  gap: 10px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
  background: color-mix(in srgb, var(--ant-color-bg-container) 52%, transparent);
  -webkit-backdrop-filter: blur(24px) saturate(1.1);
  backdrop-filter: blur(24px) saturate(1.1);
}

.plugin-center-tabs-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

/* 胶囊页签：三等分按钮 + 蓝色滑块跟随选中项平移。 */
.plugin-center-tabs {
  position: relative;
  display: grid;
  width: 300px;
  max-width: 100%;
  padding: 4px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  border-radius: 999px;
  background: var(--ant-color-fill-tertiary);
}

.plugin-center-tabs-thumb {
  position: absolute;
  top: 4px;
  bottom: 4px;
  left: 4px;
  width: calc((100% - 8px) / 3);
  border-radius: 999px;
  background: var(--ant-color-primary);
  transition: transform 0.28s cubic-bezier(0.22, 0.61, 0.36, 1);
  will-change: transform;
}

.plugin-center-tab-button {
  position: relative;
  z-index: 1;
  display: inline-flex;
  padding: 5px 10px;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  font-weight: 500;
  line-height: 20px;
  cursor: pointer;
  transition: color 0.2s;
}

.plugin-center-tab-button:hover {
  color: var(--ant-color-text);
}

.plugin-center-tab-button.is-active {
  color: #fff;
}

.plugin-center-tab-button:focus-visible {
  border-radius: 999px;
  outline: 2px solid var(--ant-color-primary-border);
  outline-offset: 2px;
}

.plugin-center-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.plugin-center-tab-badge {
  display: inline-flex;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 1;
}

.plugin-center-tab-button.is-active .plugin-center-tab-badge {
  background: rgb(255 255 255 / 22%);
  color: #fff;
}

.plugin-center-toolbar {
  display: flex;
  padding-top: 10px;
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.plugin-center-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.plugin-filter-pill {
  display: inline-flex;
  padding: 4px 12px;
  align-items: center;
  gap: 5px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--ant-color-fill-tertiary);
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  font-weight: 500;
  line-height: 20px;
  cursor: pointer;
  transition:
    background-color 0.18s,
    color 0.18s,
    border-color 0.18s;
}

.plugin-filter-pill-count {
  font-family: var(--font-monospace);
  font-size: 11px;
  opacity: 0.72;
}

.plugin-filter-pill:hover {
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text);
}

.plugin-filter-pill.is-active {
  border-color: var(--ant-color-primary);
  background: var(--ant-color-primary);
  color: #fff;
}

.plugin-filter-pill.is-active .plugin-filter-pill-count {
  opacity: 0.86;
}

.plugin-center-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-left: auto;
}

.plugin-status-select {
  min-width: 132px;
}

.plugin-tag-select {
  min-width: 160px;
}

.plugin-status-select :deep(.ant-select-selector),
.plugin-tag-select :deep(.ant-select-selector) {
  border-radius: 999px !important;
}

.plugin-hide-installed {
  white-space: nowrap;
}

/* 搜索框胶囊化。 */
.plugin-center-search.ant-input-affix-wrapper,
.plugin-center-search :deep(.ant-input-affix-wrapper) {
  width: 260px;
  max-width: 100%;
  padding-inline: 12px;
  border-radius: 999px;
}

.plugin-center-search.ant-input-affix-wrapper {
  border-radius: 999px;
}

@media (max-width: 640px) {
  .plugin-center-controls {
    width: 100%;
    margin-left: 0;
  }

  .plugin-center-search.ant-input-affix-wrapper,
  .plugin-center-search :deep(.ant-input-affix-wrapper) {
    flex: 1 1 180px;
    width: auto;
  }
}
</style>
