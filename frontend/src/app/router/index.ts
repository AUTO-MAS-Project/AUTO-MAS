import router from './instance'
import { managesBackendProcess } from '@/platform/runtime/environment'
import {
  hasBuiltinScriptEditor,
  resolveScriptPanelRoute,
} from '@/modules/scripts/scriptEditorRoutes'
import { useAppInitialization } from '@/platform/lifecycle/useAppInitialization'
import { getInitializationDecision } from '@/app/bootstrap/initializationDecision'
import { startSkippedInitializationStartup } from '@/app/bootstrap/skippedInitializationStartup'
import { registerRouterAnalytics } from './analytics'
import { registerEditorNavigation } from '../../platform/navigation/editorNavigation'
import { measureStartup } from '@/platform/telemetry/startupTiming'
import { fetchScriptCapabilities } from '@/platform/plugins/useScriptCapabilities'
const logger = window.electronAPI.getLogger('路由管理')

let needInitLanding = true

registerEditorNavigation(router)
router.beforeEach(async (to, from, next) => {
  logger.info(`路由守卫：${JSON.stringify({ to: to.path, from: from.path })}`)

  const { isInitialized, isBootstrapping } = useAppInitialization()

  // 声明跳过的路由：直接放行
  if (to.meta.skipGuard === true) {
    next()
    return
  }

  if (to.path === '/initialization') {
    if (!to.query.pluginBatchRepair && !isInitialized.value && !isBootstrapping.value) {
      const decision = await measureStartup('初始化决策', getInitializationDecision)
      if (decision.mode === 'skip-home') {
        needInitLanding = false
        logger.info(`命中跳过初始化条件，直接进入主页: ${JSON.stringify(decision)}`)
        void startSkippedInitializationStartup()
        next('/home')
        return
      }
    }

    sessionStorage.removeItem('disableInitializationSkip')
    needInitLanding = false
    next()
    return
  }

  if (!managesBackendProcess()) {
    // 只连接入口免安装门禁，但直达内页（如刷新后落在 /scripts）时仍需
    // 建立主 WebSocket 连接并标记初始化，否则 isAppReady 恒为 false 导致整窗空白。
    // 旧版由 useWebSocket 单体的全局自动连接掩盖了这一缺口。
    if (!isInitialized.value && !isBootstrapping.value) {
      const { beginBootstrap, finishBootstrap, markAsInitialized } = useAppInitialization()
      beginBootstrap()
      void (async () => {
        try {
          const { connectWithRetry } = await import('@/platform/lifecycle/useAppLifecycle')
          await measureStartup('主 WebSocket 连接', connectWithRetry)
        } catch (error) {
          const errorMsg = error instanceof Error ? error.message : String(error)
          logger.error(`开发模式直达内页启动失败: ${errorMsg}`)
        } finally {
          // 开发模式仍须准备界面词表；失败时由本地资源恢复界面承接。
          const { useBackendI18nStore } = await import('@/platform/i18n/backendI18n')
          if (await measureStartup('业务词表加载', () => useBackendI18nStore().ensure())) {
            markAsInitialized()
          }
          finishBootstrap()
        }
      })()
    }
    return next()
  }

  logger.info(
    `检查初始化状态：${JSON.stringify({ isInitialized: isInitialized.value, isBootstrapping: isBootstrapping.value })}`
  )
  if (isBootstrapping.value) {
    needInitLanding = false
    if (to.path !== '/home') {
      next('/home')
      return
    }
    next()
    return
  }

  if (!isInitialized.value) {
    needInitLanding = false
    next('/initialization')
    return
  }

  if (needInitLanding) {
    needInitLanding = false
    next({ path: '/initialization', query: { redirect: to.fullPath } })
    return
  }

  next()
})

// 编辑入口按页面绑定选择编辑器；插件直达地址也须检查当前能力。
router.beforeEach(async to => {
  const type = to.meta.scriptType ?? to.params.scriptType
  if (typeof type !== 'string') return
  try {
    const editor = await resolveScriptPanelRoute(to, router, type)
    if (editor) return editor
  } catch (error) {
    logger.warn(`读取 ${type} 插件面板失败: ${String(error)}`)
  }
  // 随宿主提供的编辑器可以直接打开；独立插件路由检查当前能力。
  if (hasBuiltinScriptEditor(type)) return
  try {
    const types = await fetchScriptCapabilities()
    if (types.includes(type)) return
  } catch (error) {
    logger.warn(`读取 ${type} 插件能力失败: ${String(error)}`)
  }
  return { path: '/plugins/market' }
})

registerRouterAnalytics(router)

export { navigateTo } from './instance'
export default router
