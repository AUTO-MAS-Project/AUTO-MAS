import { finishAssetPackageJobs } from './services/assetPackageProcess'
import { detachPromptVirtualDisplay } from './services/virtualDisplayPromptActions'
import {
  diagnosticScriptType,
  observeDiagnosticExport,
  observeDataBackup,
} from './services/diagnosticAnalytics'
import { beginMainFeature } from './services/featureAnalytics'
import { analyticsDuration } from './services/analyticsPolicy'
import {
  isScheduledWakeupLaunch,
  keepAwakeForScheduledWakeup,
  observeScheduledWakeupQuit,
  cancelScheduledWakeupQuit,
  finishScheduledWakeupQuit,
  prepareSystemResumeRecovery,
} from './services/scheduledWakeup'
import { readBackendDocument } from './services/backendConfig'
import {
  app,
  BrowserWindow,
  dialog,
  globalShortcut,
  ipcMain,
  Menu,
  type MenuItemConstructorOptions,
  nativeImage,
  nativeTheme,
  Notification,
  powerMonitor,
  screen,
  shell,
  Tray,
  type Display,
  type Rectangle,
} from 'electron'
import * as fs from 'fs'
import * as path from 'path'
import { getAppRoot } from './services/environmentService'
import {
  registerInitializationHandlers,
  getBackendService,
  localWindowExitProof,
  reserveLocalWindowExit,
  startDesktopStartup,
  stopDesktopStartup,
  checkCriticalFilesViaRuntime,
  getLocalApiEndpoint,
  resolveRuntimeInitContext,
} from './ipc/initializationHandlers'
import { registerFileHandlers } from './ipc/fileHandlers'
import {
  canReserveLocalWindowExit,
  registerAppUpdateHandlers,
  reserveLocalWindowUpdateAdmission,
  stopAppUpdateForShutdown,
} from './ipc/appUpdateHandlers'
import { registerUpgradeBackupHandlers } from './ipc/upgradeBackupHandlers'
import { recoverUpdateMaterials } from './services/updateStaging'
import { registerFluxdownInstallHandlers } from './ipc/fluxdownInstallHandlers'
import {
  isAnalyticsSender,
  isApplicationWindowSender,
  registerAnalyticsHandlers,
} from './ipc/analyticsHandlers'
import {
  analyticsService,
  disposeAnalytics,
  refreshAnalyticsPreference,
  syncAnalyticsPreference,
} from './services/analyticsService'
import { registerAppearanceHandlers } from './ipc/appearanceHandlers'
import { registerMascotHandlers } from './ipc/mascotHandlers'
import {
  createDesktopMascotHost,
  type DesktopMascotHostPreferences,
} from './services/desktopMascotHost'
import { DesktopMascotService } from './services/desktopMascotService'
import { DesktopMascotMenuService } from './services/desktopMascotMenuService'
import { createMasDesktopMascotCapabilities } from './services/masDesktopMascotCapabilities'
import { DEFAULT_MASCOT_MENU } from './services/mascotMenuDefinition'
import { getAppearance } from './services/appearanceService'
import { getMascot } from './services/mascotPackageService'
import { registerMysteryHandlers } from './ipc/mysteryHandlers'
import { registerDesktopSession } from './ipc/desktopSessionHandlers'
import {
  canElectronExitImmediately,
  canRequestApplicationRestart,
  canRequestRendererClose,
  markForceQuitFailed,
} from './quitCoordinationState'
import { attachRendererRecovery } from './services/rendererRecoveryService'
import { promptLowPageZoom } from './services/pageZoomPrompt'
import { patchConfigFile } from './utils/configFile'

import { getLogger, initializeLogger } from './services/logger'
import { readLogContent, readLogIncrement } from './services/logFileReader'
import {
  CollectorState,
  addDirectory,
  findCurrentIssueReportScript,
  resolveIssueReportScriptType,
} from './services/issueReportCore'
import { createInstallationIssueReport } from './services/installationIssueReportService'
import { openSegmentedIssueReport } from './services/maaEndIssueReportService'
import { resolveFrameworkIssueReport } from './services/maafwIssueReportService'
import { fetchInstalledIssueReportRules } from './services/specialtyIssueReportRules'
import {
  configureMainSentry,
  recordMainCount,
  recordMainStartup,
  setMainTelemetryEnabled,
} from './services/sentry'
import {
  applyInstanceIdentity,
  resolveStopAllTasksShortcut,
  isDevelopmentEnvironment,
  getDevelopmentServerUrl,
  getRendererEnvironmentArguments,
  getBackendOwnership,
  isPackagedApplication,
  resolveDesktopUpdateTarget,
} from './services/instanceConfig'
import { resolveRuntimeLaunchModeDetail } from './services/runtime'
import { resolveUpgradeBackupVersion } from './services/backendService'
import type { OwnedAutomaticApplicationExit } from './services/applicationExit'
import { setupStartupHardware, localStartupAttempt } from './services/startupHardware/monitor'
import { startupProbeConfig, flushStartupHardwareLog } from './services/startupHardware/config'
import AdmZip = require('adm-zip')
import { migrateUserData, selectUserDataLock } from './services/userDataMigration'
import { recordDesktopStartup } from './services/startupTiming'

// 开发版目录必须在 app ready 之前确定。
const hasExplicitDeveloperHome = applyInstanceIdentity()

// 初始化日志系统（必须在创建 logger 之前）
initializeLogger()
recordDesktopStartup('主进程模块加载')
const logger = getLogger('主进程')

const targetUserDataPath = app.getPath('userData')
// 工作树显式隔离的 profile 不获取公共旧锁，也不导入旧数据。
const legacyUserDataPath = hasExplicitDeveloperHome
  ? undefined
  : path.join(app.getPath('appData'), isDevelopmentEnvironment() ? 'frontend-dev' : 'frontend')
let lockPath: string
try {
  lockPath = selectUserDataLock(legacyUserDataPath, targetUserDataPath)
} catch (error) {
  // 标记不可读时无法确定另一实例持有哪把锁，停止启动以免并发写入。
  logger.error('读取用户数据迁移标记失败', error)
  app.quit()
  process.exit(1)
}
if (lockPath !== targetUserDataPath) app.setPath('userData', lockPath)
const gotTheLock = app.requestSingleInstanceLock()
if (!gotTheLock) {
  app.quit()
  process.exit(0)
}

const userDataMigration = migrateUserData(legacyUserDataPath, targetUserDataPath, lockPath)
if (userDataMigration.path !== app.getPath('userData')) {
  app.setPath('userData', userDataMigration.path)
}
app.setPath('sessionData', userDataMigration.path)

if (userDataMigration.error) {
  logger.warn(`用户数据迁移失败: ${userDataMigration.error}`)
  if (lockPath === targetUserDataPath) {
    app.quit()
    process.exit(1)
  }
}
const STOP_ALL_TASKS_SHORTCUT = resolveStopAllTasksShortcut()
let isStoppingAllTasks = false

interface ApiResult {
  code?: number
  message?: string
}

// 托盘菜单项类型
const TRAY_ACTIONS = ['show', 'hide', 'startTask', 'stopAll', 'quit'] as const
type TrayAction = (typeof TRAY_ACTIONS)[number]

interface TrayItem {
  id: string
  label: string
  action: TrayAction
  // 仅 action === 'startTask' 时有效：要启动的队列/脚本 ID
  taskId?: string
}

// 默认托盘菜单项（与旧版硬编码菜单保持一致）
const DEFAULT_TRAY_ITEMS: TrayItem[] = [
  { id: 'show', label: '显示窗口', action: 'show' },
  { id: 'hide', label: '隐藏窗口', action: 'hide' },
  { id: 'quit', label: '退出', action: 'quit' },
]

// 旧配置中已移除的动作不再显示；全部失效时恢复默认菜单。
function normalizeTrayItems(items: TrayItem[]): TrayItem[] {
  const supportedItems = items.filter(item => TRAY_ACTIONS.includes(item.action))
  return supportedItems.length ? supportedItems : DEFAULT_TRAY_ITEMS
}

function showShortcutNotification(title: string, body: string): void {
  if (Notification.isSupported()) {
    new Notification({ title, body }).show()
  }
}

async function stopAllTasksByShortcut(source: 'shortcut' | 'tray' = 'shortcut'): Promise<void> {
  if (isStoppingAllTasks) {
    logger.info('全部任务正在停止中，忽略重复快捷键')
    return
  }

  const telemetry = beginMainFeature('stop_all_requested')
  isStoppingAllTasks = true
  logger.info(`触发全局快捷键 ${STOP_ALL_TASKS_SHORTCUT}，开始停止所有任务`)

  try {
    const endpoint = getLocalApiEndpoint()
    const response = await fetch(`${endpoint}/api/dispatch/stop`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ taskId: 'ALL' }),
    })

    if (!response.ok) {
      telemetry.finish({ source, outcome: 'rejected' })
      throw new Error(`停止请求返回错误: ${response.status}`)
    }

    const result = (await response.json()) as ApiResult
    if (result.code !== undefined && result.code !== 200) {
      telemetry.finish({ source, outcome: 'rejected' })
      throw new Error(result.message || `停止请求失败: ${result.code}`)
    }

    telemetry.finish({ source, outcome: 'accepted' })
    logger.info('所有任务已停止')
    showShortcutNotification('AUTO-MAS', '所有任务已停止')
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`全局快捷键停止所有任务失败: ${errorMsg}`)
    telemetry.finish({ source, outcome: 'unknown' })
    showShortcutNotification('AUTO-MAS', `停止所有任务失败: ${errorMsg}`)
  } finally {
    isStoppingAllTasks = false
  }
}

function registerStopAllTasksShortcut(): void {
  const registered = globalShortcut.register(STOP_ALL_TASKS_SHORTCUT, () => {
    void stopAllTasksByShortcut()
  })

  if (registered) {
    logger.info(`全局停止任务快捷键已注册: ${STOP_ALL_TASKS_SHORTCUT}`)
  } else {
    logger.error(`全局停止任务快捷键注册失败: ${STOP_ALL_TASKS_SHORTCUT}`)
  }
}

let forceKillPromise: Promise<void> | null = null

// 强制清理也通过唯一 BackendService 队列执行，避免与 start/stop/restart 并发。
// 仅限定范围强杀本应用相关进程，绝不使用 taskkill /im python.exe 全量误杀。
async function forceKillRelatedProcesses(): Promise<void> {
  if (forceKillPromise) return forceKillPromise
  forceKillPromise = (async () => {
    await stopDesktopStartup(true)
    logger.info('本次桌面启动的后端资源已释放')
  })().finally(() => {
    forceKillPromise = null
  })
  return forceKillPromise
}

// 检查是否以管理员权限运行
function isRunningAsAdmin(): boolean {
  try {
    // 在Windows上，尝试写入系统目录来检查管理员权限
    if (process.platform === 'win32') {
      const testPath = path.join(process.env.WINDIR || 'C:\\Windows', 'temp', 'admin-test.tmp')
      try {
        fs.writeFileSync(testPath, 'test')
        fs.unlinkSync(testPath)
        return true
      } catch {
        return false
      }
    }
    return true // 非Windows系统暂时返回true
  } catch {
    return false
  }
}

let tray: Tray | null = null
let forceTrayVisibleUntilWindowShown = false
let nativeCloseHandlerReady = false
let coordinatedQuit = false
let forceQuitInProgress = false
let closeTelemetry: ReturnType<typeof beginMainFeature<'app_close_finished'>> | null = null
let closeTelemetryKind: 'user' | 'backend' = 'user'
let quitRequestInFlight = false
let quitConfirmationPending = false
let quitPreviewConsent = false
let quitBackendFlight: Promise<void> | null = null
let quitBackendStopped = false
let relaunchAfterQuit = false
let quitFallbackTimer: NodeJS.Timeout | null = null
let localWindowExitConfirmation: Promise<void> | null = null
let localWindowExitAccepted = false
let quitPreparationSequence = 0
let activeQuitPreparation: number | null = null
let quitPreparationExpired = false
const RENDERER_QUIT_FALLBACK_MS = 25000
let saveWindowStateTimeout: NodeJS.Timeout | null = null
let mainRendererRecovery: ReturnType<typeof attachRendererRecovery> | null = null
const rendererCrashes: number[] = []
let isInitialStartup = true // 标记是否为初次启动
const isScheduledWakeup = isScheduledWakeupLaunch(process.argv)
const isAutoStart = process.argv.includes('--auto-start') || isScheduledWakeup

// 配置接口
interface AppConfig extends DesktopMascotHostPreferences {
  confirmBeforeClose: boolean
  desktopSessionMinimizeToTray?: boolean
  desktopSessionResolution?: unknown
  upgradeBackup?: { enabled?: boolean; directory?: string | null }
  lastCloseAction: 'quit' | 'tray'
  UI: {
    IfShowTray: boolean
    IfHideCloseButton: boolean
    location: string
    maximized: boolean
    size: string
    TrayItems?: TrayItem[]
  }
  Start: {
    IfMinimizeDirectly: boolean
    IfSelfStart: boolean
  }
  Update: {
    IfAutoUpdate: boolean
  }
  Function: {
    IfEnableTelemetry: boolean
  }

  [key: string]: unknown
}

// 默认配置
const defaultConfig: AppConfig = {
  confirmBeforeClose: true,
  desktopSessionMinimizeToTray: false,
  lastCloseAction: 'quit',
  UI: {
    IfShowTray: false,
    IfHideCloseButton: false,
    location: '100,100',
    maximized: false,
    size: '1600,1000',
  },
  Start: {
    IfMinimizeDirectly: false,
    IfSelfStart: false,
  },
  Update: {
    IfAutoUpdate: false,
  },
  Function: {
    IfEnableTelemetry: true,
  },
  customBackgroundPath: '',
  customSurfaceOpacity: 1,
}

//加载配置
function loadConfig(): AppConfig {
  try {
    const appRoot = getAppRoot()
    const configPath = path.join(appRoot, 'config', 'frontend_config.json')
    let config = { ...defaultConfig }

    if (fs.existsSync(configPath)) {
      const configData = fs.readFileSync(configPath, 'utf8')
      config = { ...config, ...JSON.parse(configData) }
    }

    if (Array.isArray(config.UI?.TrayItems)) {
      config.UI.TrayItems = normalizeTrayItems(config.UI.TrayItems)
    }

    {
      const backendConfig = readBackendDocument(appRoot, 'setting.yaml', 'Config.json') as
        | { Function?: { IfEnableTelemetry?: boolean } }
        | undefined
      const enabled = backendConfig?.Function?.IfEnableTelemetry
      if (typeof enabled === 'boolean') {
        config.Function = { ...config.Function, IfEnableTelemetry: enabled }
      }
    }
    return config
  } catch {
    logger.error('加载配置失败')
  }
  return defaultConfig
}

// 保存配置
function saveConfig(config: AppConfig): boolean {
  try {
    const appRoot = getAppRoot()
    const configDir = path.join(appRoot, 'config')
    const configPath = path.join(configDir, 'frontend_config.json')

    if (!fs.existsSync(configDir)) {
      fs.mkdirSync(configDir, { recursive: true })
    }

    fs.writeFileSync(configPath, JSON.stringify(config, null, 2), 'utf8')
    return true
  } catch {
    logger.error('保存配置失败')
    return false
  }
}

configureMainSentry(loadConfig().Function?.IfEnableTelemetry !== false)

// 创建托盘
function createTray(): boolean {
  if (tray) return !tray.isDestroyed()

  // 尝试多个可能的图标路径
  const iconPaths = [
    ...(process.platform === 'darwin' ? [path.join(app.getAppPath(), 'public/logo.png')] : []),
    path.join(__dirname, '../public/AUTO-MAS.ico'),
    path.join(process.resourcesPath, 'assets/AUTO-MAS.ico'),
    path.join(app.getAppPath(), 'public/AUTO-MAS.ico'),
    path.join(app.getAppPath(), 'dist/AUTO-MAS.ico'),
  ]

  let trayIcon

  try {
    // 尝试加载图标
    for (const iconPath of iconPaths) {
      if (fs.existsSync(iconPath)) {
        trayIcon = nativeImage.createFromPath(iconPath)
        if (!trayIcon.isEmpty()) {
          logger.info(`成功加载托盘图标: ${iconPath}`)
          break
        }
      }
    }

    // 不创建空图标托盘，避免窗口隐藏后用户找不到恢复入口。
    if (!trayIcon || trayIcon.isEmpty()) {
      logger.error('无法加载托盘图标')
      return false
    }
  } catch {
    logger.error('加载托盘图标失败')
    return false
  }

  try {
    tray = new Tray(
      process.platform === 'darwin' ? trayIcon.resize({ width: 18, height: 18 }) : trayIcon
    )
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`创建托盘失败: ${errorMsg}`)
    return false
  }
  tray.setToolTip('AUTO-MAS')

  // 从配置读取托盘菜单项，未配置时回落到默认菜单
  const currentConfig = loadConfig()
  const trayItems = currentConfig.UI.TrayItems
  const items = trayItems?.length ? trayItems : DEFAULT_TRAY_ITEMS
  rebuildTrayMenu(items)

  // 单击托盘图标显示/隐藏窗口
  tray.on('click', () => {
    if (!mainWindow) return
    if (mainWindow.isVisible()) {
      hideMainWindowToTray()
    } else {
      showMainWindow()
    }
  })

  return true
}

let startupPlanRequested = false

// 显示主窗口
function showMainWindow(): void {
  if (!mainWindow) return
  forceTrayVisibleUntilWindowShown = false
  if (mainWindow.isMinimized()) {
    mainWindow.restore()
  }
  mainWindow.setSkipTaskbar(false) // 恢复任务栏图标
  mainWindow.show()
  mainWindow.focus()
  updateTrayVisibility(loadConfig())
}

function hideMainWindowToTray(): boolean {
  if (!mainWindow || mainWindow.isDestroyed()) return false

  try {
    forceTrayVisibleUntilWindowShown = true
    if (!createTray()) {
      forceTrayVisibleUntilWindowShown = false
      return false
    }

    mainWindow.setSkipTaskbar(true)
    mainWindow.hide()
    updateTrayVisibility(loadConfig())
    return true
  } catch (error) {
    forceTrayVisibleUntilWindowShown = false
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`最小化到托盘失败: ${errorMsg}`)
    if (mainWindow && !mainWindow.isDestroyed()) {
      showMainWindow()
    }
    return false
  }
}

// 重建托盘右键菜单
function rebuildTrayMenu(items: TrayItem[]): void {
  if (!tray) return

  const effectiveItems = normalizeTrayItems(items)

  const menuItems: MenuItemConstructorOptions[] = []
  effectiveItems.forEach((item, index) => {
    // 在「退出」前插入分隔线，保持与旧版菜单一致的视觉区分
    if (item.action === 'quit' && index > 0) {
      menuItems.push({ type: 'separator' })
    }
    menuItems.push({
      label: item.label,
      click: () => handleTrayAction(item),
    })
  })

  if (desktopSession?.canShowPreview) {
    menuItems.unshift({
      label: desktopSession.showPreviewLabel,
      click: desktopSession.showPreview,
    })
  }
  tray.setContextMenu(Menu.buildFromTemplate(menuItems))
}

// 执行托盘菜单项动作
function handleTrayAction(item: TrayItem): void {
  beginMainFeature('tray_action_requested').finish({
    action_kind: item.action,
    outcome: 'accepted',
  })
  switch (item.action) {
    case 'show':
      showMainWindow()
      break
    case 'hide':
      hideMainWindowToTray()
      break
    case 'stopAll':
      void stopAllTasksByShortcut('tray')
      break
    case 'startTask':
      // 一键启动指定任务：需携带任务 ID 转发给渲染进程，由调度台新建任务并启动
      if (item.taskId) {
        requestTrayAction('startTask', item.taskId, item.label)
      } else {
        logger.warn('托盘启动任务缺少 taskId，忽略')
      }
      break
    case 'quit':
      // 退出转发给渲染进程，按任务运行状态确认。
      requestTrayAction('quit')
      break
  }
}

// 请求渲染进程处理托盘动作：启动任务或按运行状态确认退出。
function requestTrayAction(action: 'quit' | 'startTask', taskId?: string, label?: string): void {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('tray-action-request', { action, taskId, label })
  } else {
    // 无主窗口时无法弹确认窗/新建调度台，仅退出可直接执行；
    // renderer 不可用时 requestRendererClose 自动落入最终强杀兜底
    logger.warn('无主窗口，无法处理托盘动作，仅可执行退出')
    if (action === 'quit') {
      requestRendererClose('托盘退出（无主窗口）')
    }
    // startTask 依赖渲染进程新建调度台，无窗口时忽略
  }
}

// 销毁托盘
function destroyTray() {
  if (tray) {
    tray.destroy()
    tray = null
  }
}

// ==================== 协调退出 ====================

function clearQuitFallback(): void {
  if (quitFallbackTimer) {
    clearTimeout(quitFallbackTimer)
    quitFallbackTimer = null
  }
}

function cancelQuitRequest(token?: number): void {
  if (
    coordinatedQuit ||
    forceQuitInProgress ||
    quitBackendFlight ||
    quitBackendStopped ||
    localWindowExitAccepted
  )
    return
  if (token !== undefined && token !== activeQuitPreparation) return
  clearQuitFallback()
  closeTelemetry?.finish({ close_kind: closeTelemetryKind, outcome: 'cancelled' })
  closeTelemetry = null
  closeTelemetryKind = 'user'
  activeQuitPreparation = null
  quitConfirmationPending = false
  quitPreviewConsent = false
  quitPreparationExpired = false
  quitRequestInFlight = false
  relaunchAfterQuit = false
  cancelScheduledWakeupQuit()
  showMainWindow()
}

async function finishCoordinatedQuit(): Promise<void> {
  if (coordinatedQuit) return
  await stopAppUpdateForShutdown(true)
  await finishAssetPackageJobs()
  if (coordinatedQuit) return
  closeTelemetry?.finish({
    close_kind: forceQuitInProgress ? 'force' : closeTelemetryKind,
    outcome: 'accepted',
  })
  closeTelemetry = null
  finalizeElectronWindows()
}

function finalizeElectronWindows(): void {
  if (coordinatedQuit) return
  coordinatedQuit = true
  quitRequestInFlight = false
  clearQuitFallback()
  if (saveWindowStateTimeout) {
    clearTimeout(saveWindowStateTimeout)
    saveWindowStateTimeout = null
  }
  desktopSession?.finalizePreviewForQuit()
  destroyTray()
  app.quit()
}

// 主进程的所有退出兜底共享同一次受控停止，不以强杀代替分身预检。
function stopOwnedBackendForQuit(automatic?: OwnedAutomaticApplicationExit): Promise<void> {
  if (getBackendOwnership() !== 'owned' || quitBackendStopped) return Promise.resolve()
  if (quitBackendFlight) return quitBackendFlight
  const reason = automatic?.receipt.reason ?? (relaunchAfterQuit ? 'restart' : 'normal')
  quitBackendFlight = stopDesktopStartup(true, reason, automatic)
    .then(() => {
      if (automatic) {
        relaunchAfterQuit = reason === 'restart'
        observeScheduledWakeupQuit({ automatic: true })
      }
      quitBackendStopped = true
    })
    .finally(() => {
      quitBackendFlight = null
    })
  return quitBackendFlight
}

/** 后端主动退出由当前监督器的真实交接触发，不等 renderer 发送关闭请求。 */
async function finishAutomaticApplicationExit(
  request: OwnedAutomaticApplicationExit
): Promise<boolean> {
  if (getBackendOwnership() !== 'owned') return false
  if (coordinatedQuit || quitBackendStopped) return true
  if (quitBackendFlight || forceQuitInProgress) return false
  clearQuitFallback()
  activeQuitPreparation = null
  quitConfirmationPending = false
  quitRequestInFlight = true
  closeTelemetry ??= beginMainFeature('app_close_finished')
  closeTelemetryKind = 'backend'

  try {
    await stopOwnedBackendForQuit(request)
    await finishCoordinatedQuit()
  } catch (error) {
    logger.warn('自动退出交接未完成', error)
    if (!quitBackendStopped) {
      cancelQuitRequest()
      // 认领的回复可能暂时丢失；仍有效的同一轮交接允许下次轮询重试。
      return false
    }
    // 后端已确认退出；这里重试的是本地收尾，不再执行后端操作。
    quitFallbackTimer = setTimeout(() => {
      void forceQuitAfterRendererTimeout('自动退出的本地收尾重试')
    }, RENDERER_QUIT_FALLBACK_MS)
  }
  return true
}

async function forceQuitAfterRendererTimeout(reason: string): Promise<void> {
  if (forceQuitInProgress || coordinatedQuit) return
  closeTelemetry ??= beginMainFeature('app_close_finished')
  forceQuitInProgress = true
  clearQuitFallback()
  logger.error(`renderer 未完成协调退出，执行最终强制清理: ${reason}`)

  try {
    await stopOwnedBackendForQuit()
    // Runtime 终态确认后才允许 Electron 退出。
    await finishCoordinatedQuit()
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    closeTelemetry?.finish({ close_kind: 'force', outcome: 'failure' })
    closeTelemetry = null
    logger.error(`最终强制清理失败: ${errorMsg}`)
    const retryableState = markForceQuitFailed({
      coordinatedQuit,
      forceQuitInProgress,
      quitRequestInFlight,
      relaunchAfterQuit,
    })
    forceQuitInProgress = retryableState.forceQuitInProgress
    quitRequestInFlight = retryableState.quitRequestInFlight
    relaunchAfterQuit = retryableState.relaunchAfterQuit
    quitPreviewConsent = false
    cancelScheduledWakeupQuit()
    if (mainWindow && !mainWindow.isDestroyed()) {
      showMainWindow()
    } else if (app.isReady()) {
      try {
        createWindow()
      } catch (windowError) {
        const windowErrorMsg =
          windowError instanceof Error ? windowError.message : String(windowError)
        logger.error(`强制清理失败后重建窗口失败: ${windowErrorMsg}`)
      }
    }
    dialog.showErrorBox(
      'AUTO-MAS 无法安全退出',
      `未能确认后端进程已退出，前端将保持运行以避免遗留后台进程。\n\n${errorMsg}`
    )
  }
}

// 非正常停机只可确认关闭本地 UI；绝不冒用正常退出的分身凭证。
function offerProvenLocalWindowExit(): Promise<void> | null {
  if (localWindowExitConfirmation) return localWindowExitConfirmation
  if (
    !desktopSession ||
    getBackendOwnership() !== 'owned' ||
    relaunchAfterQuit ||
    quitBackendFlight
  )
    return null
  const proof = localWindowExitProof()
  if (!proof || !canReserveLocalWindowExit()) return null
  const windows = desktopSession
  clearQuitFallback()
  quitRequestInFlight = true
  localWindowExitConfirmation = (async () => {
    const confirmed = await windows.confirmLocalWindowExit()
    if (!confirmed || !canReserveLocalWindowExit() || !reserveLocalWindowExit(proof)) {
      cancelQuitRequest()
      return
    }
    localWindowExitAccepted = true
    reserveLocalWindowUpdateAdmission()
    cancelScheduledWakeupQuit()
    closeTelemetry?.finish({ close_kind: closeTelemetryKind, outcome: 'failure' })
    closeTelemetry = null
    logger.warn('后端进程已停止，仅关闭本地窗口；未核实分身状态')
    // 本地资源写入可以收束；不再尝试下载释放、后端停止或分身风险查询。
    await finishAssetPackageJobs()
    finalizeElectronWindows()
  })()
    .catch(error => {
      logger.warn('仅关闭本地窗口未完成', error)
      cancelQuitRequest()
    })
    .finally(() => {
      localWindowExitConfirmation = null
    })
  return localWindowExitConfirmation
}

function requestRendererClose(
  reason: string,
  confirmRunningTasks = false,
  checkedSession = false
): void {
  if (!canRequestRendererClose({ coordinatedQuit, forceQuitInProgress, quitRequestInFlight }))
    return
  if (!checkedSession && offerProvenLocalWindowExit()) return
  if (desktopSession && !checkedSession) {
    quitRequestInFlight = true
    void desktopSession.confirmAppQuit().then(confirmed => {
      if (quitBackendFlight || quitBackendStopped || coordinatedQuit || forceQuitInProgress) return
      quitRequestInFlight = false
      if (confirmed) {
        quitPreviewConsent = true
        requestRendererClose(reason, confirmRunningTasks, true)
      } else {
        cancelQuitRequest()
      }
    })
    return
  }
  observeScheduledWakeupQuit({ automatic: false })
  closeTelemetry ??= beginMainFeature('app_close_finished')
  const win = mainWindow
  if (!win || win.isDestroyed()) {
    void forceQuitAfterRendererTimeout(`${reason}（renderer 不可用）`)
    return
  }

  quitRequestInFlight = true
  // 先让用户看到窗口已经关闭，renderer 保留在后台继续完成后端清理。
  win.setSkipTaskbar(true)
  win.hide()
  logger.info(`请求 renderer 执行协调退出: ${reason}`)
  win.webContents.send('app-close-requested', confirmRunningTasks)
  quitFallbackTimer = setTimeout(() => {
    void forceQuitAfterRendererTimeout(`${reason}（等待 ${RENDERER_QUIT_FALLBACK_MS}ms 超时）`)
  }, RENDERER_QUIT_FALLBACK_MS)
}

// 更新托盘状态
function updateTrayVisibility(config: AppConfig) {
  // 普通最小化保留任务栏入口；隐藏到托盘后必须保留托盘恢复入口。
  const shouldShowTray =
    config.UI.IfShowTray ||
    desktopSession?.hiddenToTray ||
    forceTrayVisibleUntilWindowShown ||
    !mainWindow ||
    (!mainWindow.isVisible() && !mainWindow.isMinimized())

  if (shouldShowTray && !tray) {
    if (createTray()) logger.info('托盘图标已创建')
  } else if (!shouldShowTray && tray) {
    destroyTray()
    logger.info('托盘图标已销毁')
  }
}

let mainWindow: Electron.BrowserWindow | null = null
let desktopSession: ReturnType<typeof registerDesktopSession> | undefined
const mainWindowIcon = path.join(__dirname, '../public/AUTO-MAS.ico')
let logWindow: Electron.BrowserWindow | null = null
let virtualDisplayPromptWindow: Electron.BrowserWindow | null = null
const saveMascotPreferences = (patch: Partial<DesktopMascotHostPreferences>): void => {
  patchConfigFile(path.join(getAppRoot(), 'config', 'frontend_config.json'), patch, defaultConfig)
}
const mascotCapabilities = createMasDesktopMascotCapabilities({
  readPreferences: loadConfig,
  savePreferences: saveMascotPreferences,
  getMainWindow: () => mainWindow,
  onPreferencesChanged: () => desktopMascot.syncPreferences(),
})
const desktopMascot = createDesktopMascotHost({
  createRuntime: options => new DesktopMascotService(options),
  createMenuRuntime: options => new DesktopMascotMenuService(options),
  capabilities: mascotCapabilities,
  defaultMenu: DEFAULT_MASCOT_MENU,
  registerHandlers: mascotCapabilities.register,
  readPreferences: loadConfig,
  savePreferences: saveMascotPreferences,
  getMainWindow: () => mainWindow,
  resolveAssets: ({ desktopMascotId, appearanceId }) =>
    desktopMascotId
      ? getMascot(app.getPath('userData'), desktopMascotId)
      : appearanceId
        ? getAppearance(app.getPath('userData'), appearanceId)
        : null,
})
/** 日志窗打开时选中的那一份：后端的 app.log 或主进程的 frontend.log。 */
type LogWindowFile = 'app' | 'frontend'
type WindowActivity = 'visible' | 'background'
let lastWindowActivity: WindowActivity | null = null

function notifyWindowActivity(activity: WindowActivity) {
  const win = mainWindow
  if (
    !win ||
    win.isDestroyed() ||
    win.webContents.isDestroyed() ||
    lastWindowActivity === activity
  ) {
    return
  }

  win.webContents.send('window-activity-changed', activity)
  lastWindowActivity = activity
}

const TITLE_BAR_HEIGHT = 32
const RECOVERY_DRAG_HANDLE_WIDTH = 64

function findDisplayWithUsableTitleBar(bounds: Rectangle): Display | undefined {
  const handleWidth = Math.min(RECOVERY_DRAG_HANDLE_WIDTH, bounds.width)
  const handleHeight = Math.min(TITLE_BAR_HEIGHT, bounds.height)

  return screen.getAllDisplays().find(display => {
    const workArea = display.workArea

    return (
      bounds.x >= workArea.x &&
      bounds.y >= workArea.y &&
      bounds.x + handleWidth <= workArea.x + workArea.width &&
      bounds.y + handleHeight <= workArea.y + workArea.height
    )
  })
}

function centerBoundsInWorkArea(bounds: Rectangle, workArea: Rectangle): Rectangle {
  const width = Math.min(bounds.width, workArea.width)
  const height = Math.min(bounds.height, workArea.height)

  return {
    x: workArea.x + Math.floor((workArea.width - width) / 2),
    y: workArea.y + Math.floor((workArea.height - height) / 2),
    width,
    height,
  }
}

function parseConfigInteger(value: string | undefined, fallback: number): number {
  const parsed = Number.parseInt(value?.trim() ?? '', 10)
  return Number.isFinite(parsed) ? parsed : fallback
}

/**
 * 开发环境的不变式：前端必须由 vite 开发服务器提供。
 *
 * 在加载前端**之前**先校验，而不是等加载失败再兜底——否则一旦
 * VITE_DEV_SERVER_URL 缺失，加载逻辑会静默回退去读 dist/，让开发者
 * 以为跑的是当前源码。开发环境下任何异常都应优先指出，不能静默换一条路。
 *
 * 打包分发不受影响（由 vite 产出的静态资源在 dist/ 中，正常读取）。
 */
function assertDevelopmentRuntime(): void {
  if (isPackagedApplication()) return
  if (getDevelopmentServerUrl()) return

  const message =
    '开发环境未设置 VITE_DEV_SERVER_URL：前端必须由 vite 开发服务器提供，' +
    '不会回退读取 dist/ 中的构建产物。\n\n' +
    '请使用 yarn dev 启动（会同时拉起 vite 与 electron）。'
  logger.error(message)
  dialog.showErrorBox('AUTO-MAS 开发环境启动方式不正确', message)
  app.quit()
  process.exit(1)
}

function createWindow() {
  const windowStartedAt = performance.now()
  logger.info('开始创建主窗口')

  const config = loadConfig()

  // 解析配置
  const [rawW, rawH] = (config.UI.size ?? defaultConfig.UI.size).split(',')
  const [rawX, rawY] = (config.UI.location ?? defaultConfig.UI.location).split(',')
  const parsedW = parseConfigInteger(rawW, 1600)
  const parsedH = parseConfigInteger(rawH, 1000)
  const cfgW = parsedW > 0 ? parsedW : 1600
  const cfgH = parsedH > 0 ? parsedH : 1000
  const cfgX = parseConfigInteger(rawX, 100)
  const cfgY = parseConfigInteger(rawY, 100)

  const savedBounds = { x: cfgX, y: cfgY, width: cfgW, height: cfgH }
  const savedDisplay = findDisplayWithUsableTitleBar(savedBounds)
  const targetDisplay = savedDisplay ?? screen.getPrimaryDisplay()
  const sf = targetDisplay.scaleFactor

  const { width: waW, height: waH } = targetDisplay.workArea

  // 逻辑最小尺寸（DIP）
  const minDipW = Math.min(Math.floor(960 / sf), waW)
  const minDipH = Math.min(Math.floor(900 / sf), waH)

  // 初始窗口逻辑尺寸（DIP）
  let initW = Math.max(cfgW, minDipW)
  let initH = Math.max(cfgH, minDipH)

  // 不超过工作区
  initW = Math.min(initW, waW)
  initH = Math.min(initH, waH)

  const candidateBounds = { x: cfgX, y: cfgY, width: initW, height: initH }
  const candidateDisplay = findDisplayWithUsableTitleBar(candidateBounds)
  const initialBounds = candidateDisplay
    ? candidateBounds
    : centerBoundsInWorkArea(candidateBounds, screen.getPrimaryDisplay().workArea)
  const boundsWereAdjusted =
    initialBounds.x !== savedBounds.x ||
    initialBounds.y !== savedBounds.y ||
    initialBounds.width !== savedBounds.width ||
    initialBounds.height !== savedBounds.height

  if (boundsWereAdjusted) {
    config.UI.size = `${initialBounds.width},${initialBounds.height}`
    config.UI.location = `${initialBounds.x},${initialBounds.y}`
    saveConfig(config)
    logger.warn('保存的窗口边界已调整到当前显示器的可见区域')
  }

  // 关键：用局部常量 win，全程用它，类型不为 null
  const win = new BrowserWindow({
    x: initialBounds.x,
    y: initialBounds.y,
    width: initialBounds.width,
    height: initialBounds.height,
    minWidth: minDipW,
    minHeight: minDipH,
    useContentSize: true,
    frame: false,
    titleBarStyle: 'hidden',
    icon: mainWindowIcon,
    autoHideMenuBar: true,
    show: false, // 改为 false，等待页面加载完成后再显示
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#000000' : '#ffffff', // 根据系统主题设置背景色
    webPreferences: {
      additionalArguments: getRendererEnvironmentArguments(),
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      nodeIntegrationInSubFrames: false,
      sandbox: true,
      contextIsolation: true,
      backgroundThrottling: false, // 防止后台节流
    },
  })

  // 把局部的 win 赋值给模块级（供其他模块/函数用）
  recordDesktopStartup('主窗口构造', windowStartedAt)
  mainWindow = win
  nativeCloseHandlerReady = false
  desktopMascot.attachMainWindow(win)
  lastWindowActivity = null

  // 页面拒绝关闭时撤销唤醒重启义务，不忽略 beforeunload 的阻止。
  win.webContents.on('will-prevent-unload', cancelScheduledWakeupQuit)

  win.webContents.on('did-start-loading', () => {
    nativeCloseHandlerReady = false
  })

  // 崩溃时窗口若在托盘里，恢复后保持隐藏，不要自己弹出来打断用户。
  let keepHiddenAfterRecovery = false
  let hasLoadedMainWindow = false
  win.webContents.once('did-finish-load', () => {
    hasLoadedMainWindow = true
  })

  // 主框架重载或导航后旧确认窗已销毁，撤销等待；同文档路由切换不触发此事件。
  win.webContents.on('did-navigate', () => {
    if (quitConfirmationPending) cancelQuitRequest()
  })

  mainRendererRecovery = attachRendererRecovery(win, {
    crashHistory: rendererCrashes,
    isQuitting: () => coordinatedQuit || forceQuitInProgress || quitRequestInFlight,
    onRendererGone: () => {
      nativeCloseHandlerReady = false
      // 等待确认或保存期间 renderer 消失就取消退出，按通常崩溃流程恢复。
      if (quitConfirmationPending) cancelQuitRequest()
      else if (activeQuitPreparation !== null) cancelQuitRequest(activeQuitPreparation)
    },
    onReload: () => {
      // 首次加载失败仍按启动偏好恢复；加载后进入托盘的窗口继续保持隐藏。
      keepHiddenAfterRecovery = hasLoadedMainWindow && !win.isVisible()
    },
  })

  let responseIncident: ReturnType<
    typeof beginMainFeature<'renderer_responsiveness_changed'>
  > | null = null
  win.on('unresponsive', () => {
    desktopSession?.setRendererResponsive(win, false)
    if (!responseIncident) {
      responseIncident = beginMainFeature('renderer_responsiveness_changed')
      beginMainFeature('renderer_responsiveness_changed').finish({
        state: 'unresponsive',
        outcome: 'accepted',
      })
    }
    logger.warn('渲染进程无响应（主线程卡住），等待其自行恢复')
    recordMainCount('auto_mas.app.renderer.unresponsive', { component: 'electron-main' })
  })

  win.on('responsive', () => {
    desktopSession?.setRendererResponsive(win, true)
    responseIncident?.finish({ state: 'responsive', outcome: 'success' })
    responseIncident = null
    logger.info('渲染进程已恢复响应')
  })

  // Electron 在最大化窗口最小化后会让 isMaximized() 返回 false，单独记住恢复目标状态。
  let restoreToMaximized = Boolean(config.UI.maximized)
  win.on('maximize', () => {
    restoreToMaximized = true
    win.webContents.send('window-maximized-changed', true)
  })
  win.on('unmaximize', () => {
    restoreToMaximized = false
    win.webContents.send('window-maximized-changed', false)
  })
  win.on('restore', () => {
    notifyWindowActivity('visible')
    if (restoreToMaximized && !win.isMaximized()) {
      win.maximize()
    }
  })

  // 页面加载完成后再显示窗口，避免白屏闪烁
  win.webContents.on('did-finish-load', () => {
    // 崩溃前窗口就在托盘里，恢复后保持隐藏，不要打断用户。
    if (keepHiddenAfterRecovery) {
      keepHiddenAfterRecovery = false
      notifyWindowActivity('background')
      logger.info('重载页面已加载，窗口保持托盘隐藏状态')
      return
    }

    // 沿用旧启动字段保存用户偏好，静默自启始终直接进入托盘。
    if (
      isAutoStart &&
      isInitialStartup &&
      config.Start.IfMinimizeDirectly &&
      !startupPlanRequested &&
      hideMainWindowToTray()
    ) {
      notifyWindowActivity('background')
      logger.info('静默启动，窗口已进入托盘')
    } else {
      win.show()
      logger.info('页面加载完成，窗口已显示')
    }
  })

  // 根据显示器动态更新最小尺寸/边界
  const recomputeMinSize = () => {
    // 这里用 win，不会是 null
    const isMinimized = win.isMinimized()
    const bounds = isMinimized ? win.getNormalBounds() : win.getBounds()
    const disp = screen.getDisplayMatching(bounds)
    const s = disp.scaleFactor
    const w = Math.min(Math.floor(960 / s), disp.workArea.width)
    const h = Math.min(Math.floor(900 / s), disp.workArea.height)

    const [curMinW, curMinH] = win.getMinimumSize()
    if (w !== curMinW || h !== curMinH) {
      win.setMinimumSize(w, h)
    }

    if (win.isMaximized() || isMinimized) return

    const { width: wW, height: wH } = disp.workArea
    const newBounds = { ...bounds }
    if (newBounds.width > wW) newBounds.width = wW
    if (newBounds.height > wH) newBounds.height = wH
    if (newBounds.width < w) newBounds.width = w
    if (newBounds.height < h) newBounds.height = h

    if (newBounds.width !== bounds.width || newBounds.height !== bounds.height) {
      win.setBounds(newBounds)
    }
  }

  const ensureWindowIsVisible = () => {
    if (win.isDestroyed()) return

    const wasMinimized = win.isMinimized()
    const wasVisible = win.isVisible()
    const wasMaximized = win.isMaximized() || (!wasVisible && restoreToMaximized)
    const bounds = wasMaximized || wasMinimized ? win.getNormalBounds() : win.getBounds()
    if (findDisplayWithUsableTitleBar(bounds)) return

    const safeBounds = centerBoundsInWorkArea(bounds, screen.getPrimaryDisplay().workArea)

    if (!wasMinimized && wasMaximized) win.unmaximize()
    win.setBounds(safeBounds)
    if (!wasMinimized && wasMaximized) {
      if (wasVisible) {
        win.maximize()
      } else {
        restoreToMaximized = true
      }
    }

    const currentConfig = loadConfig()
    currentConfig.UI.size = `${safeBounds.width},${safeBounds.height}`
    currentConfig.UI.location = `${safeBounds.x},${safeBounds.y}`
    currentConfig.UI.maximized = wasMaximized
    saveConfig(currentConfig)
    logger.warn('显示器布局发生变化，窗口已恢复到主显示器中央')
  }

  const handleDisplayConfigurationChanged = () => {
    ensureWindowIsVisible()
    recomputeMinSize()
  }

  // 监听显示器变化/窗口移动
  win.on('moved', recomputeMinSize)
  win.on('resized', recomputeMinSize)
  screen.on('display-metrics-changed', handleDisplayConfigurationChanged)
  screen.on('display-removed', handleDisplayConfigurationChanged)

  win.setMenuBarVisibility(false)
  assertDevelopmentRuntime()
  const pageLoadStartedAt = performance.now()
  win.webContents.once('dom-ready', () => recordDesktopStartup('页面 DOM 就绪', pageLoadStartedAt))
  win.once('ready-to-show', () => recordDesktopStartup('窗口可绘制', pageLoadStartedAt))
  win.webContents.once('did-finish-load', () => {
    recordDesktopStartup('页面加载完成', pageLoadStartedAt)
    const checkPageZoom = () => {
      void promptLowPageZoom(win, config.language).catch(error =>
        logger.warn('检查或恢复界面缩放失败', error)
      )
    }
    // 静默启动时等到用户打开主窗口，再显示缩放提示。
    if (win.isVisible()) checkPageZoom()
    else win.once('show', checkPageZoom)
  })
  const devServer = getDevelopmentServerUrl()
  if (devServer) {
    logger.info(`加载开发服务器: ${devServer}`)
    win.loadURL(devServer)
  } else {
    const indexHtmlPath = path.join(app.getAppPath(), 'dist', 'index.html')
    logger.info(`加载生产环境页面: ${indexHtmlPath}`)
    win.loadFile(indexHtmlPath)
  }

  // 窗口事件处理
  win.on('close', (event: Electron.Event) => {
    const quitState = { coordinatedQuit, forceQuitInProgress, quitRequestInFlight }

    if (!mainRendererRecovery?.isSessionEnding() && !canElectronExitImmediately(quitState)) {
      event.preventDefault()
      if (forceQuitInProgress) {
        logger.warn('强制清理仍在进行，暂不允许窗口提前关闭')
        return
      }
      if (
        win.webContents.isDestroyed() ||
        win.webContents.isCrashed() ||
        !nativeCloseHandlerReady
      ) {
        requestRendererClose('窗口关闭（renderer 不可用或尚未就绪）', true)
      } else {
        win.webContents.send('native-window-close-requested')
      }
    } else {
      // 协调退出和系统会话结束均直接关闭，并立即保存窗口状态。
      if (!win.isDestroyed()) {
        try {
          const config = loadConfig()
          const isMinimized = win.isMinimized()
          const bounds = isMinimized ? win.getNormalBounds() : win.getBounds()
          const isMaximized =
            !win.isVisible() || isMinimized ? restoreToMaximized : win.isMaximized()

          if (!isMaximized) {
            config.UI.size = `${bounds.width},${bounds.height}`
            config.UI.location = `${bounds.x},${bounds.y}`
          }
          config.UI.maximized = isMaximized

          saveConfig(config)
          logger.info('窗口状态已保存')
        } catch {
          logger.error('保存窗口状态失败')
        }
      }
    }
  })

  win.on('closed', () => {
    logger.info('主窗口已关闭')
    mainRendererRecovery = null
    nativeCloseHandlerReady = false
    closeVirtualDisplayPrompt()
    // 清理监听（可选）
    screen.removeListener('display-metrics-changed', handleDisplayConfigurationChanged)
    screen.removeListener('display-removed', handleDisplayConfigurationChanged)
    // 置空模块级引用
    mainWindow = null
  })

  win.on('minimize', () => {
    notifyWindowActivity('background')
  })

  win.on('show', () => {
    notifyWindowActivity('visible')
    if (restoreToMaximized && !win.isMaximized() && !win.isMinimized()) {
      win.maximize()
    }
    const currentConfig = loadConfig()
    win.setSkipTaskbar(false)
    updateTrayVisibility(currentConfig)
    logger.info('窗口已显示，任务栏图标已恢复')
  })

  win.on('hide', () => {
    notifyWindowActivity('background')
    updateTrayVisibility(loadConfig())
  })

  // 窗口尺寸/位置变化时防抖保存
  const debounceSaveState = () => {
    if (saveWindowStateTimeout) {
      clearTimeout(saveWindowStateTimeout)
    }
    saveWindowStateTimeout = setTimeout(() => {
      if (win && !win.isDestroyed()) {
        try {
          const config = loadConfig()
          const isMinimized = win.isMinimized()
          const bounds = isMinimized ? win.getNormalBounds() : win.getBounds()
          const isMaximized =
            !win.isVisible() || isMinimized ? restoreToMaximized : win.isMaximized()

          if (!isMaximized) {
            config.UI.size = `${bounds.width},${bounds.height}`
            config.UI.location = `${bounds.x},${bounds.y}`
          }
          config.UI.maximized = isMaximized

          saveConfig(config)
          logger.info('窗口状态已自动保存')
        } catch {
          logger.error('保存窗口状态失败')
        }
      }
    }, 500)
  }

  win.on('resize', debounceSaveState)
  win.on('move', debounceSaveState)

  // 主窗口创建完成
  logger.info('主窗口创建完成')

  // 注册初始化处理器
  registerInitializationHandlers(win)
  logger.info('应用初始化处理器已注册')

  // 注册文件处理器
  registerFileHandlers()
  logger.info('文件处理器已注册')

  // 初始托盘配置（使用文件配置）
  updateTrayVisibility(config)
  recordDesktopStartup('主窗口与 IPC 装配', windowStartedAt)

  // 等待窗口准备完成后再初始化托盘和处理启动配置
  win.webContents.once('did-finish-load', () => {
    recordMainStartup()

    // 重新加载配置以确保获取最新配置
    const currentConfig = loadConfig()

    // 根据配置初始化托盘
    updateTrayVisibility(currentConfig)

    // 标记初次启动已完成
    isInitialStartup = false
  })
}

// 创建日志窗口
// file 指定落地时选中哪一份日志；启动/初始化路径要的是主进程写的 frontend.log，
// 因为那时后端还没起来，debug/app.log 不存在或者还停在上一轮。
function createLogWindow(file?: LogWindowFile) {
  // 如果日志窗口已存在，则切到请求的那一份再聚焦——只聚焦的话，之前停在后端日志的窗口
  // 会让「查看日志」看上去仍然没有内容，正是这次要修的现象。
  if (logWindow && !logWindow.isDestroyed()) {
    if (file) logWindow.webContents.send('log:selectFile', file)
    logWindow.focus()
    return
  }

  logger.info('创建日志窗口')

  logWindow = new BrowserWindow({
    width: 1200,
    height: 800,
    title: '日志查看 - AUTO-MAS',
    webPreferences: {
      additionalArguments: getRendererEnvironmentArguments(),
      nodeIntegration: false,
      nodeIntegrationInSubFrames: false,
      sandbox: true,
      contextIsolation: true,
      preload: path.join(__dirname, 'preload.js'),
    },
    autoHideMenuBar: true,
    show: false,
  })

  const hash = file ? `/logs?file=${file}` : '/logs'
  const devServer = getDevelopmentServerUrl()
  if (devServer) {
    logWindow.loadURL(`${devServer}#${hash}`)
  } else {
    const indexHtmlPath = path.join(app.getAppPath(), 'dist', 'index.html')
    logWindow.loadFile(indexHtmlPath, { hash })
  }

  logWindow.once('ready-to-show', () => {
    logWindow?.show()
  })

  logWindow.on('closed', () => {
    logger.info('日志窗口已关闭')
    logWindow = null
  })
}

// ==================== 虚拟显示器询问弹窗 ====================
// 真实显示器回来了但有任务在跑，后端不拆虚拟屏、改为问用户。此时虚拟屏是主显示器，
// 主窗口和任务栏都留在看不见的那块上，所以这个弹窗必须另开窗口、放到回来的那块屏
// 右下角，而不是画在主窗口里。它只是一个壳：数据由主窗口渲染进程从后端消息转来，
// 用户选择由弹窗发出，拆除请求由主进程持有直到接口返回。

interface VirtualDisplayPromptPayload {
  /** 回来的真实显示设备名 */
  returned: string[]
  /** 回来那块屏的工作区，物理像素；后端读不到时为空 */
  monitor?: { left: number; top: number; right: number; bottom: number } | null
}

let virtualDisplayPromptPayload: VirtualDisplayPromptPayload | null = null
let virtualPromptAnalytics: ReturnType<
  typeof beginMainFeature<'virtual_display_prompt_answered'>
> | null = null
ipcMain.on('vdd-prompt:observe', (event, choice: unknown) => {
  if (!isApplicationWindowSender(event, virtualDisplayPromptWindow, { allowDevelopment: true }))
    return
  if (choice !== 'keep') return
  virtualPromptAnalytics?.finish({ choice: 'keep', outcome: 'success' })
  virtualPromptAnalytics = null
})

// 拆除会先广播关闭弹窗再返回 HTTP；请求与终态由主进程持有，避免窗口销毁后漏记。
ipcMain.handle('vdd-prompt:detach', async event => {
  if (!isApplicationWindowSender(event, virtualDisplayPromptWindow, { allowDevelopment: true }))
    return null
  virtualPromptAnalytics?.finish({ choice: 'remove', outcome: 'accepted' })
  virtualPromptAnalytics = null
  return detachPromptVirtualDisplay(getLocalApiEndpoint())
})

const VDD_PROMPT_WIDTH = 460
const VDD_PROMPT_HEIGHT = 240
const VDD_PROMPT_MARGIN = 16

function isVirtualDisplayPromptPayload(value: unknown): value is VirtualDisplayPromptPayload {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<VirtualDisplayPromptPayload>
  if (!Array.isArray(candidate.returned)) return false
  const monitor = candidate.monitor
  if (monitor == null) return true
  return (
    typeof monitor === 'object' &&
    ['left', 'top', 'right', 'bottom'].every(
      key => typeof (monitor as Record<string, unknown>)[key] === 'number'
    )
  )
}

/**
 * 弹窗该落在哪块屏。
 * 后端给的矩形是物理像素，Electron 的屏幕坐标是 DIP，Windows 上要先换算再找屏；
 * 没给矩形就挑一块非主显示器——虚拟屏是在无输出时挂上的，此刻一定是主显示器。
 */
function resolveVirtualDisplayPromptDisplay(payload: VirtualDisplayPromptPayload): Display {
  const rect = payload.monitor
  if (rect) {
    const physicalCenter = {
      x: Math.round((rect.left + rect.right) / 2),
      y: Math.round((rect.top + rect.bottom) / 2),
    }
    const dipCenter =
      process.platform === 'win32' && typeof screen.screenToDipPoint === 'function'
        ? screen.screenToDipPoint(physicalCenter)
        : physicalCenter
    return screen.getDisplayNearestPoint(dipCenter)
  }
  const primary = screen.getPrimaryDisplay()
  return screen.getAllDisplays().find(display => display.id !== primary.id) ?? primary
}

function virtualDisplayPromptBounds(display: Display): Rectangle {
  const area = display.workArea
  return {
    x: area.x + area.width - VDD_PROMPT_WIDTH - VDD_PROMPT_MARGIN,
    y: area.y + area.height - VDD_PROMPT_HEIGHT - VDD_PROMPT_MARGIN,
    width: VDD_PROMPT_WIDTH,
    height: VDD_PROMPT_HEIGHT,
  }
}

function showVirtualDisplayPrompt(payload: VirtualDisplayPromptPayload): void {
  virtualDisplayPromptPayload = payload
  const display = resolveVirtualDisplayPromptDisplay(payload)
  const bounds = virtualDisplayPromptBounds(display)

  if (virtualDisplayPromptWindow && !virtualDisplayPromptWindow.isDestroyed()) {
    virtualDisplayPromptWindow.setBounds(bounds)
    virtualDisplayPromptWindow.webContents.send('vdd-prompt:data', payload)
    virtualDisplayPromptWindow.showInactive()
    return
  }

  logger.info(
    `创建虚拟显示器询问弹窗：回来的显示器 ${payload.returned.join(', ')}，落在显示器 ${display.id} 的 ${JSON.stringify(bounds)}`
  )

  virtualPromptAnalytics = beginMainFeature('virtual_display_prompt_answered')
  const win = new BrowserWindow({
    ...bounds,
    frame: false,
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    show: false,
    title: '虚拟显示器 - AUTO-MAS',
    webPreferences: {
      additionalArguments: getRendererEnvironmentArguments(),
      nodeIntegration: false,
      nodeIntegrationInSubFrames: false,
      sandbox: true,
      contextIsolation: true,
      preload: path.join(__dirname, 'preload.js'),
    },
    autoHideMenuBar: true,
  })
  virtualDisplayPromptWindow = win
  win.setMenuBarVisibility(false)

  const hash = '/vdd-prompt'
  const devServer = getDevelopmentServerUrl()
  if (devServer) {
    win.loadURL(`${devServer}#${hash}`)
  } else {
    win.loadFile(path.join(app.getAppPath(), 'dist', 'index.html'), { hash })
  }

  win.once('ready-to-show', () => {
    if (win.isDestroyed()) return
    // 创建时给的 bounds 可能被 DPI 折算挪动，显示前再摆一次
    win.setBounds(bounds)
    // 不抢焦点：正在跑的脚本可能靠键盘操作游戏，焦点一走就打断
    win.showInactive()
  })

  win.on('closed', () => {
    if (virtualDisplayPromptWindow === win) {
      virtualDisplayPromptWindow = null
      virtualDisplayPromptPayload = null
      virtualPromptAnalytics = null
    }
    logger.info('虚拟显示器询问弹窗已关闭')
  })
}

function closeVirtualDisplayPrompt(): void {
  const win = virtualDisplayPromptWindow
  virtualDisplayPromptWindow = null
  virtualDisplayPromptPayload = null
  virtualPromptAnalytics = null
  if (win && !win.isDestroyed()) {
    win.close()
  }
}

ipcMain.handle('vdd-prompt:show', (_event, payload: unknown) => {
  if (!isVirtualDisplayPromptPayload(payload)) {
    logger.warn(`虚拟显示器询问弹窗收到无法识别的数据: ${JSON.stringify(payload)}`)
    return { success: false, error: 'invalid payload' }
  }
  try {
    showVirtualDisplayPrompt(payload)
    return { success: true }
  } catch (error) {
    logger.error('打开虚拟显示器询问弹窗失败:', error)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
})

ipcMain.handle('vdd-prompt:close', () => {
  closeVirtualDisplayPrompt()
})

// 弹窗页面挂载后自己来取：主进程在 did-finish-load 时推送会早于 Vue 组件注册监听
ipcMain.handle('vdd-prompt:get', () => virtualDisplayPromptPayload)

// 日志系统 IPC 处理器
ipcMain.handle(
  'log:write',
  async (_event, level: string, moduleName: string, ...args: unknown[]) => {
    try {
      const rendererLogger = getLogger(moduleName)
      const message = args
        .map(arg => (typeof arg === 'object' ? JSON.stringify(arg) : String(arg)))
        .join(' ')

      switch (level) {
        case 'debug':
          rendererLogger.debug(message)
          break
        case 'info':
          rendererLogger.info(message)
          break
        case 'warn':
          rendererLogger.warn(message)
          break
        case 'error':
          rendererLogger.error(message)
          break
        default:
          rendererLogger.info(message)
      }
    } catch (error) {
      console.error('写入日志失败:', error)
    }
  }
)

ipcMain.handle('log:export', async (_event, rawDialogLabels?: unknown) => {
  return observeDiagnosticExport('none', async () => {
    try {
      if (!mainWindow)
        return { success: false, error: '窗口未初始化', errorCode: 'window-unavailable' }

      const dialogLabels =
        rawDialogLabels && typeof rawDialogLabels === 'object'
          ? (rawDialogLabels as { title?: unknown; zipFilterName?: unknown })
          : undefined
      const appRoot = getAppRoot()
      const debugDir = path.join(appRoot, 'debug')

      if (!fs.existsSync(debugDir)) {
        return { success: false, error: '日志目录不存在', errorCode: 'directory-missing' }
      }

      // 选择保存位置
      const result = await dialog.showSaveDialog(mainWindow, {
        title: typeof dialogLabels?.title === 'string' ? dialogLabels.title : '导出日志',
        defaultPath: `logs-${new Date().toISOString().slice(0, 10)}.zip`,
        filters: [
          {
            name:
              typeof dialogLabels?.zipFilterName === 'string'
                ? dialogLabels.zipFilterName
                : 'ZIP文件',
            extensions: ['zip'],
          },
        ],
      })

      if (result.canceled || !result.filePath) {
        return { success: false, error: '用户取消' }
      }

      const zipPath = result.filePath
      await flushStartupHardwareLog()

      // 与问题包同一套脱敏（日志里的推送密钥、家目录等），但不设大小上限：这里要的就是全部日志
      const zip = new AdmZip()
      const state: CollectorState = {
        zip,
        entries: [],
        archiveBytes: 0,
        maxEntryBytes: Number.POSITIVE_INFINITY,
        maxArchiveBytes: Number.POSITIVE_INFINITY,
      }

      // 递归收集 debug 目录，沿用脱敏并跳过符号链接；覆盖已有压缩包时不把自身再装进去。
      const hasFiles = addDirectory(state, debugDir, '', {
        includeFile: sourcePath => path.relative(sourcePath, zipPath) !== '',
      })
      if (!hasFiles) {
        return { success: false, error: '日志目录为空，没有可导出的文件', errorCode: 'no-files' }
      }

      // 读不出来、解不开的文件不会原样放进包（那样就把没打码的内容发出去了），要让人知道少了哪些
      const skipped = state.entries.filter(entry => entry.status === 'skipped')
      for (const entry of state.entries) {
        if (entry.status === 'skipped') {
          logger.warn(`未能导出: ${entry.path}（${entry.reason}）`)
        } else {
          logger.info(`添加文件到压缩包: ${entry.path}`)
        }
      }

      // 保存 ZIP 文件
      zip.writeZip(zipPath)
      logger.info(`日志压缩包已导出: ${zipPath}`)

      return {
        success: true,
        message:
          skipped.length > 0
            ? `日志压缩包导出成功，${skipped.map(entry => entry.path).join('、')} 未能导出`
            : '日志压缩包导出成功',
        skippedPaths: skipped.map(entry => entry.path),
        zipPath: zipPath,
      }
    } catch (error) {
      logger.error('导出日志失败:', error)
      return {
        success: false,
        error: error instanceof Error ? error.message : String(error),
      }
    }
  })
})

ipcMain.handle('specialty:issueReportOptions', async () => {
  const index = await fetchInstalledIssueReportRules(getLocalApiEndpoint())
  return Object.fromEntries(
    [...index].map(([configType, rule]) => [
      configType,
      {
        displayName: rule.displayName,
        scope: rule.kind === 'framework' ? rule.scope : 'specialty',
        segmented: rule.kind === 'segmented',
      },
    ])
  )
})

ipcMain.handle(
  'specialty:exportIssueReport',
  async (_event, target: unknown, labels?: { title?: unknown; zipFilterName?: unknown }) => {
    const appRoot = getAppRoot()
    const scriptId =
      typeof target === 'string'
        ? target
        : target &&
            typeof target === 'object' &&
            'configType' in target &&
            typeof target.configType === 'string'
          ? findCurrentIssueReportScript(appRoot, target.configType)
          : undefined
    const configType = scriptId && resolveIssueReportScriptType(appRoot, scriptId)
    if (!scriptId || !configType) return { success: false, errorCode: 'no-script' }

    return observeDiagnosticExport(diagnosticScriptType(configType), async () => {
      try {
        if (!mainWindow || mainWindow.isDestroyed())
          return { success: false, error: '窗口未初始化' }
        const window = mainWindow
        const endpoint = getLocalApiEndpoint()
        const index = await fetchInstalledIssueReportRules(endpoint)
        const rule = index.get(configType)
        if (!rule) return { success: false, errorCode: 'unsupported-specialty' }
        const title =
          typeof labels?.title === 'string' ? labels.title : `导出 ${rule.displayName} 问题包`

        if (rule.kind === 'segmented')
          return await openSegmentedIssueReport(endpoint, scriptId, {
            selectDirectory: async () => {
              const result = await dialog.showOpenDialog(window, {
                title,
                properties: ['openDirectory', 'createDirectory'],
              })
              return result.canceled ? null : (result.filePaths[0] ?? null)
            },
            openDirectory: directory => shell.openPath(directory),
          })

        const frameworkTypes = new Set(
          [...index].filter(([, rule]) => rule.kind === 'framework').map(([type]) => type)
        )
        const framework =
          rule.kind === 'framework'
            ? resolveFrameworkIssueReport(appRoot, scriptId, rule, frameworkTypes)
            : undefined
        if (rule.kind === 'framework' && !framework)
          return { success: false, errorCode: 'no-script' }

        const safeName = rule.displayName.replace(/[\\/:*?"<>|]/g, '_').trim()
        const prefix = framework?.fileNamePrefix ?? `${safeName}-logs`
        const date = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
        const result = await dialog.showSaveDialog(window, {
          title,
          defaultPath: `${prefix}-${date}.zip`,
          filters: [
            {
              name: typeof labels?.zipFilterName === 'string' ? labels.zipFilterName : 'ZIP文件',
              extensions: ['zip'],
            },
          ],
        })
        if (result.canceled || !result.filePath) return { success: false, error: '用户取消' }
        if (resolveIssueReportScriptType(appRoot, scriptId) !== configType)
          return { success: false, errorCode: 'no-script' }
        if (rule.kind === 'framework') {
          const current = resolveFrameworkIssueReport(appRoot, scriptId, rule, frameworkTypes)
          return current
            ? await current.save(result.filePath)
            : { success: false, errorCode: 'no-script' }
        }
        return await createInstallationIssueReport(appRoot, result.filePath, rule)
      } catch (error) {
        logger.error('导出专项问题包失败:', error)
        return {
          success: false,
          errorCode: 'export-failed',
          error: error instanceof Error ? error.message : String(error),
        }
      }
    })
  }
)

ipcMain.handle('data:backup', async () => {
  return observeDataBackup(async () => {
    let partialPath: string | undefined

    try {
      if (!mainWindow || mainWindow.isDestroyed()) {
        return { success: false, error: '窗口未初始化' }
      }

      const result = await dialog.showSaveDialog(mainWindow, {
        title: '导出数据备份',
        defaultPath: `AUTO-MAS-backup-${new Date().toISOString().slice(0, 10)}.zip`,
        filters: [{ name: 'ZIP文件', extensions: ['zip'] }],
      })

      if (result.canceled || !result.filePath) {
        return { success: false, error: '用户取消' }
      }

      const zipPath = result.filePath
      partialPath = `${zipPath}.part-${process.pid}-${Date.now()}`
      const response = await fetch(`${getLocalApiEndpoint()}/api/setting/backup`, {
        method: 'GET',
      })

      if (!response.ok) {
        throw new Error(
          `HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ''}`
        )
      }
      if (!response.body) {
        throw new Error('后端未返回备份文件内容')
      }

      const file = await fs.promises.open(partialPath, 'wx')
      try {
        for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
          await file.write(chunk)
        }
      } finally {
        await file.close()
      }

      await fs.promises.rename(partialPath, zipPath)
      partialPath = undefined
      logger.info(`数据备份已导出: ${zipPath}`)

      return {
        success: true,
        message: '数据备份导出成功',
        zipPath,
      }
    } catch (error) {
      if (partialPath) {
        await fs.promises.unlink(partialPath).catch(() => undefined)
      }

      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`导出数据备份失败: ${errorMsg}`)
      return { success: false, error: errorMsg }
    }
  })
})

// 传了 fromOffset 走增量形态，返回 { content, size, reset }；否则沿用整份字符串
ipcMain.handle(
  'log:getContent',
  async (_event, lines?: number, fileName?: string, fromOffset?: number) => {
    const logPath = path.join(getAppRoot(), 'debug', fileName || 'frontend.log')
    try {
      if (typeof fromOffset === 'number') {
        return await readLogIncrement(logPath, fromOffset)
      }
      return await readLogContent(logPath, lines)
    } catch (error) {
      logger.error('读取日志内容失败:', error)
      // 增量形态下按「没有新内容」处理，下一轮继续从同一偏移读
      return typeof fromOffset === 'number' ? { content: '', size: fromOffset, reset: false } : ''
    }
  }
)

ipcMain.handle('log:openWindow', async (_event, file?: LogWindowFile) => {
  try {
    createLogWindow(file)
    return { success: true }
  } catch (error) {
    logger.error('打开日志窗口失败:', error)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
})

// IPC处理函数
ipcMain.handle('open-dev-tools', () => {
  if (mainWindow) {
    mainWindow.webContents.openDevTools({ mode: 'undocked' })
  }
})

// 窗口控制
ipcMain.handle('window-minimize', () => {
  if (!mainWindow || mainWindow.isDestroyed()) return false

  mainWindow.minimize()
  return true
})

ipcMain.handle('window-maximize', () => {
  if (mainWindow) {
    if (mainWindow.isMaximized()) {
      mainWindow.unmaximize()
    } else {
      mainWindow.maximize()
    }
  }
})

ipcMain.handle('window-close', () => {
  requestRendererClose('renderer 请求关闭窗口')
})

// 页面加载事件不能证明 Vue 已挂载；只接受当前主窗口主 frame 的就绪信号。
ipcMain.on('renderer-ready', event => {
  if (!isApplicationWindowSender(event, mainWindow, { allowDevelopment: true })) return
  recordDesktopStartup('Vue 根组件就绪')
  if (event.senderFrame) mainRendererRecovery?.rendererReady(event.senderFrame)
})

ipcMain.on('native-window-close-handler-ready', event => {
  if (mainWindow && event.sender === mainWindow.webContents) {
    nativeCloseHandlerReady = true
  }
})

ipcMain.handle('window-hide-to-tray', () => {
  return hideMainWindowToTray()
})

ipcMain.handle('get-window-activity', () => {
  if (lastWindowActivity) {
    return lastWindowActivity
  }

  if (!mainWindow || mainWindow.isDestroyed()) {
    return 'background' as const
  }

  return mainWindow.isVisible() && !mainWindow.isMinimized() ? 'visible' : 'background'
})

// 窗口聚焦（从托盘/最小化状态恢复并激活到前台）
ipcMain.handle('window-focus', () => {
  showMainWindow()
})

// 电源操作倒计时警示：把窗口从托盘/最小化拉到最前并临时置顶。
// 只调 focus() 会被 Windows 的前台锁定挡下，用户很容易错过即将执行的关机/休眠。
const POWER_WARNING_TOPMOST_MS = 120000
let powerWarningTopmostTimer: ReturnType<typeof setTimeout> | undefined

function releasePowerWarningTopmost(): void {
  if (powerWarningTopmostTimer) {
    clearTimeout(powerWarningTopmostTimer)
    powerWarningTopmostTimer = undefined
  }
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setAlwaysOnTop(false)
  }
}

ipcMain.handle('power-warning:start', () => {
  if (!mainWindow || mainWindow.isDestroyed()) return

  showMainWindow()
  mainWindow.setAlwaysOnTop(true, 'screen-saver')
  mainWindow.moveTop()

  // 渲染进程崩溃或撤回事件丢失时不能让窗口永久置顶，兜底时限取一次 60 秒倒计时的两倍
  if (powerWarningTopmostTimer) clearTimeout(powerWarningTopmostTimer)
  powerWarningTopmostTimer = setTimeout(releasePowerWarningTopmost, POWER_WARNING_TOPMOST_MS)

  logger.info('电源操作倒计时警示: 窗口已置顶')
})

ipcMain.handle('power-warning:end', () => {
  releasePowerWarningTopmost()
})

// 添加应用重启处理器
ipcMain.handle('app-restart', event => {
  if (!isApplicationWindowSender(event, mainWindow, { allowDevelopment: true })) return
  if (
    !canRequestApplicationRestart({
      coordinatedQuit,
      forceQuitInProgress,
      quitRequestInFlight,
      backendStopInFlight: quitBackendFlight !== null,
      backendStopped: quitBackendStopped,
    })
  )
    return
  logger.info('重启应用程序...')
  relaunchAfterQuit = true
  requestRendererClose('应用重启')
})

// 后端请求的重启：只置「这次退出后重新拉起」，退出本身仍走 app-quit 那条已协调好的路。
// 这里不调 requestRendererClose：调用它的收尾流程已经把连接关了，再发一次窗口关闭请求
// 只会等渲染进程确认，等不到就落进强制退出兜底，反而把重启变成超时。
ipcMain.handle('app-restart-on-quit', event => {
  if (
    getBackendOwnership() === 'owned' ||
    !isApplicationWindowSender(event, mainWindow, { allowDevelopment: true })
  )
    return
  logger.info('已标记退出后重新启动应用')
  relaunchAfterQuit = true
})

// renderer 仅在后端优雅关闭或超时兜底完成后调用，作为最终退出确认。
ipcMain.on('app-backend-close-observed', (event, request: unknown) => {
  if (!isAnalyticsSender(event)) return
  observeScheduledWakeupQuit(request)
  closeTelemetry ??= beginMainFeature('app_close_finished')
  closeTelemetryKind = 'backend'
})

ipcMain.handle('app-stop-backend-for-quit', async event => {
  if (!isApplicationWindowSender(event, mainWindow, { allowDevelopment: true }))
    return { success: false, error: '无效的应用退出请求' }
  if (localWindowExitConfirmation || localWindowExitAccepted)
    return { success: false, error: '正在确认仅关闭本地窗口' }
  if (getBackendOwnership() !== 'owned') return { success: true }
  quitRequestInFlight = true
  clearQuitFallback()
  try {
    await stopOwnedBackendForQuit()
    if (!coordinatedQuit) {
      // 已确认后端收尾，renderer 无响应时也只需关闭本地窗口。
      clearQuitFallback()
      quitFallbackTimer = setTimeout(() => {
        void forceQuitAfterRendererTimeout('后端已停止，等待窗口关闭超时')
      }, RENDERER_QUIT_FALLBACK_MS)
    }
    return { success: true }
  } catch (error) {
    logger.warn('受控退出未完成', error)
    cancelQuitRequest()
    return { success: false, error: error instanceof Error ? error.message : String(error) }
  }
})

ipcMain.handle('app-quit', async event => {
  if (!isApplicationWindowSender(event, mainWindow, { allowDevelopment: true })) return false
  if (getBackendOwnership() === 'owned' && !quitBackendStopped) return false
  await finishCoordinatedQuit()
  return true
})

// renderer 已响应关闭请求，但用户尚未批准退出；保留请求锁，暂停强制清理。
ipcMain.handle('app-wait-for-quit-confirmation', () => {
  if (
    !quitRequestInFlight ||
    activeQuitPreparation !== null ||
    coordinatedQuit ||
    forceQuitInProgress
  )
    return false
  clearQuitFallback()
  quitConfirmationPending = true
  return true
})

ipcMain.handle('app-prepare-quit', async event => {
  if (!isApplicationWindowSender(event, mainWindow, { allowDevelopment: true })) return null
  if (coordinatedQuit || forceQuitInProgress || quitBackendFlight) return null
  if (activeQuitPreparation !== null) return activeQuitPreparation
  const localOnly = offerProvenLocalWindowExit()
  if (localOnly) {
    await localOnly
    return null
  }
  clearQuitFallback()
  if (!quitPreviewConsent && desktopSession && !(await desktopSession.confirmAppQuit())) return null
  if (coordinatedQuit || forceQuitInProgress || quitBackendFlight) return null
  quitPreviewConsent = true
  observeScheduledWakeupQuit({ automatic: false })
  closeTelemetry ??= beginMainFeature('app_close_finished')
  clearQuitFallback()
  quitConfirmationPending = false
  quitRequestInFlight = true
  const token = ++quitPreparationSequence
  activeQuitPreparation = token
  quitPreparationExpired = false
  quitFallbackTimer = setTimeout(() => {
    quitFallbackTimer = null
    quitPreparationExpired = true
    logger.warn('退出前保存超时，撤销本次退出并等待页面保存完成')
    // 保存请求不能撤回，保留请求锁，避免重复退出重新启动强制清理计时。
    showMainWindow()
  }, RENDERER_QUIT_FALLBACK_MS)
  return token
})

ipcMain.handle('app-confirm-quit', (event, token: number) => {
  if (!isApplicationWindowSender(event, mainWindow, { allowDevelopment: true })) return false
  if (
    activeQuitPreparation === null ||
    token !== activeQuitPreparation ||
    quitPreparationExpired ||
    coordinatedQuit ||
    forceQuitInProgress
  )
    return false
  activeQuitPreparation = null
  clearQuitFallback()
  quitFallbackTimer = setTimeout(() => {
    void forceQuitAfterRendererTimeout('renderer 保存完成后关闭超时')
  }, RENDERER_QUIT_FALLBACK_MS)
  return true
})

// 页面尚未保存时，后端还未进入关闭流程，允许取消主进程发出的退出请求。
ipcMain.handle('app-cancel-quit', (event, token?: number) => {
  if (isApplicationWindowSender(event, mainWindow, { allowDevelopment: true }))
    cancelQuitRequest(token)
})

// 添加进程管理相关的 IPC 处理器
ipcMain.handle('get-related-processes', async () => {
  try {
    const { getRelatedProcesses } = await import('./utils/processManager.js')
    return await getRelatedProcesses()
  } catch {
    logger.error('获取进程信息失败')
    return []
  }
})

ipcMain.handle('kill-all-processes', async () => {
  try {
    await forceKillRelatedProcesses()
    return { success: true }
  } catch (error) {
    logger.error('强制清理进程失败')
    return { success: false, error: error instanceof Error ? error.message : String(error) }
  }
})

ipcMain.handle('window-is-maximized', () => {
  return mainWindow ? mainWindow.isMaximized() : false
})

ipcMain.handle('select-folder', async (_event, options = {}) => {
  if (!mainWindow) return null
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ['openDirectory'],
    title: options.title ?? '选择文件夹',
    defaultPath: options.defaultPath,
  })
  return result.canceled ? null : result.filePaths[0]
})

ipcMain.handle('select-file', async (_event, filters = [], options = {}) => {
  if (!mainWindow) return []
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ['openFile'],
    title: options.title ?? '选择文件',
    defaultPath: options.defaultPath,
    filters: filters.length > 0 ? filters : [{ name: '所有文件', extensions: ['*'] }],
  })
  return result.canceled ? [] : result.filePaths
})

// 保存文本内容到用户选择的位置（用于导出下载日志等小体积文本）
ipcMain.handle(
  'save-text-file',
  async (
    _event,
    defaultName: string,
    content: string,
    filters = [],
    dialogOptions: { dialogTitle?: string; buttonLabel?: string } = {}
  ) => {
    if (!mainWindow) return { success: false, error: '窗口未就绪' }
    const result = await dialog.showSaveDialog(mainWindow, {
      title: dialogOptions.dialogTitle ?? '导出日志',
      defaultPath: defaultName,
      filters: filters.length > 0 ? filters : [{ name: '所有文件', extensions: ['*'] }],
      ...(dialogOptions.buttonLabel ? { buttonLabel: dialogOptions.buttonLabel } : {}),
    })
    if (result.canceled || !result.filePath) {
      return { success: false, error: '用户取消' }
    }
    try {
      await fs.promises.writeFile(result.filePath, content, 'utf-8')
      return { success: true, filePath: result.filePath }
    } catch (error) {
      return { success: false, error: error instanceof Error ? error.message : String(error) }
    }
  }
)

// 在系统默认浏览器中打开URL
ipcMain.handle('open-url', async (_event, url: string) => {
  try {
    await shell.openExternal(url)
    return { success: true }
  } catch (error) {
    if (error instanceof Error) {
      logger.error(`打开链接失败: ${error.message}`)
      return { success: false, error: error.message }
    } else {
      logger.error(`未知错误: ${error}`)
      return { success: false, error: String(error) }
    }
  }
})

// 打开文件
// shell.openPath 失败时不 reject，而是 resolve 一条非空的错误信息（没有关联程序、
// 文件不存在都走这条），丢掉返回值的话调用方永远收不到失败。
ipcMain.handle('open-file', async (_event, filePath: string) => {
  try {
    const failure = await shell.openPath(filePath)
    if (failure) {
      logger.error(`打开文件失败: ${failure}`)
      return { success: false, error: failure }
    }
    return { success: true }
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error)
    logger.error(`打开文件失败: ${message}`)
    return { success: false, error: message }
  }
})

// 显示文件所在目录并选中文件
ipcMain.handle('show-item-in-folder', async (_event, filePath: string) => {
  try {
    shell.showItemInFolder(filePath)
  } catch (error) {
    logger.error(`显示文件所在目录失败: ${error}`)
    throw error
  }
})

// Runtime 上下文 - 初始化界面的运行模式与回退日志文件
ipcMain.handle('get-runtime-init-context', async () => resolveRuntimeInitContext())

// 关键文件检查 - 每次都重新检查exe文件是否存在
ipcMain.handle('check-critical-files', async () => {
  try {
    // Runtime 链路不再有 environment/python 这套目录，改问 Runtime doctor 要受管布局。
    return await checkCriticalFilesViaRuntime()
  } catch {
    logger.error('检查关键文件失败')
    return {
      pythonExists: false,
      pipExists: false,
      gitExists: false,
      mainPyExists: false,
    }
  }
})

// Python相关 - 已迁移到初始化服务
// 这些 IPC 处理器已在 initializationHandlers.ts 中实现

// 获取应用路径
ipcMain.handle('get-app-path', async (_event, name: Parameters<typeof app.getPath>[0]) => {
  try {
    return app.getPath(name)
  } catch {
    logger.error(`获取路径 ${name} 失败`)
    return ''
  }
})

// Git相关 - 已迁移到初始化服务
// 这些 IPC 处理器已在 initializationHandlers.ts 中实现

// Git 更新检查和仓库管理 - 已迁移到初始化服务
// 这些 IPC 处理器已在 initializationHandlers.ts 中实现

// 配置文件操作
ipcMain.handle('save-config', (event, patch, defaults) => {
  try {
    const appRoot = getAppRoot()
    const configDir = path.join(appRoot, 'config')
    const configPath = path.join(configDir, 'frontend_config.json')

    if (patch?.upgradeBackup) {
      const { enabled } = patch.upgradeBackup
      patch = {
        ...patch,
        upgradeBackup: {
          ...loadConfig().upgradeBackup,
          ...(typeof enabled === 'boolean' ? { enabled } : {}),
        },
      }
    }
    if (defaults?.upgradeBackup)
      defaults = { ...defaults, upgradeBackup: loadConfig().upgradeBackup ?? { enabled: true } }

    const config = patchConfigFile(configPath, patch, defaults) as AppConfig
    logger.info(`配置已保存到: ${configPath}`)

    desktopMascot.configChanged(patch)

    if (patch && typeof patch === 'object') {
      if ('desktopSessionMinimizeToTray' in patch) desktopSession?.refreshMinimizePreference()
      const themeChanged = [
        'themeMode',
        'themeColor',
        'appearanceId',
        'customBackgroundPath',
        'customSurfaceOpacity',
      ].some(key => key in patch)
      const cursorSizeChanged = 'cursorSizePx' in patch
      if (themeChanged || cursorSizeChanged) {
        for (const window of BrowserWindow.getAllWindows()) {
          if (window.isDestroyed()) continue
          window.webContents.send('theme-config-changed', {
            ...(themeChanged
              ? {
                  themeMode: config.themeMode,
                  themeColor: config.themeColor,
                  appearanceId: config.appearanceId ?? null,
                  customBackgroundPath: config.customBackgroundPath ?? '',
                  customBackgroundUpdated:
                    'customBackgroundPath' in patch && window.webContents.id !== event.sender.id,
                  customSurfaceOpacityUpdated:
                    'customSurfaceOpacity' in patch && window.webContents.id !== event.sender.id,
                  customSurfaceOpacity: config.customSurfaceOpacity ?? 1,
                }
              : {}),
            ...(cursorSizeChanged ? { cursorSizePx: config.cursorSizePx ?? null } : {}),
          })
        }
      }
    }

    // 如果是UI配置更新，需要更新托盘状态
    if (patch && typeof patch === 'object' && 'UI' in patch && config.UI) {
      updateTrayVisibility(config)
      if (Array.isArray(config.UI.TrayItems) && config.UI.TrayItems.length) {
        rebuildTrayMenu(config.UI.TrayItems)
      }
    }
  } catch (error) {
    logger.error('保存配置文件失败')
    throw error
  }
})

// 新增：实时更新托盘状态的IPC处理器
ipcMain.handle('update-tray-settings', async (_event, uiSettings) => {
  try {
    // 先更新配置文件
    const currentConfig = loadConfig()
    currentConfig.UI = { ...currentConfig.UI, ...uiSettings }
    saveConfig(currentConfig)

    // 立即更新托盘状态
    updateTrayVisibility(currentConfig)

    logger.info('托盘设置已更新')
    return true
  } catch (error) {
    logger.error('更新托盘设置失败')
    throw error
  }
})

// 更新托盘自定义菜单项
ipcMain.handle('update-tray-config', async (_event, trayItems: TrayItem[]) => {
  const telemetryContext = analyticsService.getContext()
  const startedAt = performance.now()
  let saved = false
  try {
    const currentConfig = loadConfig()
    currentConfig.UI = { ...currentConfig.UI, TrayItems: normalizeTrayItems(trayItems) }
    saved = saveConfig(currentConfig)
    if (!saved) return false

    // 原地刷新菜单，保留已隐藏窗口的恢复入口。
    try {
      updateTrayVisibility(currentConfig)
      rebuildTrayMenu(currentConfig.UI.TrayItems ?? DEFAULT_TRAY_ITEMS)
    } catch (refreshError) {
      logger.error('刷新托盘菜单失败', refreshError)
    }

    logger.info('托盘菜单项已更新')
    return true
  } catch (error) {
    logger.error('更新托盘菜单项失败')
    throw error
  } finally {
    analyticsService.recordMainEvent(telemetryContext, {
      name: 'config_write_finished',
      props: {
        owner_kind: 'settings',
        section_kind: 'ui',
        script_type: 'none',
        outcome: saved ? 'success' : 'failure',
        duration_bucket: analyticsDuration(performance.now() - startedAt),
      },
    })
  }
})

// 新增：同步后端配置的IPC处理器
ipcMain.handle('sync-backend-config', async (event, backendSettings) => {
  try {
    if (isAnalyticsSender(event) && backendSettings.Function) {
      syncAnalyticsPreference(backendSettings.Function.IfEnableTelemetry)
    }
    const currentConfig = loadConfig()

    // 同步UI配置
    if (backendSettings.UI) {
      currentConfig.UI = { ...currentConfig.UI, ...backendSettings.UI }
    }

    // 同步Start配置
    if (backendSettings.Start) {
      currentConfig.Start = { ...currentConfig.Start, ...backendSettings.Start }
    }

    // 同步Update配置
    if (backendSettings.Update) {
      currentConfig.Update = { ...currentConfig.Update, ...backendSettings.Update }
    }

    // 同步遥测开关，供渲染进程在 Sentry 初始化前读取
    if (backendSettings.Function) {
      currentConfig.Function = { ...currentConfig.Function, ...backendSettings.Function }
    }

    // 保存到前端配置文件
    saveConfig(currentConfig)
    setMainTelemetryEnabled(currentConfig.Function?.IfEnableTelemetry !== false)

    // 更新托盘状态
    updateTrayVisibility(currentConfig)

    logger.info('后端配置已同步')
    return true
  } catch (error) {
    logger.error('同步后端配置失败')
    throw error
  }
})

ipcMain.handle('load-config', async (_event, strict?: boolean) => {
  try {
    const appRoot = getAppRoot()
    const configPath = path.join(appRoot, 'config', 'frontend_config.json')

    if (fs.existsSync(configPath)) {
      const config = fs.readFileSync(configPath, 'utf8')
      logger.info(`从文件加载配置: ${configPath}`)
      return JSON.parse(config)
    }

    return null
  } catch (error) {
    logger.error('加载配置文件失败')
    if (strict === true) throw error
    return null
  }
})

ipcMain.handle('reset-config', async () => {
  try {
    const appRoot = getAppRoot()
    const configPath = path.join(appRoot, 'config', 'frontend_config.json')

    if (fs.existsSync(configPath)) {
      fs.unlinkSync(configPath)
      logger.info(`配置文件已删除: ${configPath}`)
    }
  } catch (error) {
    logger.error('重置配置文件失败')
    throw error
  }
})

// 应用初始化版本管理（保存前端版本号，版本号不一致时需要重新初始化）
ipcMain.handle('get-initialized-version', async () => {
  try {
    const config = loadConfig()
    return config.initializedVersion ?? null
  } catch (error) {
    logger.error('读取初始化版本失败', error)
    return null
  }
})

ipcMain.handle('set-initialized-version', async (_event, version: string) => {
  try {
    if (resolveRuntimeLaunchModeDetail().mode === 'managed') {
      if (!getBackendService().getStatus().isRunning) return false
      version = app.getVersion()
    }
    const config = loadConfig()
    if (config.initializedVersion === version) return true
    config.initializedVersion = version
    if (!saveConfig(config)) return false
    logger.info(`初始化版本已保存: ${version}`)
    return true
  } catch (error) {
    logger.error('保存初始化版本失败', error)
    return false
  }
})

// 只读运行模式供后端更新和诊断页面使用。
ipcMain.handle('get-runtime-launch-mode', () => resolveRuntimeLaunchModeDetail())

// 应用生命周期
// Windows 上部分环境（安全软件等）会让沙箱渲染进程起不来（launch-failed, exitCode=18），
// 窗口白屏打不开，所以 Windows 仍全局禁用沙箱；Linux 不能加这个开关，见 #1989。
if (process.platform === 'win32') {
  app.commandLine.appendSwitch('no-sandbox')
}

app.on('second-instance', (_event, argv) => {
  if (keepAwakeForScheduledWakeup(argv)) return
  if (mainWindow) {
    showMainWindow()
  }
})

// GPU 进程崩溃同样会让窗口变黑，此前同样不会在日志里留下任何痕迹。
app.on('child-process-gone', (_event, details) => {
  if (details.reason === 'clean-exit') return
  logger.error(
    `子进程异常退出: type=${details.type}, reason=${details.reason}, exitCode=${details.exitCode}`
  )
})

app.on('will-quit', () => {
  finishScheduledWakeupQuit({ restart: relaunchAfterQuit })
  disposeAnalytics()
  desktopMascot.dispose()
  globalShortcut.unregisterAll()
})

app.on('before-quit', event => {
  if (mainRendererRecovery?.isSessionEnding()) return
  if (canElectronExitImmediately({ coordinatedQuit, forceQuitInProgress, quitRequestInFlight })) {
    return
  }
  event.preventDefault()
  if (forceQuitInProgress) {
    logger.warn('强制清理仍在进行，暂不允许 Electron 提前退出')
    return
  }
  requestRendererClose('Electron before-quit')
})

if (process.platform === 'win32') {
  // Chromium 的 DirectComposition 会覆盖嵌在同一 HWND 内的 RDP ActiveX 画面。
  app.commandLine.appendSwitch('disable-direct-composition')
}

app.whenReady().then(async () => {
  // 在 Electron 就绪后启动桌面运行能力、注册各业务 IPC 与更新服务，并创建应用窗口。
  desktopSession = registerDesktopSession(
    () => mainWindow,
    mainWindowIcon,
    () => loadConfig().language,
    () => {
      const config = loadConfig()
      return {
        minimizeToTray: config.desktopSessionMinimizeToTray,
        resolution: config.desktopSessionResolution,
      }
    },
    {
      refresh(ensureVisible = false) {
        try {
          const config = loadConfig()
          if (ensureVisible && !createTray()) return false
          updateTrayVisibility(config)
          if (!tray || tray.isDestroyed()) return false
          rebuildTrayMenu(config.UI.TrayItems ?? DEFAULT_TRAY_ITEMS)
          return true
        } catch (error) {
          logger.error('刷新桌面分身托盘入口失败', error)
          return false
        }
      },
    }
  )
  keepAwakeForScheduledWakeup(process.argv)
  recordDesktopStartup('Electron 就绪')
  const startupConfig = loadConfig()
  // 只有安装版的安装目录能承接正式升级；源码启动与安装版切开发后端都关闭桌面更新。
  const desktopUpdateTarget = resolveDesktopUpdateTarget()
  const desktopUpdatesEnabled = process.platform !== 'darwin' && desktopUpdateTarget === 'install'
  const updateRoot = path.dirname(app.getPath('exe'))
  refreshAnalyticsPreference()
  setupStartupHardware(startupProbeConfig, () => analyticsService.getContext())
  if (getBackendOwnership() === 'owned') {
    getBackendService().setAutomaticExitObserver(finishAutomaticApplicationExit)
  }
  void startDesktopStartup(
    {
      version: app.getVersion(),
      initializedVersion:
        typeof startupConfig.initializedVersion === 'string'
          ? startupConfig.initializedVersion
          : undefined,
      autoUpdate: startupConfig.Update.IfAutoUpdate,
    },
    () => {
      // 确认可能早于窗口加载结束，页面就绪后也不能再次藏到托盘。
      startupPlanRequested = true
      showMainWindow()
    }
  ).then(result => {
    if (result.success && desktopUpdatesEnabled) void recoverUpdateMaterials(updateRoot)
    if (!result.success) {
      const attempt = localStartupAttempt()
      attempt?.logResult(
        'desktop',
        result.code === 'OPERATION_CANCELLED' ? 'cancelled' : 'failure',
        result.code?.match(/^[A-Z_]{1,64}$/) ? result.code : 'unknown'
      )
      attempt?.stop()
      logger.warn(`桌面启动未完成: ${result.error ?? result.code}`)
    }
  })
  const handlersStartedAt = performance.now()
  registerAnalyticsHandlers(() => mainWindow)
  registerFluxdownInstallHandlers(() => mainWindow, getLocalApiEndpoint)
  registerUpgradeBackupHandlers(
    () => mainWindow,
    getLocalApiEndpoint,
    () => resolveUpgradeBackupVersion(resolveRuntimeLaunchModeDetail().mode) !== undefined
  )
  registerAppUpdateHandlers({
    installRoot: updateRoot,
    updatesEnabled: desktopUpdatesEnabled,
    updateTarget: desktopUpdateTarget,
    window: () => mainWindow,
    backendUrl: getLocalApiEndpoint,
    backend: getBackendService,
    ownsBackend: () =>
      /* 向更新服务报告当前应用是否拥有后端进程，以限制需要停机的更新操作。 */ getBackendOwnership() ===
      'owned',
    quit: finishCoordinatedQuit,
  })
  analyticsService.recordAppStarted({
    launch_kind: isScheduledWakeup ? 'scheduled_wakeup' : isAutoStart ? 'auto_start' : 'manual',
    runtime_mode:
      getBackendOwnership() === 'owned' ? resolveRuntimeLaunchModeDetail().mode : 'unknown',
    release_channel: app.getVersion().includes('-beta.') ? 'beta' : 'stable',
  })
  logger.info(`应用版本: ${app.getVersion()}`)
  logger.info(`Electron版本: ${process.versions.electron}`)
  logger.info(`Node版本: ${process.versions.node}`)
  logger.info(`平台: ${process.platform}`)

  // 注册文件操作处理器（在窗口创建之前注册）
  registerFileHandlers()
  logger.info('文件操作处理器已注册')

  registerAppearanceHandlers({ onChanged: desktopMascot.sync })
  registerMascotHandlers(desktopMascot.sync)
  desktopMascot.mount()
  logger.info('外观包处理器已注册')

  registerMysteryHandlers()

  registerStopAllTasksShortcut()

  // 检查管理员权限
  if (!isRunningAsAdmin()) {
    logger.warn('应用未以管理员权限运行')
    // 在生产环境中，可以选择是否强制要求管理员权限
    // 这里先创建窗口，让用户选择是否重新启动
  } else {
    logger.info('应用以管理员权限运行')
  }

  powerMonitor.on('resume', () => {
    prepareSystemResumeRecovery()
    logger.info('主进程检测到系统恢复，通知 renderer 检查后端连接')
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('system-resumed')
    }
  })

  recordDesktopStartup('就绪后处理器与桌面能力注册', handlersStartedAt)
  createWindow()
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    if (canElectronExitImmediately({ coordinatedQuit, forceQuitInProgress, quitRequestInFlight })) {
      app.quit()
    } else if (!forceQuitInProgress && !quitRequestInFlight) {
      void forceQuitAfterRendererTimeout('所有 renderer 窗口意外关闭')
    }
  }
})

app.on('activate', () => {
  if (coordinatedQuit || forceQuitInProgress || quitRequestInFlight) return
  if (mainWindow === null) createWindow()
  else if (process.platform === 'darwin' && (!mainWindow.isVisible() || mainWindow.isMinimized()))
    showMainWindow()
})
