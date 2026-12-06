<script setup lang="ts">
/**
 * 「已安装」页签：按核心、专项适配、扩展、本地源码可折叠分组的紧凑卡片网格。
 * 点击卡片打开右侧详情抽屉；停用/卸载依然走 LifecycleGuardDialog 拦截保护。
 */
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { DownOutlined, RightOutlined } from '@ant-design/icons-vue'
import NoData from '@/components/ui/NoData.vue'
import PluginDetailDrawer from '../components/PluginDetailDrawer.vue'
import {
  groupInstalled,
  matchesInstalledCategory,
  matchesInstalledStatus,
  matchesSearch,
  type MarketEntryView,
  type PluginCategory,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'
import InstalledRow from './InstalledRow.vue'
import LifecycleGuardDialog from './LifecycleGuardDialog.vue'
import { useInstalledActions } from './useInstalledActions'

const SKELETON_CARDS = 4

const { t } = useI18n()
const router = useRouter()
const { data, installation, installedQuery, installedCategory, installedStatus } = usePluginCenter()
const actions = useInstalledActions()

const collapsed = reactive<Record<PluginCategory, boolean>>({
  core: false,
  specialized: false,
  extension: false,
  local: false,
})
const toggleGroup = (category: PluginCategory) => {
  collapsed[category] = !collapsed[category]
}

// 详情跟随列表回读：记录 uid，卸载/消失时自动关闭抽屉。
const detailUid = ref<string | null>(null)
const detailView = computed(
  () => data.installed.value.find(view => view.uid === detailUid.value) ?? null
)

const firstLoad = computed(() => data.registry.loading.value && !data.registry.loaded.value)
const unfiltered = computed(
  () =>
    installedCategory.value === 'all' &&
    installedStatus.value === 'all' &&
    !installedQuery.value.trim()
)
const groups = computed(() =>
  groupInstalled(
    data.installed.value.filter(
      view =>
        matchesInstalledCategory(view, installedCategory.value) &&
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

const goMarket = () => router.push({ name: 'PluginMarket' })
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
      <section v-for="group in groups" :key="group.category" class="installed-group">
        <button
          type="button"
          class="installed-group-header"
          :aria-expanded="!collapsed[group.category]"
          @click="toggleGroup(group.category)"
        >
          <RightOutlined v-if="collapsed[group.category]" class="installed-group-chevron" />
          <DownOutlined v-else class="installed-group-chevron" />
          <span class="installed-group-title">{{ t(`core.plugins.group.${group.category}`) }}</span>
          <span class="installed-group-count">{{ group.views.length }}</span>
        </button>

        <div v-show="!collapsed[group.category]" class="installed-grid">
          <InstalledRow
            v-for="view in group.views"
            :key="view.uid"
            :view="view"
            @details="detailUid = view.uid"
            @lifecycle="action => actions.request(view, action)"
            @upgrade="actions.upgrade(view)"
          />
        </div>
      </section>

      <NoData
        v-if="empty"
        :description="
          t(
            empty === 'none'
              ? 'core.plugins.empty'
              : empty === 'noMatch'
                ? 'core.plugins.noMatch'
                : 'core.plugins.onlyCore'
          )
        "
      >
        <a-button v-if="empty !== 'noMatch'" type="primary" @click="goMarket">{{
          t('core.plugins.goMarket')
        }}</a-button>
      </NoData>
    </template>

    <PluginDetailDrawer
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

.installed-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.installed-group-header {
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
  grid-template-columns: repeat(auto-fill, minmax(380px, 1fr));
  gap: 12px;
}

.installed-skeleton-card {
  padding: 14px 16px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
}

@media (max-width: 480px) {
  .installed-grid {
    grid-template-columns: 1fr;
  }
}
</style>
