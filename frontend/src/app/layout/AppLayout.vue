<template>
  <a-layout class="orbital-shell" :class="{ 'orbital-shell--compact': compactNavigation }">
    <a-layout-sider
      :width="SIDER_WIDTH"
      :collapsed="compactNavigation"
      :collapsed-width="58"
      :trigger="null"
      :theme="isDark ? 'dark' : 'light'"
      class="app-sider"
      :class="{
        'app-sider--appearance': activeAppearance,
        'app-sider--compact': compactNavigation,
      }"
    >
      <div class="sider-content">
        <nav
          ref="navScrollRef"
          class="sider-nav-scroll"
          :aria-label="t('core.comp.home')"
        >
          <SelectionIndicator
            :container-ref="navScrollRef"
            :active-key="activeNavKey"
            variant="nav"
            :traverse-ordered="true"
            :motion-enabled="performanceStore.effectiveInterfaceMotion"
            :layout-key="`${compactNavigation ? 'compact' : 'full'}-${isDevelopment ? 'dev' : 'prod'}`"
          />

          <div class="nav-group">
            <button
              v-for="item in mainNavItems"
              :key="item.key"
              type="button"
              class="nav-item"
              :class="{ 'nav-item--active': activeNavKey === item.key }"
              :data-selection-key="item.key"
              :title="compactNavigation ? item.label : undefined"
              :aria-current="activeNavKey === item.key ? 'page' : undefined"
              @click="navigateMenu(item.key)"
            >
              <span class="nav-item-icon" aria-hidden="true">
                <component :is="item.icon" />
              </span>
              <span v-if="!compactNavigation" class="nav-item-label">{{ item.label }}</span>
            </button>
          </div>

          <div v-if="isDevelopment" class="nav-divider" aria-hidden="true" />
          <div v-if="isDevelopment" class="nav-group">
            <button
              v-for="item in devNavItems"
              :key="item.key"
              type="button"
              class="nav-item"
              :class="{ 'nav-item--active': activeNavKey === item.key }"
              :data-selection-key="item.key"
              :title="compactNavigation ? item.label : undefined"
              :aria-current="activeNavKey === item.key ? 'page' : undefined"
              @click="navigateMenu(item.key)"
            >
              <span class="nav-item-icon" aria-hidden="true">
                <component :is="item.icon" />
              </span>
              <span v-if="!compactNavigation" class="nav-item-label">{{ item.label }}</span>
            </button>
          </div>

          <div class="nav-spacer" />
          <div class="nav-divider" aria-hidden="true" />

          <div class="nav-group">
            <button
              v-for="item in bottomNavItems"
              :key="item.key"
              type="button"
              class="nav-item"
              :class="{ 'nav-item--active': activeNavKey === item.key }"
              :data-selection-key="item.key"
              :title="compactNavigation ? item.label : undefined"
              :aria-current="activeNavKey === item.key ? 'page' : undefined"
              @click="navigateMenu(item.key)"
            >
              <span class="nav-item-icon" aria-hidden="true">
                <component :is="item.icon" />
              </span>
              <span v-if="!compactNavigation" class="nav-item-label">{{ item.label }}</span>
            </button>
          </div>
        </nav>

        <SidebarStatusDock :compact="compactNavigation" @navigate="navigateMenu" />
      </div>
    </a-layout-sider>

    <a-layout
      class="app-body"
      :class="{
        'app-body--glow': isDark && !activeAppearance,
        'app-body--compact': compactNavigation,
      }"
    >
      <a-layout-content class="content-area" data-mas-popup-scope>
        <a-alert
          v-if="languageResources.error"
          type="warning"
          show-icon
          class="i18n-error-alert"
          :message="t('bootstrap.i18n.failed')"
          :description="languageResources.error"
        >
          <template #action>
            <a-button :loading="languageResources.loading" @click="languageResources.refresh()">
              {{ t('bootstrap.i18n.retry') }}
            </a-button>
          </template>
        </a-alert>

        <!-- 独立承载 RouterView 与 WAAPI 方向换页舞台，完整兼容多根 Fragment 与 keep-alive。 -->
        <div ref="routeStageRef" class="router-view-stage">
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
  BugOutlined,
  CalendarOutlined,
  ControlOutlined,
  DatabaseOutlined,
  FileTextOutlined,
  HistoryOutlined,
  HomeOutlined,
  SettingOutlined,
  SkinOutlined,
  ToolOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons-vue'
import { computed, nextTick, ref, watch } from 'vue'
import type { Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useTheme } from '@/core/appearance/useTheme'
import { usePerformanceStore } from '@/core/appearance/performance'
import { useRouteLock } from '@/core/navigation/useRouteLock'
import type { AppearanceMenuIconKey } from '@/core/appearance/appearance'
import { createAppearanceMenuIcon } from './appearanceMenuIcon'
import { useBackendI18nStore } from '@/core/i18n/backendI18n'
import { resetContentScroll } from '@/modules/scripts/scriptListScroll'
import { routeViewKey } from '@/core/navigation/editorNavigation'
import SelectionIndicator from '@/shared/ui/SelectionIndicator.vue'
import SidebarStatusDock from '@/app/layout/SidebarStatusDock.vue'
import {
  playPageTransition,
  type PageTransitionDirection,
} from '@/shared/utils/interfaceMotion'

interface NavItem {
  key: string
  label: string
  icon: () => ReturnType<typeof createAppearanceMenuIcon>
}

const emit = defineEmits<{ pageReady: [] }>()

const { t } = useI18n()
const languageResources = useBackendI18nStore()
const performanceStore = usePerformanceStore()

const SIDER_WIDTH = 172
const narrowViewport = useMediaQuery('(max-width: 720px)')
const compactNavigation = computed(() => isRemoteWeb && narrowViewport.value)

const router = useRouter()
const route = useRoute()
const { isDark, activeAppearance } = useTheme()
const { isRouteLocked, triggerBlockCallback } = useRouteLock()

const navScrollRef = ref<HTMLElement | null>(null)
const routeStageRef = ref<HTMLElement | null>(null)

function onPageMounted(): void {
  emit('pageReady')
}

const icon =
  (key: AppearanceMenuIconKey, Comp: Component, menuIcons = activeAppearance.value?.menuIconUrls) =>
  () =>
    createAppearanceMenuIcon(key, Comp, menuIcons)

const isDevelopment = import.meta.env.DEV && isDev

const mainNavItems = computed<NavItem[]>(() => [
  { key: '/home', label: t('core.comp.home'), icon: icon('home', HomeOutlined) },
  { key: '/scripts', label: t('core.comp.scripts'), icon: icon('scripts', FileTextOutlined) },
  { key: '/plans', label: t('core.comp.plans'), icon: icon('plans', CalendarOutlined) },
  { key: '/games', label: t('core.games.title'), icon: icon('emulators', DatabaseOutlined) },
  { key: '/queue', label: t('core.comp.queue'), icon: icon('queue', UnorderedListOutlined) },
  {
    key: '/scheduler',
    label: t('core.comp.scheduler'),
    icon: icon('scheduler', ControlOutlined),
  },
])

const devNavItems = computed<NavItem[]>(() => [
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
  {
    key: '/update-download-dev',
    label: t('core.comp.updateDownloadTest'),
    icon: icon('updateDownloadDev', BugOutlined),
  },
])

const bottomNavItems = computed<NavItem[]>(() => [
  { key: '/tools', label: t('core.tools.title'), icon: icon('tools', ToolOutlined) },
  { key: '/history', label: t('core.comp.history'), icon: icon('history', HistoryOutlined) },
  { key: '/theme-store', label: t('core.comp.themeStore'), icon: icon('themeStore', SkinOutlined) },
  { key: '/plugins', label: t('core.plugins.title'), icon: icon('plugins', ControlOutlined) },
  { key: '/settings', label: t('core.comp.settings'), icon: icon('settings', SettingOutlined) },
])

const allNavItems = computed<NavItem[]>(() => [
  ...mainNavItems.value,
  ...(isDevelopment ? devNavItems.value : []),
  ...bottomNavItems.value,
])

const resolveNavKey = (path: string): string => {
  const matched = allNavItems.value
    .filter(item => path === item.key || path.startsWith(`${item.key}/`))
    .sort((left, right) => right.key.length - left.key.length)[0]
  return matched?.key || '/home'
}

const activeNavKey = computed(() => resolveNavKey(route.path))

const pathDepth = (path: string) => path.split('/').filter(Boolean).length

watch(
  () => route.path,
  (nextPath, prevPath) => {
    resetContentScroll(nextPath, prevPath ?? '')
    if (!prevPath || nextPath === prevPath) return

    const nextKey = resolveNavKey(nextPath)
    const prevKey = resolveNavKey(prevPath)
    let direction: PageTransitionDirection = 'down'

    if (nextKey === prevKey) {
      direction = pathDepth(nextPath) >= pathDepth(prevPath) ? 'forward' : 'back'
    } else {
      const keys = allNavItems.value.map(item => item.key)
      const nextIndex = keys.indexOf(nextKey)
      const prevIndex = keys.indexOf(prevKey)
      if (nextIndex >= 0 && prevIndex >= 0) {
        direction = nextIndex >= prevIndex ? 'down' : 'up'
      }
    }

    void nextTick(() => {
      playPageTransition(
        routeStageRef.value,
        direction,
        performanceStore.effectiveInterfaceMotion
      )
    })
  }
)

const navigateMenu = (target: string) => {
  if (isRouteLocked.value) {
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

  if (route.path !== target) {
    void router.push(target)
  }
}
</script>

<style scoped>
.orbital-shell {
  position: relative;
  z-index: 1;
  flex: 1;
  min-height: 0;
  overflow: hidden;
  padding: var(--app-shell-pad);
  gap: var(--app-shell-gap);
  background: var(--app-surface-canvas);
}

html.appearance-background-custom .orbital-shell {
  background: transparent;
}

.app-sider {
  border-radius: var(--app-radius-shell);
  background: var(--app-appearance-elevated-surface-bg, var(--app-surface-chrome)) !important;
  border: 1px solid var(--app-page-surface-border-color, var(--app-border));
  box-shadow: var(--app-shadow-island);
  overflow: hidden;
}

.app-sider--appearance {
  border-color: var(--ant-color-border);
}

.sider-content {
  height: 100%;
  display: flex;
  flex-direction: column;
  padding: 8px;
  min-height: 0;
}

.sider-nav-scroll {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 2px;
}

.nav-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.nav-spacer {
  flex: 1;
  min-height: 8px;
}

.nav-divider {
  height: 1px;
  margin: 6px 8px;
  background: var(--app-page-divider-color, var(--app-border));
  flex-shrink: 0;
}

.nav-item {
  position: relative;
  z-index: 1;
  width: 100%;
  height: 36px;
  padding: 0 11px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ant-color-text-secondary);
  display: flex;
  align-items: center;
  gap: 9px;
  font-size: 13.5px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition:
    color var(--app-dur-fast) var(--app-ease),
    background-color var(--app-dur-fast) var(--app-ease);
}

.app-sider--compact .nav-item {
  padding: 0;
  justify-content: center;
}

.nav-item:hover:not(.nav-item--active) {
  background: var(--app-bg-hover);
  color: var(--ant-color-text);
}

.nav-item:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: -2px;
}

.nav-item--active {
  color: var(--app-primary-text);
  font-weight: 600;
}

.nav-item-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  font-size: 16px;
  flex-shrink: 0;
  color: inherit;
}

.nav-item-icon :deep(.appearance-menu-icon) {
  width: 20px;
  height: 20px;
  object-fit: contain;
}

.nav-item-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.app-body {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  isolation: isolate;
  border-radius: var(--app-radius-shell);
  background: transparent;
  overflow: hidden;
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
      ellipse 70% 55% at 8% 0%,
      color-mix(in srgb, var(--ant-color-primary) 13%, transparent),
      transparent 74%
    ),
    radial-gradient(
      ellipse 60% 65% at 96% 100%,
      color-mix(in srgb, var(--ant-color-primary) 7%, transparent),
      transparent 74%
    );
  transition: opacity var(--app-theme-transition-duration) ease;
}

.app-body--glow::before {
  opacity: 1;
}

html.appearance-background-custom .app-body::before {
  opacity: 0;
}

.content-area {
  position: relative;
  z-index: 1;
  min-height: 0;
  height: 100%;
  overflow: auto;
  padding: 2px 4px calc(12px + var(--app-tryon-dock-clearance, 0px));
}

.i18n-error-alert {
  margin-bottom: 12px;
}

.router-view-stage {
  width: 100%;
  height: auto;
  min-height: 100%;
}

.router-view-stage:has(
  > .app-page--fill,
  > .config-edit-shell,
  > .editor-with-header,
  > .settings-container
) {
  height: 100%;
}

.content-popup-host {
  display: contents;
}
</style>
