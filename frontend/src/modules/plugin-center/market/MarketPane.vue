<script setup lang="ts">
/**
 * 「市场」页签：可折叠装机必备推荐条 + 等大卡片栅格 + 统一居中详情弹窗。
 * 页头、细分分类、隐藏已安装、搜索和目录失败条由外壳渲染。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { DownOutlined, StarOutlined, UpOutlined } from '@ant-design/icons-vue'
import PluginAvatar from '../components/PluginAvatar.vue'
import PluginEmptyState from '../components/PluginEmptyState.vue'
import PluginDetailModal from '../components/PluginDetailModal.vue'
import LifecycleGuardDialog from '../installed/LifecycleGuardDialog.vue'
import { useInstalledActions } from '../installed/useInstalledActions'
import MarketCard from './MarketCard.vue'
import MarketCardSkeleton from './MarketCardSkeleton.vue'
import { useMarketGrid } from './useMarketGrid'
import {
  MARKET_CARD_GAP,
  featuredMarketEntries,
  matchesMarketTag,
  matchesSearch,
  type MarketEntryView,
} from '../pluginCenterModel'
import { usePluginCenter } from '../usePluginCenter'

/** 首屏骨架卡片数。 */
const SKELETON_CARDS = 6

const { t } = useI18n()
const { data, installation, marketQuery, marketTag, marketHideInstalled } = usePluginCenter()
const installedActions = useInstalledActions()

const bannerOpen = ref(true)
const featuredEntries = computed(() => featuredMarketEntries(data.market.value))

const entries = computed(() =>
  data.market.value.filter(
    entry =>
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
const skeletonColumns = useMarketGrid(
  grid,
  computed(() => SKELETON_CARDS)
)
const columns = useMarketGrid(
  grid,
  computed(() => entries.value.length)
)
const createGridStyle = (columnCount: number) => ({
  gridTemplateColumns: `repeat(${columnCount}, minmax(0, 1fr))`,
  gap: `${MARKET_CARD_GAP}px`,
})
const skeletonGridStyle = computed(() => createGridStyle(skeletonColumns.value))
const gridStyle = computed(() => createGridStyle(columns.value))

// 详情跟随目录回读：记 uid 而不是条目本身，条目消失时抽屉随之关闭。
const detailUid = ref<string | null>(null)
const detailEntry = computed(
  () => data.market.value.find(entry => entry.uid === detailUid.value) ?? null
)

const install = (entry: MarketEntryView) => {
  // 提示与回读由安装状态源负责；提示不可编辑时它直接返回。
  void installation.install(entry.document)
}
const cancelInstall = (entry: MarketEntryView) => {
  void installation.cancel(entry.uid)
}

const resetMarketFilters = () => {
  marketTag.value = null
  marketQuery.value = ''
  marketHideInstalled.value = true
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
      <Transition name="market-featured-collapse">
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
      </Transition>
    </section>

    <PluginEmptyState v-if="catalogEmpty" :title="t('core.plugins.marketEmpty')" />
    <PluginEmptyState
      v-else-if="noMatch"
      :title="t('core.plugins.noMatchTitle')"
      :description="t('core.plugins.noMatchDesc')"
    >
      <a-button type="primary" @click="resetMarketFilters">{{
        t('core.plugins.showAllMarket')
      }}</a-button>
    </PluginEmptyState>

    <div
      v-show="firstLoad || entries.length"
      ref="grid"
      class="market-grid-stage"
      :aria-busy="firstLoad"
    >
      <Transition name="skeleton-fade">
        <div
          v-if="firstLoad"
          class="market-grid market-skeleton-grid"
          :style="skeletonGridStyle"
          aria-hidden="true"
        >
          <MarketCardSkeleton v-for="index in SKELETON_CARDS" :key="index" />
        </div>
      </Transition>
      <div
        v-if="!firstLoad && entries.length"
        class="market-grid market-card-grid"
        :style="gridStyle"
      >
        <MarketCard
          v-for="(entry, index) in entries"
          :key="entry.uid"
          :style="{ '--card-stagger-index': String(Math.min(index, 8)) }"
          :entry="entry"
          :task="installation.taskOf(entry.uid)"
          :busy="installation.installBlocked.value"
          @details="detailUid = entry.uid"
          @install="install(entry)"
          @cancel="cancelInstall(entry)"
        />
      </div>
    </div>

    <p v-if="data.market.value.length" class="market-count">
      {{ t('core.plugins.marketCount', { count: data.market.value.length }) }}
    </p>

    <PluginDetailModal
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
  gap: var(--space-6);
}

.market-featured {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 16px;
  background: var(--ant-color-primary-bg);
  box-shadow: var(--elevation-0);
}

.market-featured-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.market-featured-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.market-featured-badge {
  display: inline-flex;
  padding: var(--space-1) var(--space-2);
  align-items: center;
  gap: var(--space-1);
  border-radius: 8px;
  background: var(--ant-color-bg-container);
  color: var(--ant-color-primary);
  font-size: 12px;
  font-weight: 600;
  line-height: 20px;
}

.market-featured-hint {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}

.market-featured-toggle {
  color: var(--ant-color-text-secondary);
  transition: color var(--duration-micro) var(--ease-move);
}

.market-featured-toggle:hover {
  color: var(--ant-color-primary);
}

.market-featured-list {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.market-featured-collapse-enter-active {
  transition:
    opacity var(--duration-component) var(--ease-enter),
    transform var(--duration-component) var(--ease-enter);
}

.market-featured-collapse-leave-active {
  transition:
    opacity var(--duration-micro) var(--ease-exit),
    transform var(--duration-micro) var(--ease-exit);
}

.market-featured-collapse-enter-from,
.market-featured-collapse-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

.market-featured-chip {
  display: inline-flex;
  padding: var(--space-1) var(--space-3);
  align-items: center;
  gap: var(--space-2);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-0);
  color: var(--ant-color-text);
  font-size: 12px;
  line-height: 20px;
  cursor: pointer;
  transition:
    border-color var(--duration-micro) var(--ease-move),
    box-shadow var(--duration-micro) var(--ease-move),
    color var(--duration-micro) var(--ease-move),
    transform var(--duration-micro) var(--ease-move);
}

.market-featured-chip:hover {
  border-color: var(--ant-color-primary);
  box-shadow: var(--elevation-1);
  color: var(--ant-color-primary);
  transform: translateY(-1px);
}

.market-featured-chip:active {
  box-shadow: var(--elevation-0);
  transform: translateY(1px);
}

.market-featured-chip-name {
  font-weight: 500;
}

.market-featured-chip-action {
  padding: 0 var(--space-2);
  border-radius: 4px;
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
  font-size: 12px;
  line-height: 20px;
}

.market-grid-stage {
  position: relative;
  min-width: 0;
}

.market-grid {
  display: grid;
  align-items: stretch;
}

.skeleton-fade-leave-active {
  position: absolute;
  top: 0;
  right: 0;
  left: 0;
  z-index: 1;
  pointer-events: none;
  transition: opacity var(--duration-component) var(--ease-exit);
}

.skeleton-fade-leave-to {
  opacity: 0;
}

.market-count {
  margin: 0;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
}
</style>
