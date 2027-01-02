<template>
  <a-layout
    style="
      position: relative;
      z-index: 1;
      flex: 1;
      min-height: 0;
      overflow: hidden;
      background: transparent;
    "
  >
    <a-layout-sider
      :width="SIDER_WIDTH"
      :collapsed="compactNavigation"
      :collapsed-width="56"
      :trigger="null"
      :theme="isDark ? 'dark' : 'light'"
      class="app-sider"
      :class="{
        'app-sider--appearance': activeAppearance,
        'app-sider--compact': compactNavigation,
      }"
    >
      <div class="sider-content">
        <a-menu
          v-model:selected-keys="selectedKeys"
          mode="inline"
          :theme="isDark ? 'dark' : 'light'"
          :items="mainMenuItems"
          @click="onMenuClick"
        />
        <!-- 测试路由分隔区域 -->
        <a-menu
          v-if="isDevelopment"
          v-model:selected-keys="selectedKeys"
          mode="inline"
          :theme="isDark ? 'dark' : 'light'"
          class="dev-menu"
          :items="devMenuItems"
          @click="onMenuClick"
        />
        <a-menu
          v-model:selected-keys="selectedKeys"
          mode="inline"
          :theme="isDark ? 'dark' : 'light'"
          class="bottom-menu"
          :items="bottomMenuItems"
          @click="onMenuClick"
        />
      </div>
    </a-layout-sider>

    <a-layout
      class="app-body"
      :class="{
        'app-body--glow': isDark && !activeAppearance,
        'app-body--compact': compactNavigation,
      }"
      style="flex: 1; min-width: 0; background: transparent"
    >
      <a-layout-content
        class="content-area"
        :class="{ 'content-area--resource-center': isResourceCenterRoute }"
        data-mas-popup-scope
      >
        <a-alert
          v-if="languageResources.error"
          type="warning"
          show-icon
          :message="t('bootstrap.i18n.failed')"
          :description="languageResources.error"
        >
          <template #action>
            <a-button :loading="languageResources.loading" @click="languageResources.refresh()">
              {{ t('bootstrap.i18n.retry') }}
            </a-button>
          </template>
        </a-alert>
        <!-- 资源中心聚合页顶栏（插件市场 / 外观市场 / 下载管理） -->
        <ResourceCenterBar />
        <!-- 独立承载 RouterView，防止外部直接向 .content-area 追加节点污染路由切换锚点。 -->
        <div
          class="router-view-host"
          :class="{ 'router-view-host--fill': isResourceCenterRoute }"
        >
          <router-view v-slot="{ Component, route: currentRoute }">
            <keep-alive :include="['SchedulerPage']">
              <component
                :is="Component"
                :key="routeViewKey(currentRoute)"
                @vue:mounted="onPageMounted"
              />
            </keep-alive>
          </router-view>
        </div>
        <!-- 专用弹层宿主，保留主区滚动与标题栏之下的层叠上下文，同时与路由容器物理隔离。 -->
        <div class="content-popup-host" data-mas-popup-host />
      </a-layout-content>
    </a-layout>
  </a-layout>
</template>

<script lang="ts" setup>
import { isDevelopmentEnvironment as isDev, isRemoteWeb } from '@/core/runtime/environment'
import { useMediaQuery } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import {
  AppstoreOutlined,
  BugOutlined,
  CalendarOutlined,
  ControlOutlined,
  DatabaseOutlined,
  FileTextOutlined,
  HistoryOutlined,
  HomeOutlined,
  SettingOutlined,
  UnorderedListOutlined,
  ToolOutlined,
} from '@ant-design/icons-vue'
import { computed, watch } from 'vue'
import type { Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useTheme } from '@/core/appearance/useTheme'
import { useRouteLock } from '@/core/navigation/useRouteLock'
import type { MenuProps } from 'ant-design-vue'
import type { AppearanceMenuIconKey } from '@/core/appearance/appearance'
import { createAppearanceMenuIcon } from './appearanceMenuIcon'
import ResourceCenterBar from './ResourceCenterBar.vue'
import { useBackendI18nStore } from '@/core/i18n/backendI18n'
import { resetContentScroll } from '@/modules/scripts/scriptListScroll'
import { routeViewKey } from '@/core/navigation/editorNavigation'

const emit = defineEmits<{ pageReady: [] }>()

const { t } = useI18n()
const languageResources = useBackendI18nStore()

const SIDER_WIDTH = 160
const narrowViewport = useMediaQuery('(max-width: 720px)')
const compactNavigation = computed(() => isRemoteWeb && narrowViewport.value)

const router = useRouter()
const route = useRoute()
const { isDark, activeAppearance } = useTheme()
const { isRouteLocked, triggerBlockCallback } = useRouteLock()

function onPageMounted(): void {
  emit('pageReady')
}

// 内容区由布局滚动，查询参数变化不会切换滚动位置。
watch(() => route.path, resetContentScroll)

// 菜单图标依次使用外观包的专属图标、默认图标和内置图标。
const icon =
  (key: AppearanceMenuIconKey, Comp: Component, menuIcons = activeAppearance.value?.menuIconUrls) =>
  () =>
    createAppearanceMenuIcon(key, Comp, menuIcons)

// 调试入口与路由同时要求开发构建和开发环境，避免指向已裁剪的页面。
const isDevelopment = import.meta.env.DEV && isDev

const mainMenuItems = computed(() => /* 按当前语言生成脚本、计划和调度的主导航项。 */ [
  { key: '/home', label: t('core.comp.home'), icon: icon('home', HomeOutlined) },
  { key: '/scripts', label: t('core.comp.scripts'), icon: icon('scripts', FileTextOutlined) },
  { key: '/plans', label: t('core.comp.plans'), icon: icon('plans', CalendarOutlined) },
  {
    key: '/games',
    label: t('core.games.title'),
    icon: icon('emulators', DatabaseOutlined),
  },
  { key: '/queue', label: t('core.comp.queue'), icon: icon('queue', UnorderedListOutlined) },
  {
    key: '/scheduler',
    label: t('core.comp.scheduler'),
    icon: icon('scheduler', ControlOutlined),
  },
])

// 开发环境专用菜单项
const devMenuItems = computed(() => [
  {
    key: '/TestRouter',
    label: t('core.comp.testRoute'),
    icon: icon('testRouter', SettingOutlined),
  },
  { key: '/OCRdev', label: t('core.comp.ocrTest'), icon: icon('ocrDev', SettingOutlined) },
  {
    key: '/OverlayMaskDev',
    label: t('core.comp.overlayEasterEggTest'),
    icon: icon('overlayMaskDev', SettingOutlined),
  },
  ...(isDevelopment
    ? [
        {
          key: '/update-download-dev',
          label: t('core.comp.updateDownloadTest'),
          icon: icon('updateDownloadDev', BugOutlined),
        },
      ]
    : []),
])

const bottomMenuItems = computed(() => [
  { key: '/tools', label: t('core.tools.title'), icon: icon('tools', ToolOutlined) },
  { key: '/history', label: t('core.comp.history'), icon: icon('history', HistoryOutlined) },
  {
    key: '/resources',
    label: t('core.resourceCenter.title'),
    icon: icon('themeStore', AppstoreOutlined),
  },
  { key: '/settings', label: t('core.comp.settings'), icon: icon('settings', SettingOutlined) },
])

type MenuEntry = NonNullable<MenuProps['items']>[number]
type KeyedMenuEntry = Exclude<MenuEntry, null> & { key: string | number }

const hasMenuKey = (item: MenuEntry): item is KeyedMenuEntry =>
  item !== null && 'key' in item && item.key !== undefined

const flattenMenuItems = (items: readonly MenuEntry[]): MenuEntry[] => {
  const flattened: MenuEntry[] = []
  for (const item of items) {
    if (!item) continue
    flattened.push(item)
    if ('children' in item && item.children) {
      flattened.push(...flattenMenuItems(item.children))
    }
  }
  return flattened
}

const allItems = computed(() => [
  ...mainMenuItems.value,
  ...(isDevelopment ? devMenuItems.value : []),
  ...bottomMenuItems.value,
])

const flatItems = computed(() => flattenMenuItems(allItems.value))

const isResourceCenterRoute = computed(() => {
  const path = route.path
  return (
    path === '/plugins' ||
    path === '/plugins/market' ||
    path === '/plugins/updates' ||
    path === '/theme-store' ||
    path === '/downloads'
  )
})

// 选中项：优先精确匹配，再按路径边界匹配当前菜单（插件市场/外观市场/下载管理统一归属资源中心）。
const selectedKeys = computed(() => {
  const path = route.path
  if (
    path === '/resources' ||
    path === '/theme-store' ||
    path === '/downloads' ||
    path === '/plugins' ||
    path.startsWith('/plugins/')
  ) {
    return ['/resources']
  }
  const matched = flatItems.value
    .filter(hasMenuKey)
    .filter(item => {
      const key = String(item.key)
      return path === key || path.startsWith(`${key}/`)
    })
    .sort((left, right) => String(right.key).length - String(left.key).length)[0]
  return [matched?.key || '/home']
})

const onMenuClick: MenuProps['onClick'] = info => {
  const target = String(info.key)

  // 检查路由是否被锁定
  if (isRouteLocked.value) {
    // 如果路由被锁定，触发回调而不进行路由跳转
    triggerBlockCallback(target)
    return
  }

  if (
    import.meta.env.DEV &&
    target === '/update-download-dev' &&
    isDevelopment &&
    !router.hasRoute('UpdateDownloadDev')
  ) {
    router.addRoute({
      path: '/update-download-dev',
      name: 'UpdateDownloadDev',
      component: () => import('@/modules/devtools/UpdateDownloadDev.vue'),
      meta: { title: t('core.comp.updateDownloadTest'), skipGuard: true },
    })
  }

  if (route.path !== target) router.push(target)
}
</script>

<style scoped>
/* 侧栏与卡片同为表面层，不跟随主题色；外观包和自定义背景保留各自的表面色。 */
.app-sider {
  background: var(--app-sider-bg, var(--ant-color-bg-container));
  border-right: 1px solid var(--app-sider-border-color, var(--ant-color-border-secondary));
}

.app-sider--appearance {
  border-right-color: var(--ant-color-border);
}

.app-sider--appearance,
html.appearance-background-custom .app-sider {
  background: var(--app-appearance-elevated-surface-bg);
}

.sider-content {
  height: 100%;
  display: flex;
  flex-direction: column;
  padding: 10px 3px;
}

.sider-content :deep(.ant-menu) {
  border-inline-end: none !important;
  background: transparent !important;
}

/* 菜单项外框居中（左右留空），内容左对齐 */
.sider-content :deep(.ant-menu .ant-menu-item) {
  color: var(--ant-color-text);
  margin: 2px auto;
  /* 水平居中 */
  width: calc(100% - 16px);
  /* 两侧各留 8px 空隙 */
  border-radius: 8px;
  padding: 5px 16px !important;
  /* 左右内边距 */
  line-height: 36px;
  height: 40px;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  /* 左对齐图标与文字 */
  gap: 6px;
  transition:
    background 0.16s ease,
    color 0.16s ease;
  text-align: left;
}

.sider-content :deep(.ant-menu .ant-menu-submenu) {
  width: calc(100% - 16px);
  margin: 2px auto;
  border-radius: 8px;
}

.sider-content :deep(.ant-menu .ant-menu-submenu-title) {
  height: 40px;
  margin: 0;
  padding: 5px 16px !important;
  line-height: 30px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--ant-color-text);
  transition:
    background 0.16s ease,
    color 0.16s ease;
}

.sider-content :deep(.ant-menu .ant-menu-submenu-title .anticon) {
  color: var(--ant-color-text-secondary);
  font-size: 18px;
}

.sider-content :deep(.ant-menu .ant-menu-submenu-title:hover) {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-text);
}

.sider-content :deep(.ant-menu .ant-menu-submenu > .ant-menu) {
  background: transparent !important;
}

.sider-content :deep(.ant-menu .ant-menu-submenu .ant-menu-item) {
  width: calc(100% - 8px);
  margin: 2px 4px;
  padding-left: 40px !important;
  height: 36px;
  line-height: 32px;
}

.sider-content :deep(.ant-menu .ant-menu-item .anticon) {
  color: var(--ant-color-text-secondary);
  font-size: 18px;
  line-height: 1;
  transition: color 0.16s ease;
  margin-right: 0;
}

.sider-content :deep(.appearance-menu-icon) {
  width: 24px;
  height: 24px;
  object-fit: contain;
  flex: 0 0 24px;
}

.sider-content :deep(.appearance-menu-icon + .ant-menu-title-content) {
  margin-inline-start: 0 !important;
}

/* Hover */
.sider-content :deep(.ant-menu .ant-menu-item:hover) {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-text);
}

.sider-content :deep(.ant-menu .ant-menu-item:hover .anticon) {
  color: var(--ant-color-text);
}

/* Selected */
.sider-content :deep(.ant-menu .ant-menu-item-selected) {
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-text) !important;
  font-weight: 500;
}

.sider-content :deep(.ant-menu .ant-menu-item-selected .anticon) {
  color: var(--ant-color-text-secondary);
}

.sider-content :deep(.ant-menu-light .ant-menu-item::after),
.sider-content :deep(.ant-menu-dark .ant-menu-item::after) {
  display: none;
}

/* 开发菜单区域 - 添加上边距以创建视觉分隔 */
.dev-menu {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--ant-color-border);
}

.bottom-menu {
  margin-top: auto;
}

.app-body {
  position: relative;
  isolation: isolate;
}

.app-body::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  opacity: 0;
  background:
    radial-gradient(
      ellipse 75% 65% at 10% 0%,
      color-mix(in srgb, var(--ant-color-primary) 20%, transparent),
      transparent 75%
    ),
    radial-gradient(
      ellipse 65% 75% at 100% 100%,
      color-mix(in srgb, var(--ant-color-primary) 10%, transparent),
      transparent 75%
    );
  transition: opacity var(--app-theme-transition-duration) ease;
}

.app-body--glow::before {
  opacity: 1;
}

/* 背景图片自行提供氛围，避免再叠加主题光晕。 */
html.appearance-background-custom .app-body::before {
  opacity: 0;
}

.content-area {
  position: relative;
  z-index: 1;
  min-height: 0;
  overflow: auto;
  scrollbar-width: none;
  -ms-overflow-style: none;
  padding: var(--app-page-gutter);
}

.content-area::-webkit-scrollbar {
  display: none;
}

.content-area--resource-center {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.router-view-host,
.content-popup-host {
  display: contents;
}

.router-view-host--fill {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

/* 资源中心子页的 PageHeader 降级为紧凑单行标题+页签工具栏 */
.router-view-host--fill :deep(.app-page-header) {
  margin-bottom: 8px;
  align-items: center;
}

.router-view-host--fill :deep(.app-page-header .app-page-title) {
  font-size: 16px;
  line-height: 22px;
  font-weight: 600;
  white-space: nowrap;
}

.router-view-host--fill :deep(.page-header-meta) {
  flex-wrap: wrap;
  gap: 12px;
}

.router-view-host--fill :deep(.resource-sub-divider) {
  flex: 0 0 auto;
  width: 1px;
  height: 14px;
  background: var(--ant-color-border-secondary);
}

.router-view-host--fill :deep(.resource-sub-tabs) {
  flex: 0 1 auto;
  min-width: 0;
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-nav) {
  margin: 0;
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-nav::before) {
  display: none;
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-content-holder) {
  display: none;
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-tab) {
  padding: 5px 0;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  line-height: 20px;
  transition: color 0.16s ease;
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-tab + .ant-tabs-tab) {
  margin-left: 18px;
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-tab:hover),
.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-tab-active .ant-tabs-tab-btn) {
  color: var(--ant-color-primary);
}

.router-view-host--fill :deep(.resource-sub-tabs .ant-tabs-ink-bar) {
  height: 2px;
  border-radius: 1px;
  background: var(--ant-color-primary);
}
</style>

<!-- 使用标准 Sider 布局，去除 fixed 与 marginLeft，保持菜单样式与滚动行为 -->
