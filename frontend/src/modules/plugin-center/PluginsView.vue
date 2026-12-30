<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch, type ComponentPublicInstance } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons-vue'
import { AppModal, AppPage, GlassToggleGroup, PageHeader, PageSurface } from '@/shared/ui'
import ApiRetryAlert from '@/shared/ui/ApiRetryAlert.vue'
import PluginBatchDialog from './components/PluginBatchDialog.vue'
import PluginTagFilter from './components/PluginTagFilter.vue'
import PluginConflictPanel from '@/core/plugins/PluginConflictPanel.vue'
import { apiErrorMessage } from '@/core/api/apiResult'
import { isRemoteWeb } from '@/core/runtime/environment'
import InstalledPane from '@/modules/plugin-center/installed/InstalledPane.vue'
import MarketPane from '@/modules/plugin-center/market/MarketPane.vue'
import {
  INSTALLED_STATUS_FILTERS,
  type InstalledStatusFilter,
} from '@/modules/plugin-center/pluginCenterModel'
import { providePluginCenter, type PluginCenterTab } from '@/modules/plugin-center/usePluginCenter'
import { useSmoothScroll } from '@/modules/plugin-center/useSmoothScroll'

/** 插件中心外壳：/plugins、/plugins/market 共用一个实例，页签跟随路由。 */
const ROUTE_BY_TAB: Record<PluginCenterTab, string> = {
  installed: 'Plugins',
  market: 'PluginMarket',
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
  installedTag,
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
  queuedManual,
} = center.installation

// 手动点选仍在排队的插件会随本地队列一起被取消：离开前明确列出并让用户决定。
const leaveQueueOpen = ref(false)
let resolveLeaveQueue: ((allow: boolean) => void) | null = null
const confirmLeaveQueue = () => {
  if (!queuedManual.value.length) return true
  resolveLeaveQueue?.(false)
  leaveQueueOpen.value = true
  return new Promise<boolean>(resolve => {
    resolveLeaveQueue = resolve
  })
}
const finishLeaveQueue = (allow: boolean) => {
  leaveQueueOpen.value = false
  resolveLeaveQueue?.(allow)
  resolveLeaveQueue = null
}
onBeforeRouteLeave(to => {
  // 插件中心页签共用当前实例，切换页签不会卸载队列；只有真正离开插件中心才提示。
  if (typeof to.name === 'string' && Object.values(ROUTE_BY_TAB).includes(to.name)) return true
  return confirmLeaveQueue()
})
const tab = computed<PluginCenterTab>(() =>
  route.name === 'PluginMarket' ? 'market' : 'installed'
)
const statusSelectOpen = ref(false)
watch(tab, () => {
  statusSelectOpen.value = false
})

// 固定头部高度会随工具栏折行变化；把实际高度同步给已安装页的吸顶概览条。
const headerEl = ref<HTMLElement | null>(null)
let headerResizeObserver: ResizeObserver | null = null
const syncHeaderHeight = () => {
  const el = headerEl.value
  const host = el?.parentElement
  if (!el || !host) return
  host.style.setProperty('--plugin-center-header-height', `${el.getBoundingClientRect().height}px`)
}
onMounted(() => {
  syncHeaderHeight()
  if (typeof ResizeObserver !== 'undefined' && headerEl.value) {
    headerResizeObserver = new ResizeObserver(syncHeaderHeight)
    headerResizeObserver.observe(headerEl.value)
  }
})
onBeforeUnmount(() => {
  headerResizeObserver?.disconnect()
  headerResizeObserver = null
})
/** 平滑滚轮挂在 PageSurface 的滚动容器上；页签切换时平滑回到顶部。 */
const surfaceEl = ref<HTMLElement | null>(null)
const setSurfaceRef = (target: Element | ComponentPublicInstance | null) => {
  const el = target && typeof target === 'object' && '$el' in target ? target.$el : target
  surfaceEl.value =
    el && typeof (el as HTMLElement).addEventListener === 'function' ? (el as HTMLElement) : null
}
useSmoothScroll(surfaceEl, tab)
type TabOption = {
  value: PluginCenterTab
  payload: { count: number | null; accent: boolean }
}
const tabOptions = computed<TabOption[]>(() => [
  {
    value: 'installed',
    payload: {
      count: data.registry.loaded.value ? data.installed.value.length : null,
      accent: data.updates.value.length > 0,
    },
  },
  { value: 'market', payload: { count: null, accent: false } },
])
const tabPayload = (value: PluginCenterTab) =>
  tabOptions.value.find(option => option.value === value)?.payload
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

const installedStatusOptions = computed(() =>
  INSTALLED_STATUS_FILTERS.map(value => ({
    value,
    label: t(INSTALLED_STATUS_LABELS[value]),
  }))
)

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
    <PageSurface :ref="setSurfaceRef">
      <div class="plugin-center">
        <div ref="headerEl" class="plugin-center-header" :class="{ 'is-market': tab === 'market' }">
          <div class="plugin-center-tabs-row">
            <GlassToggleGroup
              :value="tab"
              :options="tabOptions"
              :height="44"
              :aria-label="t('core.plugins.title')"
              @change="selectTab"
            >
              <template #label="{ value }">
                <span class="plugin-center-tab">
                  <span>{{ t(`core.plugins.tab.${value}`) }}</span>
                  <span
                    v-if="
                      tabPayload(value)?.count !== null && tabPayload(value)?.count !== undefined
                    "
                    class="plugin-center-tab-badge"
                    :class="{ 'is-accent': tabPayload(value)?.accent }"
                    >{{ tabPayload(value)?.count }}</span
                  >
                </span>
              </template>
            </GlassToggleGroup>
          </div>

          <div class="plugin-center-toolbar">
            <PluginTagFilter v-if="tab === 'installed'" v-model="installedTag" />
            <PluginTagFilter v-else v-model="marketTag" />

            <div class="plugin-center-controls">
              <div
                v-if="tab === 'installed'"
                class="plugin-status-select-hit"
                @mousedown.self.stop.prevent="statusSelectOpen = !statusSelectOpen"
              >
                <a-select
                  v-model:value="installedStatus"
                  :open="statusSelectOpen"
                  size="middle"
                  class="plugin-status-select"
                  :options="installedStatusOptions"
                  @dropdown-visible-change="statusSelectOpen = $event"
                />
              </div>
              <a-checkbox
                v-if="tab === 'market'"
                v-model:checked="marketHideInstalled"
                class="plugin-hide-installed"
                >{{ t('core.plugins.hideInstalled') }}</a-checkbox
              >
              <label class="plugin-center-search-hit">
                <a-input
                  v-model:value="query"
                  class="plugin-center-search"
                  allow-clear
                  :aria-label="
                    t(
                      tab === 'market'
                        ? 'core.plugins.searchMarket'
                        : 'core.plugins.searchInstalled'
                    )
                  "
                  :placeholder="
                    t(
                      tab === 'market'
                        ? 'core.plugins.searchMarket'
                        : 'core.plugins.searchInstalled'
                    )
                  "
                >
                  <template #prefix><SearchOutlined /></template>
                </a-input>
              </label>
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
        <MarketPane v-else />
      </div>
    </PageSurface>
    <PluginBatchDialog :batch="batch" @show-installed="selectTab('installed')" />
    <AppModal
      :open="Boolean(conflictFailure)"
      :title="t('core.plugins.actionFailed')"
      footer="none"
      wrap-class-name="plugin-conflict-modal-wrap"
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
    <AppModal
      v-model:open="leaveQueueOpen"
      size="sm"
      :title="t('core.plugins.leaveQueueTitle')"
      wrap-class-name="plugin-leave-modal-wrap"
      :ok-text="t('core.plugins.leaveQueueConfirm')"
      :cancel-text="t('core.plugins.leaveQueueStay')"
      :mask-closable="false"
      @ok="finishLeaveQueue(true)"
      @cancel="finishLeaveQueue(false)"
    >
      <p class="leave-queue-description">{{ t('core.plugins.leaveQueueDescription') }}</p>
      <ul class="leave-queue-list">
        <li v-for="item in queuedManual" :key="item.uid">{{ item.name }}</li>
      </ul>
    </AppModal>
  </AppPage>
</template>

<style scoped>
.conflict-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
  margin-top: var(--space-4);
}

.leave-queue-description {
  margin: 0;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 20px;
}

.leave-queue-list {
  display: flex;
  margin: 10px 0 0;
  padding-left: 18px;
  flex-direction: column;
  gap: 4px;
  color: var(--ant-color-text);
  font-size: 13px;
  line-height: 20px;
}

.plugin-center {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-4);
}

.plugin-center-header {
  position: sticky;
  top: calc(-1 * var(--app-page-content-padding));
  z-index: 4;
  display: flex;
  margin: calc(-1 * var(--app-page-content-padding)) calc(-1 * var(--app-page-content-padding))
    calc(-1 * var(--space-4));
  padding: var(--app-page-content-padding) var(--app-page-content-padding) var(--space-4);
  flex-direction: column;
  gap: var(--space-3);
  background: var(--app-appearance-surface-bg, var(--ant-color-bg-container));
}

.plugin-center-header.is-market {
  padding-bottom: calc(var(--space-4) + var(--space-2));
}

.plugin-center-header.is-market::after {
  position: absolute;
  right: 0;
  bottom: var(--space-4);
  left: 0;
  height: 1px;
  background: var(--ant-color-border-secondary);
  box-shadow:
    0 1px 2px rgba(16, 17, 26, 0.14),
    0 4px 12px rgba(16, 17, 26, 0.2);
  content: '';
  pointer-events: none;
}

:global(html.appearance-background-custom) .plugin-center-header {
  -webkit-backdrop-filter: blur(20px) saturate(1.2);
  backdrop-filter: blur(20px) saturate(1.2);
}

.plugin-center-tabs-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--space-3);
}

.plugin-center-tab {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
}

.plugin-center-tab-badge {
  display: inline-flex;
  min-width: 22px;
  height: 22px;
  padding: 0 var(--space-1);
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: color-mix(in srgb, currentColor 10%, transparent);
  color: inherit;
  font-family: var(--font-monospace);
  font-size: 12px;
  line-height: 1;
}

.plugin-center-tab-badge.is-accent {
  background: var(--ant-color-primary);
  color: #fff;
}

.plugin-center-toolbar {
  display: flex;
  padding-top: var(--space-3);
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--space-3);
}

.plugin-center-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin-left: auto;
}

.plugin-status-select {
  min-width: 132px;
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

  .plugin-center-search-hit {
    flex: 1 1 180px;
    width: auto;
  }
}
</style>
