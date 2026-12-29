import { app, ipcMain, type BrowserWindow } from 'electron'
import { isApplicationWindowSender } from './analyticsHandlers'
import { AppUpdateService, checkAppUpdate } from '../services/appUpdateService'
import type { BackendService } from '../services/backendService'
import type { AppUpdateCheck, AppUpdateSettings, UpgradePolicy } from '../services/appUpdateTypes'
import { FullUpgrade } from '../services/fullUpgrade'
import { hasStartupOperation } from '../services/startupOperation'
import type { DesktopUpdateTarget } from '../services/instanceConfig'
import { PluginBatchService } from '../services/pluginBatchService'
import { PluginPreviewService } from '../services/pluginPreviewService'
import { createCommandId, resolveRuntimeLaunchConfig } from '../services/runtime'
import type {
  PluginBatchSelection,
  PluginPreviewTarget,
} from '../services/runtime/pluginConflictReport'

let updateService: AppUpdateService | null = null
let pluginPreview: PluginPreviewService | null = null
let pluginBatch: PluginBatchService | null = null

export function isPluginBackupRepair(): boolean {
  const state = pluginBatch?.snapshot
  return state?.phase === 'repair' && state.report?.stage === 'backing_up'
}
let runningUpdateRequests = 0
let localWindowExitReserved = false

export function canReserveLocalWindowExit(): boolean {
  return !localWindowExitReserved && runningUpdateRequests === 0
}

export function reserveLocalWindowUpdateAdmission(): void {
  localWindowExitReserved = true
}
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
  await pluginBatch?.shutdown()
  await pluginPreview?.cancel()
  // 退出清场先停止前端下载并释放引用，再由既有流程停止后端。
  await updateService?.shutdown(exiting)
}

export async function reportPluginBatchRepair<T extends { success: boolean }>(
  retry: () => Promise<T>
) {
  const batch = pluginBatch
  const receipt = batch?.startupRepairOperation()
  const result = await retry()
  if (result.success && receipt) batch?.startupRepairSettled(receipt)
  return result
}

export function registerAppUpdateHandlers(options: {
  installRoot: string
  updatesEnabled: boolean
  updateTarget: DesktopUpdateTarget
  window: () => BrowserWindow | null
  backendUrl: () => string
  backend: () => BackendService
  ownsBackend: () => boolean
  quit: () => Promise<void>
  runEnvironmentOperation: (operation: () => Promise<void>) => Promise<void>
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
    upgradePreview,
    {
      version: () => app.getVersion(),
      upgrade: (version, input) => {
        const config = resolveLaunch()
        // 与启动接管使用同一分界。已托管组合缺发行预置时必须阻断，不能回落到旧下载器。
        if (config.mode === 'managed' && hasStartupOperation(config.appRoot, app.isPackaged))
          return new FullUpgrade(version, input, config, options.backend())
      },
      quit: options.quit,
    }
  )
  updateService = service
  const preview = new PluginPreviewService(resolveLaunch, options.backendUrl)
  pluginPreview = preview
  const disabledMessage = updateDisabledMessage(options.updateTarget)
  const register = <T extends unknown[]>(name: string, action: (...args: T) => unknown) =>
    /* 为更新操作创建统一的 IPC 注册入口，在调用业务前校验消息发送方。 */ ipcMain.handle(
      name,
      async (event, ...args: unknown[]) => {
        // 确认请求来自允许的应用窗口，再把原始参数交给对应更新动作。
        if (!isApplicationWindowSender(event, options.window(), { allowDevelopment: true }))
          throw new Error('不允许此页面执行更新操作')
        if (localWindowExitReserved) throw new Error('应用正在退出')
        runningUpdateRequests++
        try {
          return await action(...(args as T))
        } finally {
          runningUpdateRequests--
        }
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
    const current = { ...input, currentVersion: app.getVersion() }
    const checked = await checkAppUpdate(current)
    // 仅在用户允许联网查更、当前应用确实拥有安装目录和下载中心时维护独立更新器。
    if (
      app.isPackaged &&
      !checked.if_need_update &&
      options.updateTarget === 'install' &&
      options.ownsBackend()
    )
      service.refreshUpdater(resolveLaunch, current)
    return checked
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
  register('app-update:confirm', (operationId: string, policy: UpgradePolicy) => {
    requireOwnedUpdate()
    service.confirmUpgrade(operationId, policy)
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
  const batch = new PluginBatchService(
    resolveLaunch,
    options.backend,
    () => app.getVersion(),
    state => {
      const window = options.window()
      if (window && !window.isDestroyed()) window.webContents.send('plugin-batch:event', state)
    }
  )
  pluginBatch = batch
  const batchAvailable = () => {
    const config = resolveLaunch()
    return (
      options.ownsBackend() &&
      config.mode === 'managed' &&
      hasStartupOperation(config.appRoot, app.isPackaged)
    )
  }
  const requireBatch = () => {
    if (!batchAvailable()) throw new Error('当前应用不支持受管的插件批次')
  }
  register('plugin-batch:status', () => {
    const available = batchAvailable()
    return { available, snapshot: available ? batch.status() : batch.snapshot }
  })
  let confirming: { key: string; result: Promise<void> } | undefined
  register('plugin-batch:preview', (selection: PluginBatchSelection, id?: string) => {
    requireBatch()
    return batch.preview(selection, id).then(snapshot => {
      if (snapshot.phase === 'confirm') confirming = undefined
      return snapshot
    })
  })
  register(
    'plugin-batch:confirm',
    async (id: string, lock: string, policy: UpgradePolicy, planDigest?: string) => {
      requireBatch()
      const key = JSON.stringify([id, lock, policy, planDigest])
      if (confirming?.key === key) return confirming.result
      if (confirming) throw new Error('插件预览已变化，请重新确认')
      const result = options.runEnvironmentOperation(async () => {
        await batch.confirm(id, lock, policy, planDigest)
      })
      confirming = { key, result }
      void result.catch(() => {
        if (confirming?.result === result) confirming = undefined
      })
      return result
    }
  )
  register('plugin-batch:cancel', (id?: string) => batch.cancel(id))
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
}
