<script setup lang="ts">
import { TaskMode } from '@/api'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ConfigProvider } from 'ant-design-vue'
import { renderEmpty } from '@/app/layout/renderEmpty'
import { t } from '../core/i18n'
import { useTheme } from '../core/appearance/useTheme.ts'
import { useUpdateModal } from '../core/update/useUpdateChecker.ts'
import { useAppClosing } from '../core/lifecycle/useAppClosing.ts'
import { useAudioPlayer } from '../core/services/useAudioPlayer.ts'
import { useAppInitialization } from '../core/lifecycle/useAppInitialization.ts'
import { offerInitializationRetry } from '../core/lifecycle/useAppLifecycle'
import AppLayout from './layout/AppLayout.vue'
import TitleBar from './layout/TitleBar.vue'
import UpdateModal from './layout/UpdateModal.vue'
import AutoStartCountdown from './layout/AutoStartCountdown.vue'
import GlobalPowerCountdown from './layout/GlobalPowerCountdown.vue'
import AppClosingOverlay from './layout/AppClosingOverlay.vue'
import BackendStartupOverlay from './layout/BackendStartupOverlay.vue'
import CursorEffectLayer from './layout/CursorEffectLayer.vue'
import AppearanceDecoration from './layout/AppearanceDecoration.vue'
import AppearanceTryOnDock from './layout/AppearanceTryOnDock.vue'
import DownloadCenterDock from './layout/DownloadCenterDock.vue'
import NewYearCelebration from './layout/NewYearCelebration.vue'
import ThemeTokenBridge from './layout/ThemeTokenBridge'
import SessionConnectionPrompt from './layout/SessionConnectionPrompt.vue'
import DesktopSessionPromptDialog from './layout/DesktopSessionPromptDialog.vue'
import { useCursorEffectStore } from '../core/appearance/cursorEffectStore'
import { usePerformanceStore } from '../core/appearance/performance'
import { useLocale } from '../core/i18n/useLocale.ts'
import { useDesktopMascotHost } from './lifecycle/useDesktopMascotHost'
import { useTrayTaskActions } from './lifecycle/useTrayTaskActions'
import { isBackendRuntimeUpdating } from '../modules/update/useBackendRuntimeUpdate'
import { useSchedulerStore } from '@/modules/scheduler/public/store'
import { type TaskCreateIn } from '../api'
import { isDevelopmentEnvironment as isDev } from '@/core/runtime/environment'
import { useBackendI18nStore } from '@/core/i18n/backendI18n'
import I18nResourceGate from '@/app/layout/I18nResourceGate.vue'
import { navigateTo } from '@/app/router'
import { cancelAppEntry, resumePendingEntry, retryAppEntry } from '@/app/bootstrap/appEntry'

const logger = window.electronAPI.getLogger('App组件')

// 开发工作台及其依赖只进开发构建，生产包不包含存储编辑与调试工具。
const DebugPanel =
  import.meta.env.DEV &&
  isDev &&
  (window as Window & { __AUTO_MAS_E2E__?: boolean }).__AUTO_MAS_E2E__ !== true
    ? defineAsyncComponent(() => import('../modules/devtools/components/index.vue'))
    : null

const route = useRoute()
const { antdTheme } = useTheme()
const { antdLocale } = useLocale()
const { updateVisible, updateData, latestVersion, onUpdateConfirmed } = useUpdateModal()
const { isClosing } = useAppClosing()
const { playSound } = useAudioPlayer()
const { isInitialized, isBootstrapping, isAppReady, resetInitializationStatus } =
  useAppInitialization()
const cursorEffectStore = useCursorEffectStore()
const performanceStore = usePerformanceStore()
const languageResources = useBackendI18nStore()
const pageReady = ref(false)

// 判断是否为初始化页面
const isInitializationPage = computed(() => route.name === 'Initialization')

// 判断是否为独立页面（不需要 AppLayout 的页面：日志窗口、桌面分身）
const isStandalonePage = computed(() => route.name === 'Logs' || route.name === 'DesktopSession')

const { trackStartedTask } = useSchedulerStore()
const desktopSessionTasks = window.electronAPI?.onDesktopSessionTasksStarted?.(tasks => {
  if (isStandalonePage.value) return
  for (const task of tasks) {
    trackStartedTask({
      taskId: task.taskId,
      selectedTaskId: task.queueId,
      taskLabel: task.label,
      selectedMode: TaskMode.AUTO_PROXY,
      modeLabel: t('core.scheduler.mode.autoProxy'),
    })
  }
  void navigateTo('/scheduler')
})
onBeforeUnmount(() => desktopSessionTasks?.())
useDesktopMascotHost({
  isStandalonePage,
  isInitializationPage: computed(() => isInitializationPage.value || !languageResources.ready),
  playSound,
  trackStartedTask,
})
useTrayTaskActions({
  active: computed(
    () =>
      !isStandalonePage.value &&
      (isInitializationPage.value || (isAppReady.value && performanceStore.initialized))
  ),
  canStart: () => languageResources.ready && !isBackendRuntimeUpdating(),
  onStarted: task =>
    trackStartedTask({
      ...task,
      selectedMode: TaskMode.AUTO_PROXY,
      modeLabel: t('core.scheduler.mode.autoProxy'),
    }),
})

// 日志窗口属于初始化恢复；其他独立页面自行获取资源，不依赖主窗口的内存。
watch(
  () => languageResources.ready,
  ready => {
    if (!ready || isStandalonePage.value) return
    resumePendingEntry()
    if (isDev && !isInitializationPage.value && !isInitialized.value) {
      useAppInitialization().markAsInitialized()
    }
  }
)
async function recoverInitialization(): Promise<boolean> {
  // 离开守卫可能要等用户处理草稿。提前重置会把页面和它的确认框一起卸载。
  sessionStorage.setItem('disableInitializationSkip', 'true')
  try {
    await navigateTo('/initialization', { replace: true })
  } catch (error) {
    logger.error(`返回初始化页失败: ${String(error)}`)
  } finally {
    sessionStorage.removeItem('disableInitializationSkip')
  }
  if (!isInitializationPage.value) return false
  cancelAppEntry()
  languageResources.cancelEntry()
  resetInitializationStatus()
  return true
}

// 成功进入初始化页时由页面接回方案。留在编辑器时只拒绝本轮方案，释放交接锁。
const disposeRestartPlan = window.electronAPI?.onDesktopStartupPlanRequired?.(async operationId => {
  if (isStandalonePage.value || isInitializationPage.value || (await recoverInitialization()))
    return
  try {
    await window.electronAPI.respondStartupPlan(operationId, false)
  } catch (error) {
    logger.warn(`拒绝启动方案失败: ${String(error)}`)
  }
  if (!isInitializationPage.value) offerInitializationRetry(recoverInitialization)
})
onBeforeUnmount(() => disposeRestartPlan?.())

onMounted(async () => {
  logger.info('App组件已挂载')
  logger.info('主题初始化完成')
  await performanceStore.initialize()
  logger.info(`性能模式初始化完成: ${performanceStore.lowPerformanceMode ? '低性能' : '标准'}`)
  await cursorEffectStore.load()
  logger.info(`光标效果初始化完成: ${cursorEffectStore.effect}`)
  logger.info(`初始化状态:
    isInitializationPage: ${isInitializationPage.value},
    isInitialized: ${isInitialized.value}
  `)

  // 注意：版本检查服务已在 appEntry.ts 中统一启动，此处不再重复启动

  // 播放欢迎音频（非初始化页面且已初始化时）
  if (!isInitializationPage.value && isInitialized.value) {
    logger.info('准备播放欢迎音频')
    await playSound('welcome_back')
  } else {
    logger.info(
      `跳过欢迎音频播放, 原因: ${isInitializationPage.value ? '当前是初始化页面' : '应用未初始化'}`
    )
  }
})
</script>

<template>
  <ConfigProvider :theme="antdTheme" :locale="antdLocale" :render-empty="renderEmpty">
    <ThemeTokenBridge />
    <DesktopSessionPromptDialog />
    <SessionConnectionPrompt />
    <AppearanceDecoration />
    <!-- 初始化页面使用带标题栏的全屏布局 -->
    <div v-if="isInitializationPage" class="initialization-container">
      <TitleBar />
      <div class="initialization-content">
        <router-view />
      </div>
    </div>
    <!-- 独立页面（如日志窗口）使用全屏布局，不包含 AppLayout -->
    <div v-else-if="isStandalonePage" class="standalone-container">
      <!-- 桌面分身使用启动词表，交接期间也能运行。 -->
      <router-view />
    </div>
    <!-- 其他页面使用带标题栏的应用布局 - 仅在初始化完成后挂载 -->
    <div v-else-if="isAppReady || languageResources.requested" class="app-container">
      <TitleBar />
      <AppLayout
        v-if="languageResources.ready && performanceStore.initialized"
        @page-ready="pageReady = true"
      />
      <I18nResourceGate v-else @retry="retryAppEntry" @recover="recoverInitialization" />
      <AppearanceTryOnDock v-if="languageResources.ready && performanceStore.initialized" />
      <DownloadCenterDock v-if="languageResources.ready && performanceStore.initialized" />
    </div>

    <!-- 开发构建才带调试面板；独立小窗口（日志、桌面分身）里它会盖住内容，不挂 -->
    <DebugPanel v-if="DebugPanel && !isStandalonePage && languageResources.ready" />

    <!-- 以下组件仅在初始化完成后挂载 -->
    <template v-if="isInitialized && languageResources.ready">
      <!-- 全局更新模态框 -->
      <UpdateModal
        v-model:visible="updateVisible"
        :update-data="updateData"
        :latest-version="latestVersion"
        @confirmed="onUpdateConfirmed"
      />

      <!-- 独立日志和分身窗口不重复弹出队列提醒。 -->
      <AutoStartCountdown v-if="!isStandalonePage" />
      <GlobalPowerCountdown />
    </template>

    <!-- 应用关闭遮罩 - 始终可用 -->
    <AppClosingOverlay :visible="isClosing" />
    <BackendStartupOverlay :visible="isBootstrapping && !languageResources.requested" />
    <CursorEffectLayer v-if="isAppReady && performanceStore.initialized" />
    <NewYearCelebration
      v-if="
        isInitialized &&
        pageReady &&
        languageResources.ready &&
        performanceStore.initialized &&
        !isInitializationPage &&
        !isStandalonePage &&
        !isClosing
      "
    />
  </ConfigProvider>
</template>

<style>
* {
  box-sizing: border-box;
}

#app {
  background: transparent;
}

.app-container {
  position: relative;
  height: 100vh;
  display: flex;
  flex-direction: column;
}

.initialization-container {
  position: relative;
  height: 100vh;
  display: flex;
  flex-direction: column;
}

.initialization-content {
  position: relative;
  z-index: 1;
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  width: 100%;
  /* 隐藏滚动条但保留滚动功能 */
  scrollbar-width: none;
  /* Firefox */
  -ms-overflow-style: none;
  /* IE/Edge */
}

.standalone-container {
  position: relative;
  z-index: 1;
  height: 100vh;
  width: 100vw;
  overflow: hidden;
}

/* 隐藏 Webkit 浏览器的滚动条 */
.initialization-content::-webkit-scrollbar {
  display: none;
}
</style>
