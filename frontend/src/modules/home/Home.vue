<template>
  <div class="home-page">
    <PageHeader>
      <template #title>
        <h1 class="home-title app-page-title">{{ greeting }}</h1>
      </template>
      <template #actions>
        <a-button
          :type="layoutDrawerOpen ? 'primary' : 'default'"
          class="layout-edit-button"
          @click="layoutDrawerOpen = !layoutDrawerOpen"
        >
          <template #icon>
            <EditOutlined />
          </template>
          {{ t('core.home.editLayout') }}
        </a-button>
        <a-button
          type="primary"
          ghost
          :loading="noticeLoading"
          class="notice-button"
          @click="showNotice"
        >
          <template #icon>
            <BellOutlined />
          </template>
          {{ t('core.home.viewNotice') }}
        </a-button>
      </template>
    </PageHeader>

    <NoticeModal
      v-model:visible="noticeVisible"
      :notice-data="noticeData"
      @confirmed="onNoticeConfirmed"
    />

    <HomeLayoutDrawer
      v-model:open="layoutDrawerOpen"
      :modules="homeModules"
      :activity-modules="homeActivityModules"
      :carousel-autoplay="carouselAutoplay"
      @reorder="reorderHomeModules"
      @reorder-activities="reorderActivityModules"
      @visibility-change="setHomeModuleShown"
      @autoplay-change="setCarouselAutoplay"
    />

    <div v-if="layoutReady" class="home-content">
      <template v-for="(moduleKey, moduleIdx) in renderedTopLevelOrder" :key="moduleKey">
        <section
          v-if="moduleKey === 'hero-pair'"
          class="home-module home-hero-grid app-stagger-item"
          :style="{ animationDelay: `${Math.min(moduleIdx, 5) * 38}ms` }"
        >
          <HomeCommandCard
            :selected-task-ids="selectedHomeTaskIds"
            :is-bootstrapping="isBootstrapping"
            :command-title="commandTitle"
            :command-author="commandAuthor"
            :scheduler-task-options="schedulerTaskOptions"
            :scheduler-tasks-loading="schedulerTasksLoading"
            :scheduler-tasks-unavailable="schedulerTasksUnavailable"
            :starting-home-task="startingHomeTask"
            @update:selected-task-ids="updateSelectedHomeTaskIds"
            @dropdown-visible-change="onSchedulerDropdownVisibleChange"
            @start="startHomeTask"
            @refresh-greeting="refreshGreeting"
          />

          <section class="satellite-animation-section app-page-surface">
            <template v-if="homeSatelliteStore.initialized">
              <SatelliteClassic
                v-if="homeSatelliteStore.style === 'classic'"
                :key="satelliteDeclarationsKey"
                v-show="!performanceStore.isBackgrounded"
              />
              <SatelliteAnimation
                v-else
                :key="satelliteDeclarationsKey"
                v-show="!performanceStore.isBackgrounded"
              />
            </template>
          </section>
        </section>

        <section
          v-else-if="isHomeModuleVisible(moduleKey)"
          class="home-module app-stagger-item"
          :style="{ animationDelay: `${Math.min(moduleIdx, 5) * 38}ms` }"
        >
          <HomeCommandCard
            v-if="moduleKey === 'command'"
            :selected-task-ids="selectedHomeTaskIds"
            :is-bootstrapping="isBootstrapping"
            :command-title="commandTitle"
            :command-author="commandAuthor"
            :scheduler-task-options="schedulerTaskOptions"
            :scheduler-tasks-loading="schedulerTasksLoading"
            :scheduler-tasks-unavailable="schedulerTasksUnavailable"
            :starting-home-task="startingHomeTask"
            @update:selected-task-ids="updateSelectedHomeTaskIds"
            @dropdown-visible-change="onSchedulerDropdownVisibleChange"
            @start="startHomeTask"
            @refresh-greeting="refreshGreeting"
          />

          <HomeQuickActionsCard v-else-if="moduleKey === 'quick'" />

          <section
            v-else-if="moduleKey === 'satellite'"
            class="satellite-animation-section app-page-surface"
          >
            <template v-if="homeSatelliteStore.initialized">
              <SatelliteClassic
                v-if="homeSatelliteStore.style === 'classic'"
                :key="satelliteDeclarationsKey"
                v-show="!performanceStore.isBackgrounded"
              />
              <SatelliteAnimation
                v-else
                :key="satelliteDeclarationsKey"
                v-show="!performanceStore.isBackgrounded"
              />
            </template>
          </section>

          <HomeProxyCard
            v-else-if="moduleKey === 'proxy'"
            :loading="loading"
            :proxy-data="proxyData"
          />

          <!-- 各游戏共用主视觉与活动侧栏，卡池、资源关卡等补充内容按需放在下方。 -->
          <HomeActivityCarousel
            v-else-if="moduleKey === 'activities'"
            :items="activities.panels.value"
            :autoplay="carouselAutoplay"
            @refresh="activities.refresh"
            @select="activities.select"
            @action="activities.action"
            @dismiss="clearOverviewError"
          />
        </section>
      </template>
    </div>

    <HomeBackToTop />
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, onMounted, watch } from 'vue'
import { BellOutlined, EditOutlined } from '@ant-design/icons-vue'
import { PageHeader } from '@/shared/ui'
import NoticeModal from '@/core/ui/NoticeModal.vue'
import SatelliteAnimation from '@/modules/home/components/SatelliteAnimation.vue'
import SatelliteClassic from '@/modules/home/components/SatelliteClassic.vue'
import { useAppInitialization } from '@/core/lifecycle/useAppInitialization'
import { usePluginRegistry } from '@/core/plugins/usePluginScriptTypes'
import HomeActivityCarousel from '@/modules/home/components/HomeActivityCarousel.vue'
import HomeBackToTop from '@/modules/home/components/HomeBackToTop.vue'
import HomeCommandCard from '@/modules/home/components/HomeCommandCard.vue'
import HomeLayoutDrawer from '@/modules/home/components/HomeLayoutDrawer.vue'
import HomeProxyCard from '@/modules/home/components/HomeProxyCard.vue'
import HomeQuickActionsCard from '@/modules/home/components/HomeQuickActionsCard.vue'
import { useHomeActivities } from '@/modules/home/useHomeActivities'
import { useHomeLayout } from '@/modules/home/useHomeLayout'
import { useHomeNotice } from '@/modules/home/useHomeNotice'
import { useHomeOverview } from '@/modules/home/useHomeOverview'
import { useHomeQuickStart } from '@/modules/home/useHomeQuickStart'
import { usePerformanceStore } from '@/core/appearance/performance'
import { useHomeSatelliteStore } from '@/modules/home/public/homeSatelliteStore'

defineOptions({
  name: 'HomeView',
})

const { isBootstrapping } = useAppInitialization()
const pluginRegistry = usePluginRegistry(computed(() => !isBootstrapping.value))
// 复用注册表的配置更新通知；专项启停、升级或图标可用性改变时重建现有卫星组件。
const satelliteDeclarationsKey = computed(() =>
  Object.values(pluginRegistry.data.value?.data ?? {})
    .flatMap(({ providedScript, info, iconPng }) =>
      providedScript?.activityGame
        ? [
            `${providedScript.scriptKey}:${providedScript.activityGame}:${info?.version ?? ''}:${Boolean(iconPng)}`,
          ]
        : []
    )
    .sort()
    .join('|')
)
const performanceStore = usePerformanceStore()
// 卫星样式读到之前先不出卫星，免得先按默认建一遍再换成用户选的那种
const homeSatelliteStore = useHomeSatelliteStore()
void homeSatelliteStore.load()
const {
  layoutReady,
  layoutDrawerOpen,
  homeTopLevelOrder,
  homeModules,
  homeActivityModules,
  visibleActivityKeys,
  carouselAutoplay,
  loadHomeLayout,
  loadManagedActivityModules,
  reorderHomeModules,
  reorderActivityModules,
  setHomeModuleShown,
  setCarouselAutoplay,
  isHomeModuleVisible,
} = useHomeLayout()
const { noticeVisible, noticeData, noticeLoading, fetchNoticeData, onNoticeConfirmed, showNotice } =
  useHomeNotice()
const {
  commandTitle,
  commandAuthor,
  refreshGreeting,
  schedulerTasksLoading,
  schedulerTasksUnavailable,
  startingHomeTask,
  schedulerTaskOptions,
  selectedHomeTaskIds,
  restoreSelectedHomeTaskIds,
  updateSelectedHomeTaskIds,
  fetchSchedulerTaskOptions,
  onSchedulerDropdownVisibleChange,
  startHomeTask,
} = useHomeQuickStart()
const {
  loading,
  error,
  hasSnapshot,
  /** 今日开放的资源收集关卡，给明日方舟卡片用 */
  resourceData,
  proxyData,
  clearOverviewError,
  fetchOverviewData,
} = useHomeOverview()

const { t } = useI18n()

// 宽屏首屏编排：当命令启动区与卫星区域均可见且处于首屏前三项时并置排布
const pairHeroModules = computed(() => {
  if (!isHomeModuleVisible('command') || !isHomeModuleVisible('satellite')) return false
  const cmdIdx = homeTopLevelOrder.value.indexOf('command')
  const satIdx = homeTopLevelOrder.value.indexOf('satellite')
  return cmdIdx >= 0 && satIdx >= 0 && cmdIdx <= 2 && satIdx <= 2
})

const renderedTopLevelOrder = computed<Array<(typeof homeTopLevelOrder.value)[number] | 'hero-pair'>>(
  () => {
    if (!pairHeroModules.value) return homeTopLevelOrder.value
    const result: Array<(typeof homeTopLevelOrder.value)[number] | 'hero-pair'> = []
    let inserted = false
    for (const key of homeTopLevelOrder.value) {
      if (key === 'command' || key === 'satellite') {
        if (!inserted) {
          result.push('hero-pair')
          inserted = true
        }
        continue
      }
      result.push(key)
    }
    return result
  }
)

const activities = useHomeActivities({
  visibleKeys: visibleActivityKeys,
  resources: resourceData,
  resourceError: error,
})

// 布局加载后只启动可见模块；隐藏或卸载时由各数据源停止重试与请求。
for (const [moduleKey, source] of activities.sources) {
  watch(
    () => layoutReady.value && isHomeModuleVisible('activities') && isHomeModuleVisible(moduleKey),
    visible => (visible ? source.start() : source.stop()),
    { immediate: true }
  )
}

const greeting = computed(() => {
  const hour = new Date().getHours()
  if (hour >= 5 && hour < 11) {
    return t('core.home.greeting.morning')
  } else if (hour >= 11 && hour < 14) {
    return t('core.home.greeting.noon')
  } else if (hour >= 14 && hour < 18) {
    return t('core.home.greeting.afternoon')
  } else if (hour >= 18 && hour < 23) {
    return t('core.home.greeting.evening')
  } else {
    return t('core.home.greeting.night')
  }
})

const loadHomeData = async () => {
  void loadManagedActivityModules()
  await restoreSelectedHomeTaskIds()
  fetchSchedulerTaskOptions({ quiet: true })
  fetchOverviewData()
  fetchNoticeData()
}

onMounted(async () => {
  await loadHomeLayout()

  if (isBootstrapping.value) {
    // 已有快照时直接展示内容，刷新不再用骨架遮挡；无快照时显示加载态
    if (!hasSnapshot.value) {
      loading.value = true
    }
    noticeLoading.value = true

    const stopWatching = watch(isBootstrapping, bootstrapping => {
      if (bootstrapping) {
        return
      }

      stopWatching()
      loadHomeData()
    })
    return
  }

  loadHomeData()
})
</script>

<style scoped>
.layout-edit-button {
  min-width: 104px;
}

.notice-button {
  min-width: 120px;
}

.home-content {
  display: flex;
  flex-direction: column;
  gap: var(--app-page-content-gap);
}

.satellite-animation-section {
  width: 100%;
  margin-top: 0;
  overflow: hidden;
}

.home-module {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.home-hero-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(320px, 0.85fr);
  gap: var(--app-page-content-gap);
  align-items: stretch;
}

.home-hero-grid :deep(.command-card) {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.home-hero-grid :deep(.command-card > .ant-card-body) {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.home-hero-grid :deep(.command-panel) {
  grid-template-columns: 1fr;
  gap: 18px;
}

.home-hero-grid :deep(.scheduler-launcher) {
  padding: 16px 0 0;
  border-left: none;
  border-top: 1px solid var(--app-border, var(--ant-color-border));
}

.home-hero-grid .satellite-animation-section {
  min-height: 310px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.home-hero-grid .satellite-animation-section :deep(.satellite-container) {
  height: 310px;
}

@media (max-width: 1279px) {
  .home-hero-grid {
    grid-template-columns: 1fr;
  }

  .home-hero-grid .satellite-animation-section {
    min-height: 270px;
  }

  .home-hero-grid .satellite-animation-section :deep(.satellite-container) {
    height: 270px;
  }
}
</style>
