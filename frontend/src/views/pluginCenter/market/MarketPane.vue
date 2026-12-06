<script setup lang="ts">
/**
 * 「市场」页签：可折叠装机必备推荐条 + 等大卡片栅格 + 统一右侧详情抽屉。
 * 页头、细分分类、隐藏已安装、搜索和目录失败条由外壳渲染。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { DownOutlined, StarOutlined, UpOutlined } from '@ant-design/icons-vue'
import NoData from '@/components/ui/NoData.vue'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginDetailDrawer from '../components/PluginDetailDrawer.vue'
import LifecycleGuardDialog from '../installed/LifecycleGuardDialog.vue'
import { useInstalledActions } from '../installed/useInstalledActions'
import MarketCard from './MarketCard.vue'
import { useMarketGrid } from './useMarketGrid'
import {
  MARKET_CARD_GAP,
  featuredMarketEntries,
  matchesMarketFilter,
  matchesMarketTag,
  matchesSearch,
  type MarketEntryView,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

/** 首屏骨架卡片数。 */
const SKELETON_CARDS = 6

const { t } = useI18n()
const { data, installation, lock, marketQuery, marketFilter, marketTag, marketHideInstalled } =
  usePluginCenter()
const installedActions = useInstalledActions()

const bannerOpen = ref(true)
const featuredEntries = computed(() => featuredMarketEntries(data.market.value))

const entries = computed(() =>
  data.market.value.filter(
    entry =>
      matchesMarketFilter(entry, marketFilter.value) &&
      matchesMarketTag(entry, marketTag.value) &&
      (!marketHideInstalled.value || !entry.installed) &&
      matchesSearch(entry, marketQuery.value)
  )
)
const firstLoad = computed(() => data.catalog.loading.value && !data.catalog.loaded.value)
const catalogEmpty = computed(() => data.catalog.loaded.value && !data.market.value.length)
const noMatch = computed(
  () => data.catalog.loaded.value && data.market.value.length > 0 && !entries.value.length
)

const grid = ref<HTMLElement | null>(null)
const columns = useMarketGrid(
  grid,
  computed(() => (firstLoad.value ? SKELETON_CARDS : entries.value.length))
)
const gridStyle = computed(() => ({
  gridTemplateColumns: `repeat(${columns.value}, minmax(0, 1fr))`,
  gap: `${MARKET_CARD_GAP}px`,
}))

// 详情跟随目录回读：记 uid 而不是条目本身，条目消失时抽屉随之关闭。
const detailUid = ref<string | null>(null)
const detailEntry = computed(
  () => data.market.value.find(entry => entry.uid === detailUid.value) ?? null
)

const install = (entry: MarketEntryView) => {
  // 提示与回读由安装状态源负责；锁忙或界面提示不可编辑时它直接返回。
  void installation.install(entry.document)
}
</script>

<template>
  <div class="market-pane">
    <section v-if="!firstLoad && featuredEntries.length" class="market-featured">
      <div class="market-featured-head">
        <div class="market-featured-title">
          <span class="market-featured-badge">
            <StarOutlined />
            <span>{{ t('core.plugins.featured.title') }}</span>
          </span>
          <span class="market-featured-hint">{{ t('core.plugins.featured.hint') }}</span>
        </div>
        <a-button
          type="text"
          size="small"
          class="market-featured-toggle"
          @click="bannerOpen = !bannerOpen"
        >
          {{ t(bannerOpen ? 'core.plugins.featured.collapse' : 'core.plugins.featured.expand') }}
          <UpOutlined v-if="bannerOpen" />
          <DownOutlined v-else />
        </a-button>
      </div>
      <div v-if="bannerOpen" class="market-featured-list">
        <button
          v-for="entry in featuredEntries"
          :key="entry.uid"
          type="button"
          class="market-featured-chip"
          @click="detailUid = entry.uid"
        >
          <PluginAvatar :icon="entry.icon" :size="20" />
          <span class="market-featured-chip-name">{{ entry.name }}</span>
          <span class="market-featured-chip-action">{{ t('core.plugins.details') }}</span>
        </button>
      </div>
    </section>

    <NoData v-if="catalogEmpty" :description="t('core.plugins.marketEmpty')" />
    <NoData v-else-if="noMatch" :description="t('core.plugins.noMatch')" />

    <div
      v-show="firstLoad || entries.length"
      ref="grid"
      class="market-grid"
      :style="gridStyle"
      :aria-busy="firstLoad"
    >
      <template v-if="firstLoad">
        <div v-for="index in SKELETON_CARDS" :key="index" class="market-skeleton">
          <a-skeleton active :avatar="{ shape: 'square', size: 40 }" :paragraph="{ rows: 2 }" />
        </div>
      </template>
      <template v-else>
        <MarketCard
          v-for="entry in entries"
          :key="entry.uid"
          :entry="entry"
          :task="installation.taskOf(entry.uid)"
          :busy="lock.busy.value"
          @details="detailUid = entry.uid"
          @install="install(entry)"
        />
      </template>
    </div>

    <p v-if="data.market.value.length" class="market-count">
      {{ t('core.plugins.marketCount', { count: data.market.value.length }) }}
    </p>

    <PluginDetailDrawer
      :view="detailEntry"
      @close="detailUid = null"
      @lifecycle="(view, action) => installedActions.request(view, action)"
      @install="install"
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
.market-pane {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 16px;
}

.market-featured {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 16px;
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 12px;
  background: var(--ant-color-primary-bg);
}

.market-featured-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.market-featured-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.market-featured-badge {
  display: inline-flex;
  padding: 2px 8px;
  align-items: center;
  gap: 4px;
  border-radius: 6px;
  background: var(--ant-color-bg-container);
  color: var(--ant-color-primary);
  font-size: 12px;
  font-weight: 600;
}

.market-featured-hint {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
}

.market-featured-toggle {
  color: var(--ant-color-text-secondary);
}

.market-featured-list {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.market-featured-chip {
  display: inline-flex;
  padding: 5px 10px;
  align-items: center;
  gap: 8px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
  background: var(--ant-color-bg-container);
  color: var(--ant-color-text);
  font-size: 12px;
  cursor: pointer;
  transition:
    border-color 0.15s,
    color 0.15s;
}

.market-featured-chip:hover {
  border-color: var(--ant-color-primary);
  color: var(--ant-color-primary);
}

.market-featured-chip-name {
  font-weight: 500;
}

.market-featured-chip-action {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-size: 11px;
  line-height: 18px;
}

.market-grid {
  display: grid;
  grid-auto-rows: 1fr;
}

.market-skeleton {
  box-sizing: border-box;
  padding: 16px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 12px;
}

.market-count {
  margin: 0;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}
</style>
