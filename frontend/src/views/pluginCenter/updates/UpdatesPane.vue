<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  CheckCircleOutlined,
  DownOutlined,
  ReloadOutlined,
  RightOutlined,
  UpOutlined,
} from '@ant-design/icons-vue'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginDetailDrawer from '../components/PluginDetailDrawer.vue'
import PluginStatusTag from '../components/PluginStatusTag.vue'
import LifecycleGuardDialog from '../installed/LifecycleGuardDialog.vue'
import { useInstalledActions } from '../installed/useInstalledActions'
import { installPhaseLabelKey, type MarketEntryView } from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'
import UpdateDetailPanel from './UpdateDetailPanel.vue'
import { batchUpdateState, restartTask, upToDateEntries, updatePhaseStatus } from './updatesModel'

/**
 * 「更新」页签：Master-Detail 左右分栏（左侧待更新列表与已是最新折叠区，右侧选中项更新日志）、
 * 需要重启的集中提示、全部最新时的空状态。
 */
const emit = defineEmits<{ 'check-updates': [] }>()

const { t } = useI18n()
const { data, installation, lock } = usePluginCenter()
const installedActions = useInstalledActions()

const firstLoading = computed(() => data.catalog.loading.value && !data.catalog.loaded.value)
/** 目录读失败时不说「全部最新」，失败条由外壳显示。 */
const allLatest = computed(
  () => data.catalog.loaded.value && !data.catalog.error.value && !data.updates.value.length
)

const upToDateList = computed(() => upToDateEntries(data.market.value, data.installed.value))
const upToDateOpen = ref(false)

const selectedUid = ref<string | null>(null)
watch(
  () => data.updates.value,
  list => {
    if (!list.length) {
      selectedUid.value = null
      return
    }
    if (!selectedUid.value || !list.some(item => item.entry.uid === selectedUid.value)) {
      selectedUid.value = list[0].entry.uid
    }
  },
  { immediate: true }
)

const selectedItem = computed(
  () =>
    data.updates.value.find(item => item.entry.uid === selectedUid.value) ??
    data.updates.value[0] ??
    null
)

const batch = computed(() => batchUpdateState(data.updates.value))
const batchRunning = ref(false)
const updateAll = async () => {
  if (batchRunning.value || lock.busy.value) return
  batchRunning.value = true
  try {
    await installation.installSequence(batch.value.targets.map(entry => entry.document))
  } finally {
    batchRunning.value = false
  }
}

const restarting = computed(() => restartTask(installation.active.value))
const restartName = computed(() => {
  const task = restarting.value
  if (!task) return null
  return data.market.value.find(entry => entry.uid === task.uid)?.name ?? task.pluginId
})
const restartText = computed(() =>
  restarting.value ? t(installPhaseLabelKey(restarting.value.phase, restarting.value.upgrade)) : ''
)

// 点击「已是最新」列表项时在右侧抽屉查看详情。
const drawerUid = ref<string | null>(null)
const drawerView = computed(
  () => upToDateList.value.find(item => item.uid === drawerUid.value)?.view ?? null
)
const handleDrawerInstall = (entry: MarketEntryView) => {
  void installation.install(entry.document)
}
</script>

<template>
  <div class="updates-pane">
    <a-alert
      v-if="restarting"
      :type="restarting.phase === 'restarting' ? 'info' : 'warning'"
      show-icon
      role="status"
    >
      <template #message>
        <span class="updates-restart">
          <strong v-if="restartName">{{ restartName }}</strong>
          <span>{{ restartText }}</span>
        </span>
      </template>
    </a-alert>

    <div v-if="firstLoading" class="updates-loading"><a-spin /></div>

    <div v-else-if="allLatest" class="updates-empty-card">
      <div class="updates-empty-icon">
        <CheckCircleOutlined />
      </div>
      <h3 class="updates-empty-title">{{ t('core.plugins.updates.allLatest') }}</h3>
      <p v-if="upToDateList.length" class="updates-empty-desc">
        {{ t('core.plugins.updates.othersLatest', { count: upToDateList.length }) }}
      </p>
      <a-button
        type="primary"
        ghost
        :loading="data.catalogRefreshing.value"
        :disabled="lock.busy.value"
        @click="emit('check-updates')"
      >
        <template #icon><ReloadOutlined /></template>
        {{ t('core.plugins.checkUpdates') }}
      </a-button>
    </div>

    <div v-else-if="data.updates.value.length && selectedItem" class="updates-split">
      <section class="updates-master">
        <div class="updates-master-head">
          <div class="updates-master-title-wrap">
            <h3 class="updates-master-title">
              {{ t('core.plugins.updates.availableCount', { count: data.updates.value.length }) }}
            </h3>
            <p class="updates-master-sub">{{ t('core.plugins.updates.selectHint') }}</p>
          </div>
          <a-button
            v-if="batch.visible"
            type="primary"
            size="small"
            :loading="batchRunning"
            :disabled="!batchRunning && (lock.busy.value || !batch.editable)"
            @click="updateAll"
            >{{ t('core.plugins.updates.updateAll') }}</a-button
          >
        </div>

        <div class="updates-master-body">
          <div class="updates-list">
            <button
              v-for="item in data.updates.value"
              :key="item.entry.uid"
              type="button"
              class="update-master-item"
              :class="{ 'is-selected': item.entry.uid === selectedItem.entry.uid }"
              @click="selectedUid = item.entry.uid"
            >
              <div class="update-master-item-left">
                <PluginAvatar :icon="item.entry.icon" :size="36" />
                <div class="update-master-item-text">
                  <div class="update-master-item-name">{{ item.entry.name }}</div>
                  <div class="update-master-item-versions">
                    <span v-if="item.fromVersion">v{{ item.fromVersion }}</span>
                    <span v-if="item.fromVersion && item.toVersion" aria-hidden="true">→</span>
                    <span v-if="item.toVersion" class="is-next">v{{ item.toVersion }}</span>
                  </div>
                </div>
              </div>
              <PluginStatusTag
                v-if="updatePhaseStatus(installation.taskOf(item.entry.uid))"
                :status="updatePhaseStatus(installation.taskOf(item.entry.uid))!"
              />
              <RightOutlined v-else class="update-master-chevron" />
            </button>
          </div>

          <div v-if="upToDateList.length" class="updates-uptodate">
            <button
              type="button"
              class="updates-uptodate-toggle"
              :aria-expanded="upToDateOpen"
              @click="upToDateOpen = !upToDateOpen"
            >
              <span>{{
                t('core.plugins.updates.upToDateSection', { count: upToDateList.length })
              }}</span>
              <UpOutlined v-if="upToDateOpen" />
              <DownOutlined v-else />
            </button>
            <div v-if="upToDateOpen" class="updates-uptodate-list">
              <button
                v-for="item in upToDateList"
                :key="item.uid"
                type="button"
                class="updates-uptodate-item"
                @click="drawerUid = item.uid"
              >
                <span class="updates-uptodate-name">{{ item.name }}</span>
                <span v-if="item.version" class="updates-uptodate-version"
                  >v{{ item.version }}</span
                >
              </button>
            </div>
          </div>
        </div>
      </section>

      <UpdateDetailPanel
        :item="selectedItem"
        :task="installation.taskOf(selectedItem.entry.uid)"
        :busy="installation.installBlocked.value"
        @update="installation.install(selectedItem.entry.document)"
        @cancel="installation.cancel(selectedItem.entry.uid)"
      />
    </div>

    <PluginDetailDrawer
      :view="drawerView"
      @close="drawerUid = null"
      @lifecycle="(view, action) => installedActions.request(view, action)"
      @install="handleDrawerInstall"
    />

    <LifecycleGuardDialog
      :view="installedActions.guardView.value"
      :action="installedActions.guardAction.value"
      :decision="installedActions.guardDecision.value"
      :usage-loading="data.usage.loading.value"
      @close="installedActions.closeGuard"
      @retry="installedActions.retryUsage"
    />
  </div>
</template>

<style scoped>
.updates-pane {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 16px;
}

.updates-loading {
  display: flex;
  min-height: 200px;
  align-items: center;
  justify-content: center;
}

.updates-restart {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 8px;
}

.updates-empty-card {
  display: flex;
  min-height: 340px;
  padding: 32px 24px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  background: var(--ant-color-bg-container);
  text-align: center;
}

.updates-empty-icon {
  display: flex;
  width: 52px;
  height: 52px;
  align-items: center;
  justify-content: center;
  border-radius: 14px;
  background: var(--ant-color-success-bg);
  color: var(--ant-color-success);
  font-size: 26px;
}

.updates-empty-title {
  margin: 4px 0 0;
  font-size: 16px;
  font-weight: 600;
}

.updates-empty-desc {
  margin: 0 0 8px;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
}

.updates-split {
  display: grid;
  grid-template-columns: minmax(280px, 36%) minmax(0, 1fr);
  gap: 16px;
  align-items: stretch;
}

.updates-master {
  display: flex;
  min-width: 0;
  flex-direction: column;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
  background: var(--ant-color-bg-container);
  overflow: hidden;
}

.updates-master-head {
  display: flex;
  padding: 14px 16px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.updates-master-title-wrap {
  min-width: 0;
}

.updates-master-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
}

.updates-master-sub {
  margin: 2px 0 0;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 18px;
}

.updates-master-body {
  display: flex;
  flex: 1;
  padding: 10px;
  flex-direction: column;
  gap: 12px;
}

.updates-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.update-master-item {
  display: flex;
  width: 100%;
  padding: 10px 12px;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    background-color 0.15s,
    border-color 0.15s;
}

.update-master-item:hover {
  background: var(--ant-color-fill-quaternary);
}

.update-master-item.is-selected {
  border-color: var(--ant-color-primary-border);
  background: var(--ant-color-primary-bg);
}

.update-master-item-left {
  display: flex;
  min-width: 0;
  flex: 1;
  align-items: center;
  gap: 10px;
}

.update-master-item-text {
  min-width: 0;
  flex: 1;
}

.update-master-item-name {
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.update-master-item-versions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ant-color-text-tertiary);
  font-family: var(--font-monospace);
  font-size: 11px;
  line-height: 18px;
}

.update-master-item-versions .is-next {
  color: var(--ant-color-primary);
  font-weight: 600;
}

.update-master-chevron {
  flex-shrink: 0;
  color: var(--ant-color-text-tertiary);
  font-size: 11px;
}

.updates-uptodate {
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--ant-color-border-secondary);
}

.updates-uptodate-toggle {
  display: flex;
  width: 100%;
  padding: 6px 8px;
  align-items: center;
  justify-content: space-between;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.updates-uptodate-toggle:hover {
  background: var(--ant-color-fill-quaternary);
  color: var(--ant-color-text);
}

.updates-uptodate-list {
  display: flex;
  margin-top: 6px;
  flex-direction: column;
  gap: 2px;
}

.updates-uptodate-item {
  display: flex;
  width: 100%;
  padding: 6px 8px;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.updates-uptodate-item:hover {
  background: var(--ant-color-fill-quaternary);
  color: var(--ant-color-text);
}

.updates-uptodate-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.updates-uptodate-version {
  flex-shrink: 0;
  color: var(--ant-color-text-tertiary);
  font-family: var(--font-monospace);
  font-size: 11px;
}

@media (max-width: 900px) {
  .updates-split {
    grid-template-columns: 1fr;
  }
}
</style>
