import { contextBridge, ipcRenderer, type IpcRendererEvent } from 'electron'

import type { RendererAnalyticsEvent } from '../src/core/telemetry/analyticsTypes'
import type { FrontendCloseRequest } from '../src/core/lifecycle/appLifecycle'
import type { AppearanceCategory } from '../src/core/types/mascotPack'
import type {
  DesktopMascotColors,
  DesktopMascotIdleMessage,
  DesktopMascotMenuLabels,
  DesktopMascotMenuResult,
  DesktopMascotSelection,
  DesktopMascotTaskAction,
  DesktopMascotTaskMenu,
} from '../src/core/types/desktopMascot'

const electronAPI = {
  analytics: {
    getContext: () => ipcRenderer.invoke('analytics:context'),
    beginInitialization: () => ipcRenderer.invoke('analytics:initialization-begin'),
    finishInitialization: (
      context: number | null,
      attempt: number | null,
      event: RendererAnalyticsEvent
    ) => ipcRenderer.send('analytics:initialization-finish', context, attempt, event),
    trackEvent: (context: number, event: RendererAnalyticsEvent) =>
      ipcRenderer.send('analytics:event', context, event),
  },
  isMacOS: process.platform === 'darwin',
  installFluxdown: (mirror: string) => ipcRenderer.invoke('fluxdown:install', mirror),
  openDevTools: () => ipcRenderer.invoke('open-dev-tools'),
  verifyMysteryAccessCode: (accessCode: string, context: unknown) =>
    ipcRenderer.invoke('mystery:verify', accessCode, context),
  selectFolder: (options?: { title?: string; defaultPath?: string }) =>
    ipcRenderer.invoke('select-folder', options),
  selectFile: (filters?: unknown[], options?: { title?: string; defaultPath?: string }) =>
    ipcRenderer.invoke('select-file', filters, options),
  saveTextFile: (
    defaultName: string,
    content: string,
    filters?: unknown[],
    dialogOptions?: { dialogTitle?: string; buttonLabel?: string }
  ) => ipcRenderer.invoke('save-text-file', defaultName, content, filters, dialogOptions),
  openUrl: (url: string) => ipcRenderer.invoke('open-url', url),

  // 窗口控制
  windowMinimize: () => ipcRenderer.invoke('window-minimize'),
  windowMaximize: () => ipcRenderer.invoke('window-maximize'),
  windowClose: () => ipcRenderer.invoke('window-close'),
  windowHideToTray: () => ipcRenderer.invoke('window-hide-to-tray'),
  notifyRendererReady: () => ipcRenderer.send('renderer-ready'),
  notifyNativeCloseHandlerReady: () => ipcRenderer.send('native-window-close-handler-ready'),
  windowIsMaximized: () => ipcRenderer.invoke('window-is-maximized'),
  onWindowMaximizedChange: (callback: (maximized: boolean) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, maximized: boolean) => callback(maximized)
    ipcRenderer.on('window-maximized-changed', listener)
    return () => ipcRenderer.removeListener('window-maximized-changed', listener)
  },
  windowFocus: () => ipcRenderer.invoke('window-focus'),
  onNativeWindowCloseRequested: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('native-window-close-requested', listener)
    return () => ipcRenderer.removeListener('native-window-close-requested', listener)
  },
  setDesktopMascotReady: (
    ready: boolean,
    labels?: DesktopMascotMenuLabels,
    colors?: DesktopMascotColors
  ) => ipcRenderer.invoke('desktop-mascot:ready', ready, labels, colors),
  setDesktopMascotActivity: (working: boolean, animate: boolean) =>
    ipcRenderer.invoke('desktop-mascot:activity', working, animate),
  setDesktopMascotIdleMessage: (message: DesktopMascotIdleMessage) =>
    ipcRenderer.invoke('desktop-mascot:idle-message', message),
  showDesktopMascotNotice: (
    text: string,
    reaction?: 'success' | 'failure' | 'stopped',
    key?: string
  ) => ipcRenderer.invoke('desktop-mascot:notice', text, reaction, key),
  onDesktopMascotError: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('desktop-mascot:error', listener)
    return () => ipcRenderer.removeListener('desktop-mascot:error', listener)
  },
  onDesktopMascotRefreshIdleMessage: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('desktop-mascot:refresh-idle-message', listener)
    return () => ipcRenderer.removeListener('desktop-mascot:refresh-idle-message', listener)
  },
  onDesktopMascotTaskMenuRequest: (callback: (requestId: number) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, requestId: number) => callback(requestId)
    ipcRenderer.on('desktop-mascot:task-menu-request', listener)
    return () => ipcRenderer.removeListener('desktop-mascot:task-menu-request', listener)
  },
  setDesktopMascotTaskMenu: (requestId: number, menu: DesktopMascotTaskMenu) =>
    ipcRenderer.invoke('desktop-mascot:task-menu', requestId, menu),
  onDesktopMascotTaskMenuClosed: (callback: (requestId: number) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, requestId: number) => callback(requestId)
    ipcRenderer.on('desktop-mascot:task-menu-closed', listener)
    return () => ipcRenderer.removeListener('desktop-mascot:task-menu-closed', listener)
  },
  onDesktopMascotTaskAction: (
    callback: (action: DesktopMascotTaskAction, requestId: number) => void
  ) => {
    const listener = (
      _event: Electron.IpcRendererEvent,
      action: DesktopMascotTaskAction,
      requestId: number
    ) => callback(action, requestId)
    ipcRenderer.on('desktop-mascot:task-action', listener)
    return () => ipcRenderer.removeListener('desktop-mascot:task-action', listener)
  },
  setDesktopMascotTaskActionResult: (requestId: number, result: DesktopMascotMenuResult) =>
    ipcRenderer.invoke('desktop-mascot:task-action-result', requestId, result),
  // 电源操作倒计时警示：主进程负责把窗口拉到最前并临时置顶
  powerWarningStart: () => ipcRenderer.invoke('power-warning:start'),
  powerWarningEnd: () => ipcRenderer.invoke('power-warning:end'),
  appQuit: () => ipcRenderer.invoke('app-quit'),
  appStopBackendForQuit: () => ipcRenderer.invoke('app-stop-backend-for-quit'),
  onWaitingForBackup: (callback: (waiting: boolean) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, waiting: boolean) => callback(waiting)
    ipcRenderer.on('app-waiting-for-backup', listener)
    return () => ipcRenderer.removeListener('app-waiting-for-backup', listener)
  },
  appObserveBackendClose: (request?: FrontendCloseRequest) =>
    ipcRenderer.send('app-backend-close-observed', request),
  appWaitForQuitConfirmation: () => ipcRenderer.invoke('app-wait-for-quit-confirmation'),
  appPrepareQuit: () => ipcRenderer.invoke('app-prepare-quit'),
  appConfirmQuit: (token: number) => ipcRenderer.invoke('app-confirm-quit', token),
  appCancelQuit: (token?: number) => ipcRenderer.invoke('app-cancel-quit', token),
  appRestart: () => ipcRenderer.invoke('app-restart'),
  appRestartOnQuit: () => ipcRenderer.invoke('app-restart-on-quit'),

  // 系统休眠恢复与主进程关闭请求（生命周期协调器消费）
  onSystemResume: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('system-resumed', listener)
    return () => ipcRenderer.removeListener('system-resumed', listener)
  },
  onAppCloseRequested: (callback: (confirmRunningTasks: boolean) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, confirmRunningTasks: boolean) =>
      callback(confirmRunningTasks)
    ipcRenderer.on('app-close-requested', listener)
    return () => ipcRenderer.removeListener('app-close-requested', listener)
  },

  // 窗口可见性/后台状态
  getWindowActivity: () => ipcRenderer.invoke('get-window-activity'),
  onWindowActivityChange: (callback: (activity: 'visible' | 'background') => void) => {
    const listener = (_event: Electron.IpcRendererEvent, activity: unknown) => {
      if (activity === 'visible' || activity === 'background') {
        callback(activity)
      }
    }

    ipcRenderer.on('window-activity-changed', listener)
    return () => ipcRenderer.removeListener('window-activity-changed', listener)
  },

  // 进程管理
  getRelatedProcesses: () => ipcRenderer.invoke('get-related-processes'),
  killAllProcesses: () => ipcRenderer.invoke('kill-all-processes'),

  // 初始化相关API
  checkCriticalFiles: () => ipcRenderer.invoke('check-critical-files'),

  waitDesktopStartup: () => ipcRenderer.invoke('desktop-startup-wait'),
  desktopStartupStatus: () => ipcRenderer.invoke('desktop-startup-status'),
  respondStartupPlan: (id: string, accepted: boolean) =>
    ipcRenderer.invoke('desktop-startup-confirm', id, accepted),
  cancelDesktopStartup: () => ipcRenderer.invoke('desktop-startup-cancel'),

  // 后端管理
  startBackend: () => ipcRenderer.invoke('backend-start'),
  stopBackend: () => ipcRenderer.invoke('backend-stop'),

  // 配置文件操作
  saveConfig: (config: unknown, defaults?: unknown) =>
    ipcRenderer.invoke('save-config', config, defaults),
  loadConfig: (strict?: boolean) =>
    strict === true ? ipcRenderer.invoke('load-config', true) : ipcRenderer.invoke('load-config'),
  resetConfig: () => ipcRenderer.invoke('reset-config'),

  // 应用初始化版本（保存前端版本号用于比对）
  getInitializedVersion: () => ipcRenderer.invoke('get-initialized-version'),
  setInitializedVersion: (version: string) =>
    ipcRenderer.invoke('set-initialized-version', version),

  // Runtime 当前生效模式与来源（只读）
  getRuntimeLaunchMode: () => ipcRenderer.invoke('get-runtime-launch-mode'),

  // 托盘设置实时更新
  updateTraySettings: (uiSettings: unknown) =>
    ipcRenderer.invoke('update-tray-settings', uiSettings),

  // 托盘自定义菜单项
  updateTrayConfig: (trayItems: unknown) => ipcRenderer.invoke('update-tray-config', trayItems),

  // 托盘动作请求（由渲染进程统一处理：启动任务 / 退出）
  onTrayActionRequest: (
    callback: (request: { action: 'quit' | 'startTask'; taskId?: string; label?: string }) => void
  ) => {
    const listener = (
      _event: Electron.IpcRendererEvent,
      request: {
        action: 'quit' | 'startTask'
        taskId?: string
        label?: string
      }
    ) => {
      callback(request)
    }

    ipcRenderer.on('tray-action-request', listener)
    return () => ipcRenderer.removeListener('tray-action-request', listener)
  },

  // 同步后端配置
  syncBackendConfig: (backendSettings: unknown) =>
    ipcRenderer.invoke('sync-backend-config', backendSettings),

  // 日志文件操作
  exportLogs: (dialogLabels?: { title: string; zipFilterName: string }) =>
    ipcRenderer.invoke('log:export', dialogLabels),
  specialtyIssueReportOptions: () => ipcRenderer.invoke('specialty:issueReportOptions'),
  exportSpecialtyIssueReport: (
    target: string | { configType: string },
    dialogLabels?: { title: string; zipFilterName: string }
  ) => ipcRenderer.invoke('specialty:exportIssueReport', target, dialogLabels),
  exportDataBackup: () => ipcRenderer.invoke('data:backup'),
  getUpgradeBackupDirectory: () => ipcRenderer.invoke('upgrade-backup:directory'),
  chooseUpgradeBackupDirectory: (reset: boolean) =>
    ipcRenderer.invoke('upgrade-backup:choose-directory', reset),
  confirmUpgradeBackupDirectory: (id: string) =>
    ipcRenderer.invoke('upgrade-backup:confirm-directory', id),
  cancelUpgradeBackupDirectory: (id: string) =>
    ipcRenderer.invoke('upgrade-backup:cancel-directory', id),
  // 传 fromOffset 时只读该字节偏移之后的新增部分，返回 { content, size, reset }
  getLogs: (lines?: number, fileName?: string, fromOffset?: number) =>
    ipcRenderer.invoke('log:getContent', lines, fileName, fromOffset),
  openLogWindow: (file?: 'app' | 'frontend') => ipcRenderer.invoke('log:openWindow', file),

  // 日志窗已经开着时主进程不会重新载入，改由主进程推送要看的那一份
  onLogSelectFile: (callback: (file: 'app' | 'frontend') => void) => {
    ipcRenderer.on('log:selectFile', (_, file) => callback(file))
  },
  removeLogSelectFileListener: () => {
    ipcRenderer.removeAllListeners('log:selectFile')
  },

  // 获取模块化日志器（使用 electron-log）
  getLogger: (moduleName: string) => ({
    debug: (...args: unknown[]) => ipcRenderer.invoke('log:write', 'debug', moduleName, ...args),
    info: (...args: unknown[]) => ipcRenderer.invoke('log:write', 'info', moduleName, ...args),
    warn: (...args: unknown[]) => ipcRenderer.invoke('log:write', 'warn', moduleName, ...args),
    error: (...args: unknown[]) => ipcRenderer.invoke('log:write', 'error', moduleName, ...args),
  }),

  // 文件系统操作
  openFile: (filePath: string) => ipcRenderer.invoke('open-file', filePath),
  showItemInFolder: (filePath: string) => ipcRenderer.invoke('show-item-in-folder', filePath),
  readFileBase64: (filePath: string, maxBytes?: number) =>
    ipcRenderer.invoke('read-file-base64', filePath, maxBytes),
  fileExists: (filePath: string) => ipcRenderer.invoke('file-exists', filePath),

  checkGeneralLocalLogFile: (target: string) =>
    ipcRenderer.invoke('check-general-local-log-file', target),
  getAppPath: (name: string) => ipcRenderer.invoke('get-app-path', name),

  // 自定义外观包：主进程完成 ZIP 校验后只返回已声明素材的 data URL。
  listAppearances: () => ipcRenderer.invoke('appearance:list'),
  listMascots: () => ipcRenderer.invoke('mascot:list'),
  importMascot: (zipPath: string, replace = false) =>
    ipcRenderer.invoke('mascot:import', zipPath, replace),
  removeMascot: (id: string) => ipcRenderer.invoke('mascot:remove', id),
  onMascotChanged: (callback: (selection?: DesktopMascotSelection) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, selection?: DesktopMascotSelection) =>
      callback(selection)
    ipcRenderer.on('mascot-changed', listener)
    return () => ipcRenderer.removeListener('mascot-changed', listener)
  },
  getAppearance: (id: string) => ipcRenderer.invoke('appearance:get', id),
  importAppearance: (zipPath: string, replace = false) =>
    ipcRenderer.invoke('appearance:import', zipPath, replace),
  removeAppearance: (id: string) => ipcRenderer.invoke('appearance:remove', id),
  clearInvalidAppearance: (expectedId: string) =>
    ipcRenderer.invoke('appearance:clear-invalid', expectedId),
  // 在线外观：下载、校验与安装都在主进程完成，渲染进程只拿 token。
  listOnlineAppearances: (
    query?: { page?: number; pageSize?: number; keyword?: string },
    category?: AppearanceCategory
  ) => ipcRenderer.invoke('appearance:online-list', query, category),
  getOnlineAppearance: (fileKey: string, category?: AppearanceCategory) =>
    ipcRenderer.invoke('appearance:online-detail', fileKey, category),
  prepareOnlineAppearance: (fileKey: string, versionNo: number, category?: AppearanceCategory) =>
    ipcRenderer.invoke('appearance:online-prepare', fileKey, versionNo, category),
  installOnlineAppearance: (token: string, replace = false, category?: AppearanceCategory) =>
    ipcRenderer.invoke('appearance:online-install', token, replace, category),
  discardOnlineAppearance: (token: string, category?: AppearanceCategory) =>
    ipcRenderer.invoke('appearance:online-discard', token, category),
  getOnlineAppearanceCover: (fileKey: string, versionNo?: number, category?: AppearanceCategory) =>
    ipcRenderer.invoke('appearance:online-cover', fileKey, versionNo, category),
  inspectLocalAppearance: (zipPath: string, category?: AppearanceCategory) =>
    ipcRenderer.invoke('appearance:inspect-local', zipPath, category),
  inspectAppearanceCover: (imagePath: string) =>
    ipcRenderer.invoke('appearance:inspect-cover', imagePath),
  onOnlineAppearancePrepareProgress: (callback: (progress: unknown) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, progress: unknown) => callback(progress)
    ipcRenderer.on('appearance:online-prepare-progress', listener)
    return () => ipcRenderer.removeListener('appearance:online-prepare-progress', listener)
  },
  onAppearanceChanged: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('appearance-changed', listener)
    return () => ipcRenderer.removeListener('appearance-changed', listener)
  },
  onThemeConfigChanged: (callback: (config: unknown) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, config: unknown) => callback(config)
    ipcRenderer.on('theme-config-changed', listener)
    return () => ipcRenderer.removeListener('theme-config-changed', listener)
  },

  // ==================== 初始化 API ====================

  // 单步初始化API
  // rebuild 对应界面「重建环境」按钮，只在 Runtime 链路下有意义（走 repair / dependencies rebuild）
  installPython: (rebuild?: boolean) => ipcRenderer.invoke('install-python', rebuild),
  pullRepository: (rebuild?: boolean) => ipcRenderer.invoke('pull-repository', rebuild),
  installDependencies: (rebuild?: boolean) => ipcRenderer.invoke('install-dependencies', rebuild),
  getRuntimeInitContext: () => ipcRenderer.invoke('get-runtime-init-context'),
  appUpdateCheck: (input: import('./services/appUpdateTypes').AppUpdateSettings) =>
    /* 将应用版本检查请求交给主进程，渲染进程只接收查询结果。 */ ipcRenderer.invoke(
      'app-update:check',
      input
    ),
  appUpdateStatus: () =>
    /* 向主进程读取当前应用更新快照，用于恢复界面状态。 */ ipcRenderer.invoke('app-update:status'),
  pluginBatchStatus: () => ipcRenderer.invoke('plugin-batch:status'),
  pluginBatchPreview: (
    selection: import('./services/runtime/pluginConflictReport').PluginBatchSelection,
    operationId?: string
  ) => ipcRenderer.invoke('plugin-batch:preview', selection, operationId),
  pluginBatchConfirm: (
    operationId: string,
    lockSha256: string,
    policy: 'wait' | 'stop',
    planDigest?: string
  ) => ipcRenderer.invoke('plugin-batch:confirm', operationId, lockSha256, policy, planDigest),
  pluginBatchCancel: (operationId?: string) =>
    ipcRenderer.invoke('plugin-batch:cancel', operationId),
  onPluginBatch: (
    callback: (state: import('./services/runtime/pluginConflictReport').PluginBatchSnapshot) => void
  ) => {
    const listener = (
      _event: IpcRendererEvent,
      state: import('./services/runtime/pluginConflictReport').PluginBatchSnapshot
    ) => callback(state)
    ipcRenderer.on('plugin-batch:event', listener)
    return () => ipcRenderer.removeListener('plugin-batch:event', listener)
  },
  pluginPreviewOpen: (
    target: import('./services/runtime/pluginConflictReport').PluginPreviewTarget
  ) => ipcRenderer.invoke('plugin-preview:open', target),
  pluginPreviewSolve: (operationId: string, uninstalls?: readonly string[]) =>
    ipcRenderer.invoke('plugin-preview:solve', operationId, uninstalls),
  pluginPreviewCancel: () => ipcRenderer.invoke('plugin-preview:cancel'),
  appUpdateCancelPreview: (operationId: string) =>
    ipcRenderer.invoke('app-update:cancel-preview', operationId),
  appUpdateRecalculate: (operationId: string) =>
    ipcRenderer.invoke('app-update:recalculate', operationId),
  appUpdateStart: (
    version: string,
    input: import('./services/appUpdateTypes').AppUpdateSettings,
    downloader?: 'builtin' | 'fluxdown'
  ) =>
    /* 将目标版本、来源设置和可选下载渠道交给主进程启动下载。 */ ipcRenderer.invoke(
      'app-update:start',
      version,
      input,
      downloader
    ),
  appUpdateConfirm: (
    operationId: string,
    policy: import('./services/appUpdateTypes').UpgradePolicy
  ) => ipcRenderer.invoke('app-update:confirm', operationId, policy),
  appUpdateCancel: () =>
    /* 请求主进程取消当前应用更新下载并等待收尾。 */ ipcRenderer.invoke('app-update:cancel'),
  appUpdateSwitch: () =>
    /* 请求主进程将当前 GitHub 更新下载切换到 CNB。 */ ipcRenderer.invoke('app-update:switch'),
  appUpdateInstall: () =>
    /* 请求主进程校验并安装已经完成准备的应用更新包。 */ ipcRenderer.invoke('app-update:install'),
  onAppUpdate: (callback: (event: import('./services/appUpdateTypes').AppUpdateEvent) => void) => {
    // 订阅应用更新事件，并返回取消订阅函数供页面生命周期清理。
    const listener = (
      _event: Electron.IpcRendererEvent,
      event: import('./services/appUpdateTypes').AppUpdateEvent
    ) => /* 移除 Electron 原始事件参数，仅将约定的更新事件交给页面回调。 */ callback(event)
    ipcRenderer.on('app-update:event', listener)
    return () =>
      /* 解除当前回调对应的应用更新事件监听，避免页面卸载后重复处理。 */ ipcRenderer.removeListener(
        'app-update:event',
        listener
      )
  },
  checkRuntimeBinaryUpdate: () => ipcRenderer.invoke('check-runtime-binary-update'),
  updateRuntimeBinary: () => ipcRenderer.invoke('update-runtime-binary'),
  onRuntimeBinaryProgress: (callback: (progress: unknown) => void) => {
    ipcRenderer.on('runtime-binary-progress', (_, progress) => callback(progress))
  },
  removeRuntimeBinaryProgressListener: () => {
    ipcRenderer.removeAllListeners('runtime-binary-progress')
  },

  // API 端点获取
  getApiEndpoint: (key: string) => ipcRenderer.invoke('get-api-endpoint', key),
  localRdp: ((action, ...input) =>
    ipcRenderer.invoke(
      'local-rdp:invoke',
      action,
      input[0]
    )) as import('./services/localRdpProtocol').LocalRdpInvoke,
  onLocalRdpComponentProgress: (
    callback: (progress: import('./services/localRdpProtocol').LocalRdpComponentProgress) => void
  ) => {
    const listener = (
      _event: Electron.IpcRendererEvent,
      progress: import('./services/localRdpProtocol').LocalRdpComponentProgress
    ) => callback(progress)
    ipcRenderer.on('local-rdp:component-progress', listener)
    return () => ipcRenderer.removeListener('local-rdp:component-progress', listener)
  },
  onLocalRdpComponentStatus: (
    callback: (status: import('./services/localRdpProtocol').LocalRdpComponentResult) => void
  ) => {
    const listener = (
      _event: Electron.IpcRendererEvent,
      status: import('./services/localRdpProtocol').LocalRdpComponentResult
    ) => callback(status)
    ipcRenderer.on('local-rdp:component-status', listener)
    return () => ipcRenderer.removeListener('local-rdp:component-status', listener)
  },
  localRdpWaitIdle: () => ipcRenderer.invoke('local-rdp:wait-idle'),
  localRdpOpenForTask: (channelId: string, options?: { silent?: boolean }) =>
    ipcRenderer.invoke('local-rdp:open-for-task', channelId, options),
  desktopSessionSupported: () => ipcRenderer.invoke('desktop-session:supported'),
  desktopReadRdpStatus: () => ipcRenderer.invoke('desktop-session:rdp-status'),
  desktopSessionOpen: (input: import('./services/desktopSessionProtocol').DesktopSessionRequest) =>
    ipcRenderer.invoke('desktop-session:open', input),
  desktopSessionAttachForTask: (options?: { silent?: boolean }) =>
    ipcRenderer.invoke('desktop-session:attach-for-task', options),
  desktopSessionLogout: (intent?: 'disable') =>
    ipcRenderer.invoke('desktop-session:logout', intent),
  desktopSessionConnectForTask: () => ipcRenderer.invoke('desktop-session:connect-for-task'),
  desktopSessionCancelTaskConnect: (id: number) =>
    ipcRenderer.invoke('desktop-session:cancel-task-connect', id),
  desktopSessionCheck: () => ipcRenderer.invoke('desktop-session:check'),
  desktopSessionGetPrompt: () => ipcRenderer.invoke('desktop-session:prompt:get'),
  desktopSessionRespondToPrompt: (
    id: number,
    action: import('./services/desktopSessionProtocol').DesktopSessionPromptAction
  ) => ipcRenderer.invoke('desktop-session:prompt:respond', id, action),
  onDesktopSessionPrompt: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('desktop-session:prompt', listener)
    return () => ipcRenderer.removeListener('desktop-session:prompt', listener)
  },
  desktopSessionRepair: (
    plan: import('./services/desktopSessionProtocol').DesktopSessionRepair[],
    allowPreservePendingReboot = false
  ) => ipcRenderer.invoke('desktop-session:repair', plan, allowPreservePendingReboot),
  desktopSessionUndoRepair: (recordId: string) =>
    ipcRenderer.invoke('desktop-session:undo-repair', recordId),
  desktopSessionPending: () => ipcRenderer.invoke('desktop-session:pending'),
  desktopSessionStart: (
    input: import('./services/desktopSessionProtocol').DesktopSessionStartRequest
  ) => ipcRenderer.invoke('desktop-session:start', input),
  desktopSessionSetControlMode: (
    mode: import('./services/desktopSessionProtocol').DesktopSessionControlMode
  ) => ipcRenderer.invoke('desktop-session:control-mode', mode),
  desktopSessionBounds: (bounds: Electron.Rectangle) =>
    ipcRenderer.send('desktop-session:bounds', bounds),
  desktopSessionShowPreview: () => ipcRenderer.send('desktop-session:show-preview'),
  desktopSessionClearCredentials: () => ipcRenderer.invoke('desktop-session:clear-credentials'),
  authorizeLocalTool: (base: string, plugin: string, activation: string, page: string) =>
    ipcRenderer.invoke('tool-panel:authorize', base, plugin, activation, page),
  onDesktopSessionConnectionChanged: (callback: (id: number | null) => void) => {
    const listener = (_: Electron.IpcRendererEvent, id: number | null) => callback(id)
    ipcRenderer.on('desktop-session:connection-changed', listener)
    return () => ipcRenderer.removeListener('desktop-session:connection-changed', listener)
  },
  desktopSessionVolume: (volume: number) => ipcRenderer.send('desktop-session:volume', volume),
  desktopSessionLogs: () => ipcRenderer.invoke('desktop-session:logs'),
  onDesktopSessionState: (
    callback: (state: import('./services/desktopSessionProtocol').DesktopSessionSnapshot) => void
  ) => {
    const listener = (_event: Electron.IpcRendererEvent, state: Parameters<typeof callback>[0]) =>
      callback(state)
    ipcRenderer.on('desktop-session:state', listener)
    return () => ipcRenderer.removeListener('desktop-session:state', listener)
  },
  onDesktopSessionPending: (callback: () => void) => {
    const listener = () => callback()
    ipcRenderer.on('desktop-session:pending', listener)
    return () => ipcRenderer.removeListener('desktop-session:pending', listener)
  },
  onDesktopSessionTasksStarted: (
    callback: (tasks: import('./services/desktopSessionProtocol').DesktopQueueResult[]) => void
  ) => {
    const listener = (_event: Electron.IpcRendererEvent, tasks: Parameters<typeof callback>[0]) =>
      callback(tasks)
    ipcRenderer.on('desktop-session:tasks-started', listener)
    return () => ipcRenderer.removeListener('desktop-session:tasks-started', listener)
  },

  // Runtime 完整初始化流程
  initialize: (targetBranch?: string, startBackend?: boolean) =>
    ipcRenderer.invoke('initialize', targetBranch, startBackend),

  // 后端服务管理（startBackend/stopBackend 与 backendStart 两套命名都有渲染进程在用，先都保留）
  backendStart: (
    retry?: boolean,
    repair?: import('./services/runtime/pluginConflictReport').StartupRetry
  ) => ipcRenderer.invoke('backend-start', retry, repair),
  backendRestart: (reason?: 'manual' | 'recovery' | 'update') =>
    ipcRenderer.invoke('backend-restart', reason),
  backendStatus: (checkHealth?: boolean) => ipcRenderer.invoke('backend-status', checkHealth),
  onDesktopStartupPlanRequired: (callback: (operationId: string) => void) => {
    const listener = (_event: IpcRendererEvent, operationId: string) => callback(operationId)
    ipcRenderer.on('desktop-startup-plan-required', listener)
    return () => ipcRenderer.removeListener('desktop-startup-plan-required', listener)
  },
  checkRuntimeBackendUpdate: () => ipcRenderer.invoke('check-runtime-backend-update'),

  // Runtime 链路的后端更新（启动模式复用上面的 getRuntimeLaunchMode）
  updateBackendViaRuntime: (targetVersion: string) =>
    ipcRenderer.invoke('update-backend-via-runtime', targetVersion),
  retryBackendUpdate: (action: string) => ipcRenderer.invoke('retry-backend-update', action),
  cancelBackendUpdate: () => ipcRenderer.invoke('cancel-backend-update'),
  onBackendUpdateProgress: (callback: (progress: unknown) => void) => {
    ipcRenderer.on('backend-update-progress', (_, progress) => callback(progress))
  },
  removeBackendUpdateProgressListener: () => {
    ipcRenderer.removeAllListeners('backend-update-progress')
  },

  // 监听完整初始化进度
  onInitializationProgress: (callback: (progress: unknown) => void) => {
    ipcRenderer.on('initialization-progress', (_, progress) => callback(progress))
  },
  removeInitializationProgressListener: () => {
    ipcRenderer.removeAllListeners('initialization-progress')
  },

  // 监听后端状态
  onBackendStatus: (callback: (status: unknown) => void) => {
    ipcRenderer.on('backend-status', (_, status) => callback(status))
  },
  removeBackendStatusListener: () => {
    ipcRenderer.removeAllListeners('backend-status')
  },
}

if (process.isMainFrame) {
  // 环境在页面执行前可用；沙箱 preload 只读取主进程传入的启动参数。
  contextBridge.exposeInMainWorld(
    'appEnvironment',
    process.argv.includes('--auto-mas-environment=production') ? 'production' : 'development'
  )
  contextBridge.exposeInMainWorld(
    'backendOwnership',
    process.argv.includes('--auto-mas-backend-ownership=external') ? 'external' : 'owned'
  )
  contextBridge.exposeInMainWorld('electronAPI', electronAPI)
}
