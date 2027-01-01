import { isDevelopmentEnvironment as isDev } from '@/core/runtime/environment'
import {
  createRouter,
  createWebHashHistory,
  type RouteRecordRaw,
  type RouteLocation,
} from 'vue-router'
import {
  buildScriptEditorRoutes,
  genericEditorRoutes,
  pluginEditorRedirects,
} from '@/modules/scripts/scriptEditorRoutes'
import { measureStartup } from '@/core/telemetry/startupTiming'
import { translate as t } from '@/core/i18n'
import { navigatorFor } from '@/core/navigation/navigateTo'

// 异步按需加载调度中心，避免弹窗窗口提前执行相关逻辑
const SchedulerView = () => import('../../modules/scheduler/index.vue')

// 调试页仅在开发环境注册。import.meta.env.DEV 是编译期常量，
// 生产构建时整个数组会被判定为死代码，这几个页面不会进入产物。
const devRoutes =
  import.meta.env.DEV && isDev
    ? [
        {
          path: '/TestRouter',
          name: 'TestRouter',
          component: () => import('../../modules/devtools/TestRouter.vue'),
          meta: { title: '测试路由' },
        },
        {
          path: '/OCRdev',
          name: 'OCRdev',
          component: () => import('../../modules/devtools/OCRdev.vue'),
          meta: { title: 'OCR测试' },
        },
        {
          path: '/OverlayMaskDev',
          name: 'OverlayMaskDev',
          component: () => import('../../modules/devtools/OverlayMaskDev.vue'),
          meta: { title: '遮罩彩蛋测试' },
        },
      ]
    : []

// 插件中心三个页签共用一个外壳；viewKey 相同，切换页签时外壳实例与进行中的安装不被重建。
const PluginCenterView = () => import('@/modules/plugin-center/PluginsView.vue')
const PLUGIN_CENTER_VIEW_KEY = 'plugin-center'

declare module 'vue-router' {
  interface RouteMeta {
    /** 内容区复用标识，配置编辑页还按配置区分，缺省按路径区分。 */
    viewKey?: string
  }
}

const routes: RouteRecordRaw[] = [
  {
    path: '/plugins',
    name: 'Plugins',
    component: PluginCenterView,
    meta: { title: '插件', viewKey: PLUGIN_CENTER_VIEW_KEY },
  },
  {
    path: '/plugins/market',
    name: 'PluginMarket',
    component: PluginCenterView,
    meta: { title: '插件市场', viewKey: PLUGIN_CENTER_VIEW_KEY },
  },
  {
    path: '/plugins/updates',
    name: 'PluginUpdates',
    component: PluginCenterView,
    meta: { title: '插件更新', viewKey: PLUGIN_CENTER_VIEW_KEY },
  },
  {
    path: '/plugins/:pluginId/settings',
    name: 'PluginSettings',
    component: () =>
      /* 进入插件配置路由时按需加载声明式设置页面。 */ import('@/modules/plugin-center/PluginSettingsPage.vue'),
    meta: { title: '插件设置' },
  },
  {
    path: '/tools',
    name: 'Tools',
    component: () => import('@/modules/tools/index.vue'),
    meta: { title: '工具' },
  },
  {
    path: '/',
    redirect: () => '/initialization',
  },
  {
    path: '/initialization',
    name: 'Initialization',
    component: () => import('../initialization/index.vue'),
    meta: { title: 'AUTO-MAS 初始化' },
  },
  {
    path: '/home',
    name: 'Home',
    component: () => measureStartup('首页模块加载', () => import('../../modules/home/Home.vue')),
    meta: { title: '主页' },
  },
  {
    path: '/scripts',
    name: 'Scripts',
    component: () => import('../../modules/scripts/Scripts.vue'),
    meta: { title: '脚本管理' },
  },
  ...buildScriptEditorRoutes(),
  ...genericEditorRoutes,
  ...pluginEditorRedirects,
  {
    path: '/plans/:planId/oknte/:day',
    redirect: to => ({
      name: 'Plans',
      params: {},
      query: { ...to.query, planId: to.params.planId, day: to.params.day },
    }),
  },
  {
    path: '/plans/:planId/okww/:day',
    name: 'OkwwPlanDetail',
    redirect: (to: RouteLocation) => ({
      name: 'Plans',
      params: {},
      query: { ...to.query, planId: to.params.planId, day: to.params.day },
    }),
    meta: { title: '计划管理' },
  },
  {
    path: '/plans',
    name: 'Plans',
    component: () => import('../../modules/plan/index.vue'),
    meta: { title: '计划管理' },
  },
  {
    path: '/games',
    name: 'Games',
    component: () => import('../../modules/games/index.vue'),
    meta: { title: '游戏管理' },
  },
  {
    path: '/queue',
    name: 'Queue',
    component: () => import('../../modules/queue/index.vue'),
    meta: { title: '调度队列' },
  },
  {
    path: '/scheduler',
    name: 'Scheduler',
    component: SchedulerView,
    meta: {
      title: '调度中心',
      keepAlive: true, // 启用 keep-alive，保持组件存活
    },
  },
  ...devRoutes,
  {
    path: '/history',
    name: 'History',
    component: () => import('../../modules/history/index.vue'),
    meta: { title: '历史记录' },
  },
  {
    path: '/taskboard',
    name: 'Taskboard',
    component: () => import('@/modules/taskboard/index.vue'),
    meta: { title: '任务台' },
  },
  {
    path: '/resources',
    redirect: '/plugins',
  },
  {
    path: '/downloads',
    name: 'Downloads',
    component: () => import('@/modules/downloads/DownloadsView.vue'),
    meta: { title: '下载管理' },
  },
  {
    path: '/theme-store',
    name: 'ThemeStore',
    component: () => import('../../modules/theme-store/index.vue'),
    meta: { title: '外观市场' },
  },
  {
    path: '/settings',
    name: 'Settings',
    component: () => import('../../modules/settings/index.vue'),
    meta: { title: '设置' },
  },
  {
    path: '/settings/mystery',
    name: 'Mystery',
    component: () => import('../../modules/mystery/index.vue'),
    meta: { title: '神秘入口' },
  },
  {
    path: '/logs',
    name: 'Logs',
    component: () => import('../../modules/logs/Logs.vue'),
    meta: { title: '日志查看', skipGuard: true },
  },
  {
    path: '/desktop-session',
    name: 'DesktopSession',
    component: () => import('../../modules/desktop-session/DesktopSessionWindow.vue'),
    meta: {
      get title() {
        return t('bootstrap.desktopSession.title')
      },
      skipGuard: true,
    },
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

export const navigateTo = navigatorFor(router)
export default router
