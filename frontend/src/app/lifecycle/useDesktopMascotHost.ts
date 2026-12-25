import { TaskMode } from '@/api'
import { computed, effectScope, getCurrentScope, onScopeDispose, type Ref } from 'vue'
import { message } from 'ant-design-vue'
import { t } from '@/platform/i18n'
import { useHomeGreetingStore } from '@/modules/home/homeGreetingStore'
import { usePerformanceStore } from '@/platform/appearance/performance'
import { connectionState } from '@/platform/websocket/connection'
import { useAppClosing } from '../../platform/lifecycle/useAppClosing'
import { useAppInitialization } from '../../platform/lifecycle/useAppInitialization'
import type { useAudioPlayer } from '../../platform/services/useAudioPlayer'
import { isBackendRuntimeUpdating } from '../../modules/update/useBackendRuntimeUpdate'
import { useDesktopMascot } from '../../modules/mascot/useDesktopMascot'
import { useDesktopMascotTaskActions } from '../../modules/mascot/useDesktopMascotTaskActions'
import { useDesktopMascotTaskAdapter } from '../../modules/mascot/useDesktopMascotTaskAdapter'
import { useLocale } from '../../platform/i18n/useLocale'
import { useTheme } from '../../platform/appearance/useTheme'
import type { useSchedulerStore } from '@/modules/scheduler/public/store'

interface DesktopMascotHostOptions {
  isStandalonePage: Readonly<Ref<boolean>>
  isInitializationPage: Readonly<Ref<boolean>>
  // 音频和调度台由应用持有，宿主只使用已有实例提供的能力。
  playSound: ReturnType<typeof useAudioPlayer>['playSound']
  trackStartedTask: ReturnType<typeof useSchedulerStore>['trackStartedTask']
}

/** 桌宠渲染端唯一装配入口，只释放自身作用域，不接管共享服务的生命周期。 */
export function useDesktopMascotHost(options: DesktopMascotHostOptions): () => void {
  const scope = effectScope(true)
  scope.run(() => {
    const logger = window.electronAPI.getLogger('桌宠宿主')
    const taskLogger = window.electronAPI.getLogger('桌宠任务')
    const { isAppReady } = useAppInitialization()
    const { isClosing } = useAppClosing()
    const { activeAppearance, antTokens } = useTheme()
    const { antdLocale } = useLocale()
    const performance = usePerformanceStore()
    const greeting = useHomeGreetingStore()
    const tasks = useDesktopMascotTaskAdapter()
    const ready = computed(
      () => isAppReady.value && performance.initialized && !options.isInitializationPage.value
    )

    useDesktopMascotTaskActions(
      {
        active: computed(() => !options.isStandalonePage.value && ready.value && !isClosing.value),
        canOperate: () => !isBackendRuntimeUpdating() && connectionState().value === 'open',
        api: window.electronAPI,
        onStarted: task => {
          options.trackStartedTask({
            ...task,
            selectedMode: TaskMode.AUTO_PROXY,
            modeLabel: t('core.scheduler.mode.autoProxy'),
          })
          void options
            .playSound('task_started')
            .catch(error => taskLogger.warn('播放任务启动音频失败:', error))
        },
      },
      {
        tasks: tasks.control,
        translate: t,
        reportWarning: (text, error) => taskLogger.warn(text, error),
        showError: text => {
          taskLogger.error('桌宠任务操作失败:', text)
          message.error(text)
        },
      }
    )

    useDesktopMascot(
      {
        isStandalonePage: options.isStandalonePage,
        isAppReady,
        ready,
        colors: computed(() => {
          // 同主题包切换一样触发同步，即使最终颜色相同也保留原有接线。
          void activeAppearance.value
          const tokens = antTokens.value
          return tokens
            ? {
                background: tokens.colorBgElevated,
                text: tokens.colorText,
                border: tokens.colorBorder,
                radius: tokens.borderRadius,
              }
            : undefined
        }),
        menuLabels: computed(() => {
          void antdLocale.value
          return {
            pauseAnimation: t('core.setting.basic.mascotPauseAnimation'),
            resumeAnimation: t('core.setting.basic.mascotResumeAnimation'),
            pauseIdleMessage: t('core.setting.basic.mascotPauseIdleMessage'),
            resumeIdleMessage: t('core.setting.basic.mascotResumeIdleMessage'),
            refreshIdleMessage: t('core.setting.basic.mascotRefreshIdleMessage'),
            refreshUnavailable: t('core.setting.basic.mascotRefreshUnavailable'),
            quickStart: t('core.setting.basic.mascotQuickStart'),
            stopTask: t('core.setting.basic.mascotStopTask'),
            noTasks: t('core.setting.basic.mascotNoTasks'),
            noRunningTasks: t('core.setting.basic.mascotNoRunningTasks'),
            tasksUnavailable: t('core.setting.basic.mascotTasksUnavailable'),
            loadingTasks: t('core.setting.basic.mascotLoadingTasks'),
            capabilityUnavailable: t('core.setting.basic.mascotCapabilityUnavailable'),
          }
        }),
        greeting: computed(() => greeting.greeting),
        working: computed(() => performance.anyScriptRunning),
        animate: computed(() => !performance.lowPerformanceMode),
      },
      {
        api: {
          setDesktopMascotReady: window.electronAPI.setDesktopMascotReady,
          setDesktopMascotActivity: window.electronAPI.setDesktopMascotActivity,
          setDesktopMascotIdleMessage: window.electronAPI.setDesktopMascotIdleMessage,
          showDesktopMascotNotice: window.electronAPI.showDesktopMascotNotice,
          onDesktopMascotError: window.electronAPI.onDesktopMascotError,
          onDesktopMascotRefreshIdleMessage: window.electronAPI.onDesktopMascotRefreshIdleMessage,
        },
        tasks: tasks.events,
        refreshIdleMessage: greeting.refreshGreeting,
        translate: t,
        reportError: (text, error) => logger.error(text, error),
        showError: () => message.error(t('core.setting.basic.desktopMascotFailed')),
      }
    )
  })

  const dispose = () => scope.stop()
  if (getCurrentScope()) onScopeDispose(dispose)
  return dispose
}
