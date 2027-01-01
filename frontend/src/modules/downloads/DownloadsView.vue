<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  CloudDownloadOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DownloadOutlined,
  DownOutlined,
  GlobalOutlined,
  ReloadOutlined,
  RocketOutlined,
  StopOutlined,
  ThunderboltOutlined,
  UpOutlined,
} from '@ant-design/icons-vue'
import { message } from 'ant-design-vue'
import type { GlobalConfig } from '@/api'
import type { SettingChangeHandler } from '@/core/config/settings'
import { useSettingsApi } from '@/core/config/useSettingsApi'
import {
  AppPage,
  NoData,
  PageHeader,
  PageSurface,
  SectionCard,
  SettingRow,
  StatusChip,
} from '@/shared/ui'
import {
  formatBytes,
  formatSpeed,
  isTaskActive,
  taskProgressPercent,
  useDownloadCenterStore,
  type TaskFilter,
} from '@/core/download/useDownloadCenter'
import type { DownloadTaskSnapshot, MirrorStatusItem } from '@/core/download/downloadCenterApi'
import FluxdownSection from './components/FluxdownSection.vue'

defineOptions({ name: 'DownloadsView' })

type PageTab = 'tasks' | 'mirrors' | 'config'

const { t } = useI18n()
const store = useDownloadCenterStore()
const { getSettings, updateSettings } = useSettingsApi()

const globalSettings = reactive<GlobalConfig>({})

async function refreshGlobalSettings(): Promise<void> {
  const data = await getSettings()
  if (data) {
    Object.assign(globalSettings, structuredClone(data))
  }
}

const handleGlobalSettingChange: SettingChangeHandler = async (category, key, value) => {
  const ok = await updateSettings({ [category]: { [key]: value } } as GlobalConfig)
  if (!ok) {
    message.error(t('core.setting.toast.saveFailed'))
    return false
  }
  const section = globalSettings[category] as Record<string, unknown> | undefined
  if (section) {
    section[key] = value
  } else {
    await refreshGlobalSettings()
  }
  if (category === 'Update' && window.electronAPI?.syncBackendConfig && globalSettings.Update) {
    try {
      await window.electronAPI.syncBackendConfig({ Update: toRaw(globalSettings.Update) })
    } catch {
      // 浏览器开发态或未接管 Electron 时忽略同步异常
    }
  }
  return true
}

const activeTab = ref<PageTab>('tasks')
const expandedTraces = ref<Record<string, boolean>>({})
const draftEnabled = ref(true)
const draftKbps = ref(1024)

const PRESET_VALUES = [512, 1024, 2048, 5120] as const

watch(
  () => store.rateLimit,
  val => {
    draftEnabled.value = val.enabled
    draftKbps.value = val.limit_kbps
  },
  { immediate: true, deep: true }
)

onMounted(() => {
  store.start()
  void store.refresh()
  void refreshGlobalSettings()
})

onBeforeUnmount(() => {
  store.stop()
})

const tabOptions = computed(() => [
  {
    value: 'tasks',
    payload: {
      count: store.activeCount > 0 ? store.activeCount : null,
      accent: store.activeCount > 0,
    },
  },
  { value: 'mirrors', payload: { count: null, accent: false } },
  { value: 'config', payload: { count: null, accent: false } },
])

const filterOptions = computed<{ value: TaskFilter; label: string; count: number }[]>(() => [
  { value: 'all', label: t('core.downloadCenter.filter.all'), count: store.tasks.length },
  { value: 'active', label: t('core.downloadCenter.filter.active'), count: store.activeTasks.length },
  {
    value: 'finished',
    label: t('core.downloadCenter.filter.finished'),
    count: store.finishedTasks.length,
  },
])

const ratePresetOptions = computed(() => [
  { value: 512, label: t('core.downloadCenter.presets.preset500k') },
  { value: 1024, label: t('core.downloadCenter.presets.preset1m') },
  { value: 2048, label: t('core.downloadCenter.presets.preset2m') },
  { value: 5120, label: t('core.downloadCenter.presets.preset5m') },
  { value: -1, label: t('core.downloadCenter.presets.custom') },
])

const selectedPreset = computed<number>({
  get: () =>
    (PRESET_VALUES as readonly number[]).includes(draftKbps.value) ? draftKbps.value : -1,
  set: value => {
    if (value > 0) {
      draftEnabled.value = true
      draftKbps.value = value
      void store.saveRateLimit(true, value)
    }
  },
})

const mirrorColumns = computed(() => [
  { title: t('core.downloadCenter.table.mirror'), key: 'name', dataIndex: 'name' },
  { title: t('core.downloadCenter.table.ttfb'), key: 'ttfb', width: 100, align: 'right' as const },
  { title: t('core.downloadCenter.table.bandwidth'), key: 'bw', width: 120, align: 'right' as const },
  { title: t('core.downloadCenter.table.successRate'), key: 'sr', width: 92, align: 'right' as const },
  { title: t('core.downloadCenter.table.rangeScore'), key: 'rangeScore', width: 100, align: 'right' as const },
  { title: t('core.downloadCenter.table.fullScore'), key: 'fullScore', width: 100, align: 'right' as const },
])

const baselineColumns = computed(() => [
  { title: t('core.downloadCenter.table.baselineKey'), dataIndex: 'key', key: 'key' },
  { title: t('core.downloadCenter.table.channel'), dataIndex: 'channel', key: 'channel', width: 110 },
  { title: t('core.downloadCenter.table.version'), dataIndex: 'version', key: 'version', width: 130 },
  { title: t('core.downloadCenter.table.size'), key: 'size', width: 110, align: 'right' as const },
  { title: 'SHA-256', dataIndex: 'sha256', key: 'sha256', width: 130 },
])

function taskKey(task: DownloadTaskSnapshot): string {
  return `${task.key || task.url}::${task.generation || task.identity || '0'}`
}

function toggleTrace(task: DownloadTaskSnapshot): void {
  const k = taskKey(task)
  expandedTraces.value[k] = !expandedTraces.value[k]
}

function modeLabel(mode: string): string {
  switch (mode) {
    case 'ota_delta':
      return t('core.downloadCenter.mode.otaDelta')
    case 'range_zip':
      return t('core.downloadCenter.mode.rangeZip')
    case 'cache_hit':
      return t('core.downloadCenter.mode.cacheHit')
    default:
      return t('core.downloadCenter.mode.full')
  }
}

function categoryLabel(category: string): string {
  switch (category) {
    case 'script':
      return t('core.downloadCenter.category.script')
    case 'app_update':
      return t('core.downloadCenter.category.appUpdate')
    case 'updater':
      return t('core.downloadCenter.category.updater')
    case 'plugin':
      return t('core.downloadCenter.category.plugin')
    case 'tool':
      return t('core.downloadCenter.category.tool')
    default:
      return t('core.downloadCenter.category.other')
  }
}

function stateLabel(state: string): string {
  switch (state) {
    case 'pending':
      return t('core.downloadCenter.state.pending')
    case 'running':
      return t('core.downloadCenter.state.running')
    case 'retrying':
      return t('core.downloadCenter.state.retrying')
    case 'cancelling':
      return t('core.downloadCenter.state.cancelling')
    case 'succeeded':
      return t('core.downloadCenter.state.succeeded')
    case 'failed':
      return t('core.downloadCenter.state.failed')
    case 'cancelled':
      return t('core.downloadCenter.state.cancelled')
    default:
      return state
  }
}

function stateTone(state: string): 'processing' | 'success' | 'warning' | 'error' | 'neutral' {
  switch (state) {
    case 'running':
      return 'processing'
    case 'succeeded':
      return 'success'
    case 'retrying':
    case 'cancelling':
      return 'warning'
    case 'failed':
      return 'error'
    default:
      return 'neutral'
  }
}

function mirrorCategoryLabel(category: MirrorStatusItem['category']): string {
  switch (category) {
    case 'official':
      return t('core.downloadCenter.mirrorCategory.official')
    case 'sync':
      return t('core.downloadCenter.mirrorCategory.sync')
    case 'reverse_proxy':
      return t('core.downloadCenter.mirrorCategory.reverseProxy')
    case 'credential':
      return t('core.downloadCenter.mirrorCategory.credential')
  }
}

const cacheUsagePercent = computed(() => {
  const limitBytes = Math.max(1, store.storage.cache_limit_mb * 1024 * 1024)
  return Math.min(100, Math.round((store.storage.cache_bytes / limitBytes) * 100))
})

const baselineUsagePercent = computed(() => {
  const limitBytes = Math.max(1, store.storage.baseline_limit_mb * 1024 * 1024)
  return Math.min(100, Math.round((store.storage.baseline_bytes / limitBytes) * 100))
})

function handleTabChange(key: string | number): void {
  activeTab.value = String(key) as PageTab
}

async function handleToggleRateLimit(checked: boolean | string | number): Promise<void> {
  const enabled = Boolean(checked)
  draftEnabled.value = enabled
  await store.saveRateLimit(enabled, draftKbps.value)
}

async function applyCustomRateLimit(): Promise<void> {
  await store.saveRateLimit(draftEnabled.value, draftKbps.value)
}
</script>

<template>
  <AppPage layout="fill" class="downloads-page">
    <PageHeader :title="t('core.resourceCenter.tabs.downloads')">
      <template #meta>
        <span class="resource-sub-divider" aria-hidden="true" />
        <a-tabs
          :active-key="activeTab"
          :animated="false"
          class="resource-sub-tabs"
          @change="handleTabChange"
        >
          <a-tab-pane v-for="item in tabOptions" :key="item.value">
            <template #tab>
              <span class="downloads-tab-label">
                <span>{{ t(`core.downloadCenter.pageTabs.${item.value}`) }}</span>
                <span
                  v-if="item.payload.count !== null && item.payload.count !== undefined"
                  class="downloads-tab-badge"
                  :class="{ 'is-accent': item.payload.accent }"
                >
                  {{ item.payload.count }}
                </span>
              </span>
            </template>
          </a-tab-pane>
        </a-tabs>
        <StatusChip v-if="store.activeCount > 0" tone="processing" dot>
          {{ t('core.downloadCenter.activeBadge', { count: store.activeCount }) }}
          <template v-if="store.totalSpeed > 0"> · {{ formatSpeed(store.totalSpeed) }}</template>
        </StatusChip>
        <StatusChip v-if="store.rateLimit.enabled && store.rateLimit.limit_kbps > 0" tone="warning" dot>
          {{
            t('core.downloadCenter.prefetchLimited', {
              rate: formatBytes(store.rateLimit.limit_kbps * 1024),
            })
          }}
        </StatusChip>
      </template>
      <template #actions>
        <a-button @click="void store.refresh()">
          <template #icon><ReloadOutlined /></template>
          {{ t('core.downloadCenter.refresh') }}
        </a-button>
      </template>
    </PageHeader>

    <PageSurface>
      <div class="downloads-body">
        <div v-if="activeTab === 'tasks'" class="downloads-toolbar">
          <div class="downloads-filters">
            <button
              v-for="option in filterOptions"
              :key="option.value"
              type="button"
              class="downloads-filter-pill"
              :class="{ 'is-active': store.taskFilter === option.value }"
              :aria-pressed="store.taskFilter === option.value"
              @click="store.taskFilter = option.value"
            >
              <span>{{ option.label }}</span>
              <span class="downloads-filter-count">{{ option.count }}</span>
            </button>
          </div>
          <a-button
            v-if="store.finishedTasks.length > 0"
            size="small"
            @click="void store.clearFinished()"
          >
            <template #icon><DeleteOutlined /></template>
            {{ t('core.downloadCenter.clearFinished') }}
          </a-button>
        </div>

        <!-- 子页 1：下载任务 -->
        <template v-if="activeTab === 'tasks'">
          <SectionCard :title="t('core.downloadCenter.tabs.tasks')" :icon="CloudDownloadOutlined">
            <div v-if="store.filteredTasks.length === 0" class="downloads-empty-wrap">
              <NoData :description="t('core.downloadCenter.emptyTasksHint')" />
            </div>

            <div v-else class="downloads-task-list">
              <article
                v-for="task in store.filteredTasks"
                :key="taskKey(task)"
                class="downloads-task-row"
              >
                <div class="downloads-task-top">
                  <div class="downloads-task-heading">
                    <span class="downloads-task-name" :title="task.display_name || task.key || task.url">
                      {{ task.display_name || task.key || task.url }}
                    </span>
                    <div class="downloads-task-chips">
                      <StatusChip tone="neutral" :dot="false">
                        {{ categoryLabel(task.category) }}
                      </StatusChip>
                      <StatusChip tone="processing" :dot="false">
                        {{ modeLabel(task.mode) }}
                      </StatusChip>
                      <StatusChip :tone="stateTone(task.state)" dot>
                        {{ stateLabel(task.state) }}
                      </StatusChip>
                      <StatusChip
                        v-if="task.priority === 'prefetch' && task.rate_limit_kbps > 0"
                        tone="warning"
                        :dot="false"
                      >
                        {{
                          t('core.downloadCenter.prefetchLimited', {
                            rate: formatBytes(task.rate_limit_kbps * 1024),
                          })
                        }}
                      </StatusChip>
                      <StatusChip
                        v-else-if="task.priority === 'foreground' && isTaskActive(task)"
                        tone="success"
                        :dot="false"
                      >
                        {{ t('core.downloadCenter.foregroundFull') }}
                      </StatusChip>
                    </div>
                  </div>

                  <div class="downloads-task-actions">
                    <a-button
                      v-if="isTaskActive(task) && task.priority === 'prefetch'"
                      size="small"
                      type="primary"
                      ghost
                      @click="void store.promoteTask(task)"
                    >
                      <template #icon><RocketOutlined /></template>
                      {{ t('core.downloadCenter.promoteShort') }}
                    </a-button>
                    <a-button
                      v-if="isTaskActive(task) && task.state !== 'cancelling'"
                      size="small"
                      danger
                      @click="void store.cancelTask(task)"
                    >
                      <template #icon><StopOutlined /></template>
                      {{ t('core.downloadCenter.cancel') }}
                    </a-button>
                    <a-button
                      v-if="task.state === 'failed' || task.state === 'cancelled'"
                      size="small"
                      @click="void store.retryTask(task)"
                    >
                      <template #icon><ReloadOutlined /></template>
                      {{ t('core.downloadCenter.retry') }}
                    </a-button>
                  </div>
                </div>

                <a-progress
                  :percent="taskProgressPercent(task)"
                  :status="
                    task.state === 'failed'
                      ? 'exception'
                      : task.state === 'succeeded'
                        ? 'success'
                        : isTaskActive(task)
                          ? 'active'
                          : 'normal'
                  "
                  :show-info="false"
                  size="small"
                />

                <div class="downloads-task-meta">
                  <span>
                    {{ formatBytes(task.downloaded) }}
                    <template v-if="task.total > 0"> / {{ formatBytes(task.total) }}</template>
                    <template v-if="task.total > 0"> ({{ taskProgressPercent(task) }}%)</template>
                  </span>
                  <div class="downloads-task-meta-right">
                    <StatusChip v-if="task.saved_bytes > 0" tone="success" :dot="false">
                      {{ t('core.downloadCenter.savedBytes', { size: formatBytes(task.saved_bytes) }) }}
                    </StatusChip>
                    <span v-if="task.speed > 0 && isTaskActive(task)" class="downloads-speed-text">
                      {{ formatSpeed(task.speed) }}
                    </span>
                  </div>
                </div>

                <div class="downloads-task-submeta">
                  <span v-if="task.active_mirror">
                    {{ t('core.downloadCenter.mirrorLabel', { mirror: task.active_mirror }) }}
                  </span>
                  <span v-if="task.engine">
                    {{ t('core.downloadCenter.engineLabel', { engine: task.engine }) }}
                  </span>
                  <span v-if="task.failover_count > 0">
                    {{ t('core.downloadCenter.failoverCount', { count: task.failover_count }) }}
                  </span>
                  <span v-if="task.stage_detail">{{ task.stage_detail }}</span>
                </div>

                <div v-if="task.trace && task.trace.length > 0" class="downloads-trace-box">
                  <button type="button" class="downloads-trace-toggle" @click="toggleTrace(task)">
                    <span>
                      {{ t('core.downloadCenter.traceLabel', { count: task.trace.length }) }}
                    </span>
                    <UpOutlined v-if="expandedTraces[taskKey(task)]" />
                    <DownOutlined v-else />
                  </button>
                  <ul v-if="expandedTraces[taskKey(task)]" class="downloads-trace-list">
                    <li v-for="(line, idx) in task.trace" :key="idx">{{ line }}</li>
                  </ul>
                </div>
              </article>
            </div>
          </SectionCard>
        </template>

        <!-- 子页 2：镜像测速 -->
        <template v-else-if="activeTab === 'mirrors'">
          <SectionCard
            :title="t('core.downloadCenter.mirrorSectionTitle')"
            :subtitle="t('core.downloadCenter.mirrorSectionDesc')"
            :icon="GlobalOutlined"
          >
            <template #actions>
              <StatusChip tone="neutral" :dot="false">
                {{
                  t('core.downloadCenter.networkFingerprint', {
                    fingerprint: store.networkFingerprint,
                  })
                }}
              </StatusChip>
              <a-button
                type="primary"
                :loading="store.probingMirrors"
                @click="void store.probeMirrors()"
              >
                <template #icon><ThunderboltOutlined /></template>
                {{ t('core.downloadCenter.probeNow') }}
              </a-button>
            </template>

            <a-table
              :columns="mirrorColumns"
              :data-source="store.mirrors"
              :pagination="false"
              row-key="id"
              size="middle"
              class="downloads-table"
            >
              <template #bodyCell="{ column, record }">
                <template v-if="column.key === 'name'">
                  <div class="mirror-cell-name">
                    <span class="mirror-name-text">{{ record.name }}</span>
                    <div class="mirror-cell-chips">
                      <StatusChip tone="neutral" :dot="false">
                        {{ mirrorCategoryLabel(record.category) }}
                      </StatusChip>
                      <StatusChip v-if="record.category === 'credential'" tone="processing" :dot="false">
                        {{ t('core.downloadCenter.noCdkProbe') }}
                      </StatusChip>
                      <StatusChip v-if="record.supports_range === true" tone="success" :dot="false">
                        206 Range
                      </StatusChip>
                      <StatusChip v-if="record.circuit_open" tone="error" dot>
                        {{
                          t('core.downloadCenter.circuitOpen', {
                            seconds: record.circuit_remaining_s,
                          })
                        }}
                      </StatusChip>
                    </div>
                    <div v-if="record.last_reason" class="mirror-cell-reason">
                      {{ record.last_reason }}
                    </div>
                  </div>
                </template>
                <template v-else-if="column.key === 'ttfb'">
                  <span class="mono-num">
                    {{ record.ttfb_ms !== null ? `${record.ttfb_ms.toFixed(0)} ms` : '--' }}
                  </span>
                </template>
                <template v-else-if="column.key === 'bw'">
                  <span class="mono-num">
                    {{
                      record.ewma_bw_bps !== null && record.ewma_bw_bps > 0
                        ? formatSpeed(record.ewma_bw_bps)
                        : '--'
                    }}
                  </span>
                </template>
                <template v-else-if="column.key === 'sr'">
                  <span class="mono-num">{{ Math.round(record.success_rate * 100) }}%</span>
                </template>
                <template v-else-if="column.key === 'rangeScore'">
                  <span class="mono-num score-strong">
                    {{ record.scores.range_zip >= 0 ? record.scores.range_zip.toFixed(0) : '--' }}
                  </span>
                </template>
                <template v-else-if="column.key === 'fullScore'">
                  <span class="mono-num score-strong">
                    {{ record.scores.httpx_full >= 0 ? record.scores.httpx_full.toFixed(0) : '--' }}
                  </span>
                </template>
              </template>
            </a-table>
          </SectionCard>
        </template>

        <!-- 子页 3：下载相关配置（严格复用 SectionCard + SettingRow） -->
        <template v-else>
          <SectionCard :title="t('core.setting.others.downloadSection')" :icon="DownloadOutlined">
            <FluxdownSection
              :settings="globalSettings"
              :handle-setting-change="handleGlobalSettingChange"
              @installed="void refreshGlobalSettings()"
            />
          </SectionCard>

          <SectionCard :title="t('core.downloadCenter.rateLimitTitle')" :icon="DashboardOutlined">
            <SettingRow
              :label="t('core.downloadCenter.rateLimitSwitch')"
              :description="t('core.downloadCenter.rateLimitDesc')"
            >
              <a-switch
                :checked="draftEnabled"
                :loading="store.savingSettings"
                @change="handleToggleRateLimit"
              />
            </SettingRow>

            <SettingRow
              :label="t('core.downloadCenter.rateLimitPreset')"
              child
              :disabled="!draftEnabled"
            >
              <a-segmented
                v-model:value="selectedPreset"
                :options="ratePresetOptions"
                :disabled="!draftEnabled || store.savingSettings"
              />
            </SettingRow>

            <SettingRow
              :label="t('core.downloadCenter.rateLimitCustom')"
              :hint="t('core.downloadCenter.rateLimitCustomHint')"
              child
              :disabled="!draftEnabled"
            >
              <div class="downloads-inline-control">
                <a-input-number
                  v-model:value="draftKbps"
                  :min="0"
                  :max="1048576"
                  :step="128"
                  :disabled="!draftEnabled"
                  addon-after="KB/s"
                  style="width: 170px"
                />
                <a-button
                  type="primary"
                  :disabled="!draftEnabled"
                  :loading="store.savingSettings"
                  @click="void applyCustomRateLimit()"
                >
                  {{ t('core.downloadCenter.applyRateLimit') }}
                </a-button>
              </div>
            </SettingRow>
          </SectionCard>

          <SectionCard :title="t('core.downloadCenter.storageTitle')" :icon="DatabaseOutlined">
            <SettingRow
              :label="t('core.downloadCenter.artifactCache')"
              :description="
                t('core.downloadCenter.cacheSummary', {
                  used: formatBytes(store.storage.cache_bytes),
                  limit: `${store.storage.cache_limit_mb} MB`,
                  count: store.storage.cache_files,
                })
              "
            >
              <div class="downloads-storage-control">
                <a-progress :percent="cacheUsagePercent" :show-info="false" size="small" style="flex: 1" />
                <a-button
                  :loading="store.pruningStorage"
                  @click="void store.pruneStorage(true, false)"
                >
                  {{ t('core.downloadCenter.pruneCache') }}
                </a-button>
              </div>
            </SettingRow>

            <SettingRow
              :label="t('core.downloadCenter.baselineStore')"
              :description="
                t('core.downloadCenter.baselineSummary', {
                  used: formatBytes(store.storage.baseline_bytes),
                  limit: `${store.storage.baseline_limit_mb} MB`,
                  count: store.storage.baseline_count,
                })
              "
            >
              <div class="downloads-storage-control">
                <a-progress :percent="baselineUsagePercent" :show-info="false" size="small" style="flex: 1" />
                <a-button
                  danger
                  :loading="store.pruningStorage"
                  @click="void store.pruneStorage(false, true)"
                >
                  {{ t('core.downloadCenter.pruneBaselines') }}
                </a-button>
              </div>
            </SettingRow>

            <div v-if="store.storage.baselines.length > 0" class="downloads-baselines-wrap">
              <a-table
                :columns="baselineColumns"
                :data-source="store.storage.baselines"
                :pagination="false"
                :row-key="(rec: { key: string; channel: string }) => `${rec.key}:${rec.channel}`"
                size="small"
              >
                <template #bodyCell="{ column, record }">
                  <template v-if="column.key === 'channel'">
                    <StatusChip
                      :tone="record.channel === 'stable' ? 'success' : 'processing'"
                      :dot="false"
                    >
                      {{ record.channel }}
                    </StatusChip>
                  </template>
                  <template v-else-if="column.key === 'size'">
                    <span class="mono-num">{{ formatBytes(record.size) }}</span>
                  </template>
                </template>
              </a-table>
            </div>
          </SectionCard>
        </template>
      </div>
    </PageSurface>
  </AppPage>
</template>

<style scoped>
.downloads-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.downloads-tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.downloads-tab-badge {
  display: inline-flex;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
  color: var(--ant-color-text-secondary);
  font-size: 11px;
  font-weight: 600;
}

.downloads-tab-badge.is-accent {
  background: var(--ant-color-primary);
  color: #fff;
}

.downloads-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.downloads-filters {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.downloads-filter-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 12px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 999px;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.downloads-filter-pill:hover {
  border-color: var(--ant-color-primary-border);
  color: var(--ant-color-text);
}

.downloads-filter-pill.is-active {
  border-color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-weight: 500;
}

.downloads-filter-count {
  font-size: 12px;
  opacity: 0.75;
}

.downloads-empty-wrap {
  padding: 24px 0;
}

.downloads-task-list {
  display: flex;
  flex-direction: column;
}

.downloads-task-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 0;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.downloads-task-row:last-child {
  border-bottom: 0;
}

.downloads-task-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.downloads-task-heading {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.downloads-task-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--ant-color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.downloads-task-chips,
.mirror-cell-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.downloads-task-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.downloads-task-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
  color: var(--ant-color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.downloads-task-meta-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.downloads-speed-text {
  font-weight: 600;
  color: var(--ant-color-primary);
}

.downloads-task-submeta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  font-size: 12px;
  color: var(--ant-color-text-tertiary);
}

.downloads-trace-box {
  margin-top: 2px;
}

.downloads-trace-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  cursor: pointer;
}

.downloads-trace-list {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--ant-color-text-secondary);
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.downloads-table {
  margin-top: 8px;
}

.mirror-cell-name {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.mirror-name-text {
  font-weight: 500;
  color: var(--ant-color-text);
}

.mirror-cell-reason {
  font-size: 12px;
  color: var(--ant-color-error);
}

.mono-num {
  font-variant-numeric: tabular-nums;
}

.score-strong {
  font-weight: 600;
  color: var(--ant-color-primary);
}

.downloads-inline-control,
.downloads-storage-control {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  justify-content: flex-end;
}

.downloads-baselines-wrap {
  padding: 12px 0 4px;
}
</style>
