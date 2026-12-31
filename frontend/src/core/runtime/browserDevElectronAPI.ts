import { isDevelopmentEnvironment as isDev, isRemoteWeb } from '@/core/runtime/environment'
import type { DesktopMascotTaskHostAPI } from '@/core/types/desktopMascot'
import type { ElectronAPI } from '@/core/types/electron'
import { getDefaultHttpEndpoint, getDefaultWebSocketEndpoint } from '@/core/runtime/backendEndpoint'
import {
  createDemoElectronAPIOverrides,
  installBrowserDemoMock,
  isBrowserDemoMode,
} from '@/core/runtime/browserDemoMock'

type BrowserDevWindow = Window & { __AUTO_MAS_BROWSER_DEV_MODE__?: boolean }
type Logger = ReturnType<ElectronAPI['getLogger']>

const BACKEND_HTTP_ENDPOINT = getDefaultHttpEndpoint()
const BACKEND_WS_ENDPOINT = getDefaultWebSocketEndpoint()
// 不能叫 app-config：utils/config.ts 把它当旧版 localStorage 配置，读一次就迁移并删除
const CONFIG_KEY = isRemoteWeb ? 'auto-mas.remote-web.config' : 'auto-mas.browser-dev.config'
const INITIALIZED_VERSION_KEY = 'app-initialized-version'
const ONLINE_APPEARANCE_UNSUPPORTED = {
  success: false,
  code: 'UNSUPPORTED' as const,
  error: '浏览器预览不支持在线外观',
}

const readJsonStorage = <T>(key: string, strict = false): T | null => {
  const raw = localStorage.getItem(key)
  if (raw === null) return null

  try {
    return JSON.parse(raw) as T
  } catch (error) {
    if (strict) throw error
    return null
  }
}

const getLogger = (moduleName: string): Logger => {
  const write =
    (level: 'debug' | 'info' | 'warn' | 'error') =>
    async (...args: unknown[]) => {
      console[level](`[${moduleName}]`, ...args)
    }

  return {
    debug: write('debug'),
    info: write('info'),
    warn: write('warn'),
    error: write('error'),
  }
}

// 浏览器预览没有原生桌宠：菜单桥接整体空实现。useDesktopMascotTaskActions 在 setup 阶段无条件调用这三个
// 监听器（:141-151），缺成员会抛 TypeError 使整页白屏；satisfies 保证接口新增成员而这里没补时 typecheck 失败。
const desktopMascotTaskBridge = {
  onDesktopMascotTaskMenuRequest: () => () => undefined,
  onDesktopMascotTaskAction: () => () => undefined,
  onDesktopMascotTaskMenuClosed: () => () => undefined,
  setDesktopMascotTaskMenu: async () => undefined,
  setDesktopMascotTaskActionResult: async () => undefined,
} satisfies DesktopMascotTaskHostAPI

const windowStateBridge = {
  windowIsMaximized: async () => false,
  onWindowMaximizedChange: () => () => undefined,
} satisfies Pick<ElectronAPI, 'windowIsMaximized' | 'onWindowMaximizedChange'>

const desktopUpdateUnsupported = async (): Promise<never> => {
  // 浏览器调试环境缺少桌面安装能力时，明确拒绝应用更新操作并给出原因。
  throw new Error('应用更新需要桌面应用，请在 Electron 中操作')
}
const appUpdateBridge = {
  appUpdateCheck: desktopUpdateUnsupported,
  appUpdateConfirm: desktopUpdateUnsupported,
  appUpdateStart: desktopUpdateUnsupported,
  appUpdateInstall: desktopUpdateUnsupported,
  appUpdateCancel: desktopUpdateUnsupported,
  appUpdateSwitch: desktopUpdateUnsupported,
  appUpdateStatus:
    async () => /* 为浏览器调试提供空闲更新快照，让界面可读取状态而不执行桌面业务。 */ ({
      status: 'idle' as const,
      version: null,
      source: null,
      downloaded_size: 0,
      file_size: 0,
      speed: 0,
      file: null,
      message: null,
    }),
  onAppUpdate: () => () => undefined,
} satisfies Pick<
  ElectronAPI,
  | 'appUpdateCheck'
  | 'appUpdateStart'
  | 'appUpdateConfirm'
  | 'appUpdateInstall'
  | 'appUpdateCancel'
  | 'appUpdateSwitch'
  | 'appUpdateStatus'
  | 'onAppUpdate'
>

const browserDevElectronAPI = {
  ...desktopMascotTaskBridge,
  ...windowStateBridge,
  ...appUpdateBridge,
  getLogger,
  getApiEndpoint: async (key: string) =>
    key === 'websocket' ? BACKEND_WS_ENDPOINT : BACKEND_HTTP_ENDPOINT,
  openUrl: async (url: string) => {
    window.open(url, '_blank', 'noopener,noreferrer')
    return { success: true }
  },
  windowFocus: async () => window.focus(),
  windowMinimize: async () => true,
  windowMaximize: async () => undefined,
  windowIsMaximized: async () => false,
  onWindowMaximizedChange: () => () => undefined,
  windowHideToTray: async () => false,
  notifyNativeCloseHandlerReady: () => undefined,
  onNativeWindowCloseRequested: () => () => undefined,
  selectFolder: async () => null,
  selectFile: async () => [],
  getUpgradeBackupDirectory: async () => null,
  saveConfig: async (config: Record<string, unknown>, defaults?: Record<string, unknown>) => {
    const current = readJsonStorage<Record<string, unknown>>(CONFIG_KEY, true)
    localStorage.setItem(CONFIG_KEY, JSON.stringify({ ...defaults, ...current, ...config }))
  },
  loadConfig: async (strict = false) => readJsonStorage(CONFIG_KEY, strict),
  resetConfig: async () => {
    localStorage.removeItem(CONFIG_KEY)
  },
  getInitializedVersion: async () => localStorage.getItem(INITIALIZED_VERSION_KEY),
  setInitializedVersion: async (version: string) => {
    localStorage.setItem(INITIALIZED_VERSION_KEY, version)
    return true
  },
  fileExists: async () => false,
  checkGeneralLocalLogFile: async () => null,
  getAppPath: async () => '',
  listAppearances: async () => [],
  getAppearance: async () => null,
  importAppearance: async () => ({
    success: false,
    code: 'UNSUPPORTED' as const,
    error: '浏览器预览不支持导入外观包，请在桌面应用中操作',
  }),
  removeAppearance: async () => ({ success: false, error: '浏览器预览不支持移除外观包' }),
  clearInvalidAppearance: async () => ({ success: false, error: '浏览器预览不支持清理外观包' }),
  listOnlineAppearances: async () => ONLINE_APPEARANCE_UNSUPPORTED,
  getOnlineAppearance: async () => ONLINE_APPEARANCE_UNSUPPORTED,
  prepareOnlineAppearance: async () => ONLINE_APPEARANCE_UNSUPPORTED,
  installOnlineAppearance: async () => ONLINE_APPEARANCE_UNSUPPORTED,
  discardOnlineAppearance: async () => ({ success: true }),
  getOnlineAppearanceCover: async () => ONLINE_APPEARANCE_UNSUPPORTED,
  inspectLocalAppearance: async () => ({
    success: false,
    code: 'UNSUPPORTED' as const,
    error: '浏览器预览不支持读取外观包',
  }),
  inspectAppearanceCover: async () => ({
    success: false,
    error: '浏览器预览不支持读取封面图片',
  }),
  onOnlineAppearancePrepareProgress: () => () => undefined,
  onAppearanceChanged: () => () => undefined,
  onThemeConfigChanged: () => () => undefined,
  backendStatus: async () => ({ isRunning: true, runtimeSupervised: false }),
} as unknown as ElectronAPI

if (isRemoteWeb && !window.electronAPI) {
  const selectHostPath = async (options?: { defaultPath?: string }) => {
    const { translate } = await import('@/core/i18n')
    return (
      window.prompt(translate('bootstrap.comp.remoteHostPath'), options?.defaultPath)?.trim() ||
      null
    )
  }
  window.electronAPI = {
    ...browserDevElectronAPI,
    selectFolder: selectHostPath,
    selectFile: async (_filters, options) => {
      const path = await selectHostPath(options)
      return path ? [path] : []
    },
    saveTextFile: async (name, content) => {
      const url = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }))
      const link = document.createElement('a')
      link.href = url
      link.download = name
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      return { success: true, filePath: name }
    },
  }
} else if (import.meta.env.DEV && isDev && !window.electronAPI) {
  ;(window as BrowserDevWindow).__AUTO_MAS_BROWSER_DEV_MODE__ = true
  const demoMode = isBrowserDemoMode()
  window.electronAPI = {
    ...browserDevElectronAPI,
    ...(demoMode ? createDemoElectronAPIOverrides() : {}),
    async verifyMysteryAccessCode(accessCode, context) {
      const { verifyMysteryAccessCode } =
        await import('../../../electron/services/mysteryAccessCode')
      return verifyMysteryAccessCode(accessCode, context)
    },
  }
  if (demoMode) {
    installBrowserDemoMock()
  }
}
