<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons-vue'
import { AppPage, PageHeader, PageSurface } from '@/shared/ui'
import ApiRetryAlert from '@/shared/components/ApiRetryAlert.vue'
import AppModal from '@/shared/ui/AppModal.vue'
import PluginBatchDialog from './components/PluginBatchDialog.vue'
import PluginConflictPanel from '@/platform/plugins/PluginConflictPanel.vue'
import { apiErrorMessage } from '@/platform/api/apiResult'
import { isRemoteWeb } from '@/platform/runtime/environment'
import InstalledPane from '@/modules/plugin-center/installed/InstalledPane.vue'
import MarketPane from '@/modules/plugin-center/market/MarketPane.vue'
import UpdatesPane from '@/modules/plugin-center/updates/UpdatesPane.vue'
import {
  INSTALLED_CATEGORY_FILTERS,
  INSTALLED_STATUS_FILTERS,
  collectMarketTags,
  type InstalledCategoryFilter,
  type InstalledStatusFilter,
} from '@/modules/plugin-center/pluginCenterModel'
import { providePluginCenter, type PluginCenterTab } from '@/modules/plugin-center/usePluginCenter'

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
  batch,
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
          v-if="
            batch.available.value &&
            (batch.count.value ||
              batch.running.value ||
              ['done', 'rolled_back'].includes(batch.state.value.phase))
          "
          type="primary"
          @click="batch.open.value = true"
        >
          {{
            batch.count.value
              ? t('bootstrap.pluginBatch.selected', { count: batch.count.value })
              : t('bootstrap.pluginBatch.recent')
          }}
        </a-button>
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
          <div class="plugin-center-tabs-row">
            <a-segmented :value="tab" :options="tabOptions" @change="selectTab">
              <template #label="{ value, payload }">
                <span class="plugin-center-tab">
                  <span>{{ t(`core.plugins.tab.${value}`) }}</span>
                  <span
                    v-if="payload?.count !== null && payload?.count !== undefined"
                    class="plugin-center-tab-badge"
                    :class="{ 'is-accent': payload?.accent }"
                    >{{ payload.count }}</span
                  >
                </span>
              </template>
            </a-segmented>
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
    <PluginBatchDialog :batch="batch" @show-installed="selectTab('installed')" />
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

.plugin-center {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 16px;
}

.plugin-center-header {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.plugin-center-tabs-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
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

.plugin-center-tab-badge.is-accent {
  background: var(--ant-color-primary);
  color: #fff;
}

.plugin-center-toolbar {
  display: flex;
  padding-top: 12px;
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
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
    background-color 0.15s,
    color 0.15s,
    border-color 0.15s;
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
  border-color: var(--ant-color-primary-border);
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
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

.plugin-hide-installed {
  white-space: nowrap;
}

.plugin-center-search {
  width: 260px;
  max-width: 100%;
}

@media (max-width: 640px) {
  .plugin-center-controls {
    width: 100%;
    margin-left: 0;
  }

  .plugin-center-search {
    flex: 1 1 180px;
    width: auto;
  }
}
</style>
