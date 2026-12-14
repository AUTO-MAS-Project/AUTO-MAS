import { ipcMain, type BrowserWindow } from 'electron'
import { isApplicationWindowSender } from './analyticsHandlers'
import { AppUpdateService, checkAppUpdate } from '../services/appUpdateService'
import type { BackendService } from '../services/backendService'
import type { AppUpdateCheck, AppUpdateSettings } from '../services/appUpdateTypes'
import type { DesktopUpdateTarget } from '../services/instanceConfig'
import { getLogger } from '../services/logger'
import { PluginPreviewService } from '../services/pluginPreviewService'
import { StartupPluginPreview } from '../services/startupPluginPreview'
import { discardStartupRepairCandidate, ensureInstallerIdle } from '../services/startupRecovery'
import { createCommandId, resolveRuntimeLaunchConfig } from '../services/runtime'
import type { PluginPreviewTarget } from '../services/runtime/pluginConflictReport'

let updateService: AppUpdateService | null = null
let pluginPreview: PluginPreviewService | null = null
let startupPreview: StartupPluginPreview | null = null
let startupDiscard: Promise<void> | undefined
const logger = getLogger('应用更新处理器')
const DEVELOPER_BACKEND_UPDATE_MESSAGE = '请退出开发后端模式，再正常启动 AUTO-MAS 更新'
const SOURCE_LAUNCH_UPDATE_MESSAGE = '源码启动时不支持安装应用更新，请在安装版中更新'
const UNSUPPORTED_PLATFORM_UPDATE_MESSAGE = '当前系统不支持应用内更新，请下载安装包手动更新'

/** 同一次禁用要按真实原因给提示，不能让源码启动与切开发后端共用一句话。 */
function updateDisabledMessage(target: DesktopUpdateTarget): string {
  if (target === 'developer') return DEVELOPER_BACKEND_UPDATE_MESSAGE
  if (target === 'disabled') return SOURCE_LAUNCH_UPDATE_MESSAGE
  return UNSUPPORTED_PLATFORM_UPDATE_MESSAGE
}

export async function stopAppUpdateForShutdown(exiting = false): Promise<void> {
  await Promise.all([pluginPreview?.cancel(), startupPreview?.cancel(), startupDiscard])
  // 退出清场先停止前端下载并释放引用，再由既有流程停止后端。
  await updateService?.shutdown(exiting)
}

export function registerAppUpdateHandlers(options: {
  installRoot: string
  version: string
  updatesEnabled: boolean
  updateTarget: DesktopUpdateTarget
  window: () => BrowserWindow | null
  backendUrl: () => string
  backend: () => BackendService
  ownsBackend: () => boolean
  quit: () => Promise<void>
}): void {
  // 注册应用更新 IPC，绑定主窗口、后端归属与更新服务，并限制请求必须来自应用页面。
  const resolveLaunch = () => resolveRuntimeLaunchConfig(options.installRoot)
  const upgradePreview = new PluginPreviewService(resolveLaunch, options.backendUrl)
  const service = new AppUpdateService(
    options.installRoot,
    options.backendUrl,
    event => {
      // 把更新服务事件发送给仍存活的主窗口，供渲染进程刷新下载和安装状态。
      const window = options.window()
      if (window && !window.isDestroyed()) window.webContents.send('app-update:event', event)
    },
    upgradePreview
  )
  updateService = service
  const preview = new PluginPreviewService(resolveLaunch, options.backendUrl)
  pluginPreview = preview
  const repair = new StartupPluginPreview(() => resolveRuntimeLaunchConfig(options.installRoot))
  startupPreview = repair
  const disabledMessage = updateDisabledMessage(options.updateTarget)
  const register = <T extends unknown[]>(name: string, action: (...args: T) => unknown) =>
    /* 为更新操作创建统一的 IPC 注册入口，在调用业务前校验消息发送方。 */ ipcMain.handle(
      name,
      (event, ...args: unknown[]) => {
        // 确认请求来自允许的应用窗口，再把原始参数交给对应更新动作。
        if (!isApplicationWindowSender(event, options.window(), { allowDevelopment: true }))
          throw new Error('不允许此页面执行更新操作')
        return action(...(args as T))
      }
    )
  const requireOwnedUpdate = () => {
    if (!options.updatesEnabled) throw new Error(disabledMessage)
    // 确认本应用拥有后端进程，防止连接外部后端时执行需要停止后端的更新。
    if (!options.ownsBackend()) throw new Error('当前只连接外部后端，请在所属应用中更新')
  }
  register('app-update:check', async (input: AppUpdateSettings): Promise<AppUpdateCheck> => {
    if (!options.updatesEnabled) {
      return {
        code: 403,
        message: disabledMessage,
        if_need_update: false,
        latest_version: input.currentVersion,
        update_info: {},
      }
    }
    return checkAppUpdate(input)
  })
  register(
    'app-update:status',
    () => /* 返回更新服务当前状态的副本，供页面首次打开或重连时恢复显示。 */ ({
      ...service.snapshot,
    })
  )
  register(
    'app-update:start',
    async (version: string, input: AppUpdateSettings, downloader?: 'builtin' | 'fluxdown') => {
      // 确认后端归属后启动指定版本下载，完成后返回统一成功响应。
      requireOwnedUpdate()
      await service.start(version, input, downloader)
      return { code: 200 }
    }
  )
  register('app-update:cancel', async () => {
    // 等待当前更新下载取消收尾，再返回操作结果。
    await service.cancel()
    return { code: 200 }
  })
  register('app-update:switch', async () => {
    // 确认后端归属后取消原下载并切换到 CNB 来源重新下载。
    requireOwnedUpdate()
    await service.switchToCnb()
    return { code: 200 }
  })
  register('app-update:install', async () => {
    // 确认后端归属后执行已准备更新包的安装，并退出当前应用。
    requireOwnedUpdate()
    await service.install(options.backend())
    await options.quit()
    return { code: 200 }
  })
  register('app-update:recalculate', (operationId: string, uninstalls?: readonly string[]) => {
    requireOwnedUpdate()
    return service.recalculate(operationId, uninstalls)
  })
  register('app-update:cancel-preview', (operationId: string) => {
    requireOwnedUpdate()
    return service.cancelPreview(operationId)
  })
  register('plugin-preview:open', (target: PluginPreviewTarget) => {
    if (!options.ownsBackend())
      return { operationId: createCommandId(), choices: [], availability: 'runtime_unsupported' }
    return preview.open(target)
  })
  register('plugin-preview:solve', (operationId: string, uninstalls?: readonly string[]) => {
    if (!options.ownsBackend()) throw new Error('插件预检需要由当前应用管理后端')
    return preview.solve(operationId, uninstalls)
  })
  register('plugin-preview:cancel', () => preview.cancel())
  register(
    'plugin-preview:startup-preview',
    async (operationId?: string, uninstalls?: readonly string[]) => {
      if (!options.ownsBackend() || startupDiscard) return
      await ensureInstallerIdle(options.installRoot)
      return repair.preview(operationId, uninstalls)
    }
  )
  register('plugin-preview:startup-confirm', async (operationId: string, attemptId: string) => {
    if (!options.ownsBackend() || startupDiscard) throw new Error('启动修复已退出')
    await repair.confirm(operationId, attemptId)
  })
  register('plugin-preview:startup-cancel', () => repair.cancel())
  register('plugin-preview:startup-quit', async (operationId: string) => {
    if (options.ownsBackend())
      startupDiscard ??= repair
        .cancel()
        .then(() =>
          discardStartupRepairCandidate(options.installRoot, options.version, operationId)
        )
        .catch(error => logger.warn('退出修复时未完成候选环境清理', error))
        .finally(() => {
          startupDiscard = undefined
        })
    await startupDiscard
    await options.quit()
  })
}
