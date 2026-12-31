import { importMascotPackage } from '../services/assetPackageProcess'
import { observePackageRemoval } from '../services/appearanceAnalytics'
import { app, BrowserWindow, ipcMain } from 'electron'
import type { DesktopMascotRuntime } from '../services/desktopMascotTypes'
import type {
  DesktopMascotColors,
  DesktopMascotIdleMessage,
  DesktopMascotMenuLabels,
  DesktopMascotMenuResult,
  DesktopMascotSelection,
  DesktopMascotTaskMenu,
} from '../../src/core/types/desktopMascot'
import * as fs from 'fs'
import * as path from 'path'
import { getAppRoot } from '../services/environmentService'
import { getLogger } from '../services/logger'
import { listMascots, removeMascot } from '../services/mascotPackageService'
import { patchConfigFile } from '../utils/configFile'
import {
  marketplaceRemovalError,
  removeAppearanceSource,
} from '../services/onlineAppearanceService'

const logger = getLogger('桌宠包')
let registered = false

function forgetSource(id: string): void {
  try {
    removeAppearanceSource(app.getPath('userData'), id, logger, 'mascot')
  } catch (error) {
    logger.warn('清理桌宠来源记录失败:', error)
  }
}

export function broadcastMascotChange(selection?: DesktopMascotSelection): void {
  for (const window of BrowserWindow.getAllWindows()) {
    if (!window.isDestroyed()) window.webContents.send('mascot-changed', selection)
  }
}

export function registerMascotHandlers(onChanged: () => void): void {
  if (registered) return
  registered = true
  const notify = (): void => {
    onChanged()
    broadcastMascotChange()
  }
  ipcMain.handle('mascot:list', () => listMascots(app.getPath('userData')))
  ipcMain.handle('mascot:import', async (_event, zipPath: unknown, replace: unknown = false) => {
    if (typeof zipPath !== 'string' || !zipPath.toLowerCase().endsWith('.zip')) {
      return { success: false, code: 'INVALID_PACKAGE', error: '请选择 ZIP 桌宠包' }
    }
    const result = await importMascotPackage(
      app.getPath('userData'),
      path.resolve(zipPath),
      replace === true
    )
    if (result.success) {
      logger.info(`桌宠已导入: ${result.mascot?.id}`)
      if (result.mascot) forgetSource(result.mascot.id)
      notify()
    } else {
      logger.warn(`桌宠导入失败: ${result.error}`)
    }
    return result
  })
  ipcMain.handle('mascot:remove', (_event, id: unknown, expected?: unknown) =>
    observePackageRemoval('mascot', () => {
      if (typeof id !== 'string') return { success: false, error: '桌宠 ID 无效' }
      if (expected !== undefined) {
        const error = marketplaceRemovalError(
          app.getPath('userData'),
          'mascot',
          id,
          expected,
          logger
        )
        if (error) return { success: false, error }
      }
      const result = removeMascot(app.getPath('userData'), id)
      if (result.success) {
        logger.info(`桌宠已移除: ${id}`)
        forgetSource(id)
        try {
          const configPath = path.join(getAppRoot(), 'config', 'frontend_config.json')
          const config = fs.existsSync(configPath)
            ? JSON.parse(fs.readFileSync(configPath, 'utf8'))
            : {}
          if (config.desktopMascotId === id) patchConfigFile(configPath, { desktopMascotId: null })
        } catch (error) {
          logger.warn('清理已移除桌宠的选择失败:', error)
        }
        notify()
      }
      return result
    })
  )
}

/** 运行时 IPC 与资源包 IPC 分开释放，应用共享的安装器不随主窗口重建。 */
export function registerDesktopMascotHandlers(
  service: Pick<
    DesktopMascotRuntime,
    | 'getData'
    | 'setIdleMessage'
    | 'handlePointer'
    | 'startDrag'
    | 'setDecodedImage'
    | 'setActivity'
    | 'showNotice'
    | 'finishReaction'
  > & {
    setReady(ready: boolean, labels?: DesktopMascotMenuLabels, colors?: DesktopMascotColors): void
  },
  getMainWindow: () => BrowserWindow | null,
  receiveTaskMenu: (requestId: number, menu: DesktopMascotTaskMenu) => void,
  receiveTaskActionResult: (requestId: number, result: DesktopMascotMenuResult) => void
): () => void {
  ipcMain.handle(
    'desktop-mascot:ready',
    (event, ready: unknown, labels?: DesktopMascotMenuLabels, colors?: DesktopMascotColors) => {
      if (event.sender !== getMainWindow()?.webContents || typeof ready !== 'boolean') return
      if (
        ready &&
        (!colors ||
          typeof colors.background !== 'string' ||
          typeof colors.text !== 'string' ||
          typeof colors.border !== 'string' ||
          !Number.isFinite(colors.radius))
      )
        return
      service.setReady(
        ready,
        labels &&
          typeof labels.pauseAnimation === 'string' &&
          typeof labels.resumeAnimation === 'string' &&
          typeof labels.pauseIdleMessage === 'string' &&
          typeof labels.resumeIdleMessage === 'string' &&
          typeof labels.refreshIdleMessage === 'string' &&
          typeof labels.refreshUnavailable === 'string' &&
          typeof labels.quickStart === 'string' &&
          typeof labels.stopTask === 'string' &&
          typeof labels.noTasks === 'string' &&
          typeof labels.noRunningTasks === 'string' &&
          typeof labels.tasksUnavailable === 'string' &&
          typeof labels.loadingTasks === 'string' &&
          typeof labels.capabilityUnavailable === 'string'
          ? labels
          : undefined,
        colors
      )
    }
  )
  ipcMain.handle('desktop-mascot:get', event => service.getData(event.sender))
  ipcMain.handle('desktop-mascot:task-menu', (event, requestId: unknown, menu: unknown) => {
    if (
      event.sender !== getMainWindow()?.webContents ||
      typeof requestId !== 'number' ||
      !Number.isSafeInteger(requestId) ||
      !menu ||
      typeof menu !== 'object' ||
      !('enabled' in menu) ||
      typeof menu.enabled !== 'boolean' ||
      !('startFailed' in menu) ||
      typeof menu.startFailed !== 'boolean' ||
      !('startLoading' in menu) ||
      typeof menu.startLoading !== 'boolean'
    )
      return
    const validItems = (items: unknown): items is DesktopMascotTaskMenu['start'] =>
      Array.isArray(items) &&
      items.every(
        item =>
          item &&
          typeof item.taskId === 'string' &&
          item.taskId.length > 0 &&
          typeof item.label === 'string' &&
          typeof item.enabled === 'boolean'
      )
    if (
      !('start' in menu) ||
      !validItems(menu.start) ||
      !('stop' in menu) ||
      !validItems(menu.stop)
    )
      return
    receiveTaskMenu(requestId, {
      enabled: menu.enabled,
      startFailed: menu.startFailed,
      startLoading: menu.startLoading,
      start: menu.start,
      stop: menu.stop,
    })
  })
  ipcMain.handle('desktop-mascot:drag-start', (event, offset: unknown) =>
    service.startDrag(event.sender, offset)
  )
  ipcMain.handle(
    'desktop-mascot:task-action-result',
    (event, requestId: unknown, result: unknown) => {
      if (
        event.sender !== getMainWindow()?.webContents ||
        !Number.isSafeInteger(requestId) ||
        !result ||
        typeof result !== 'object' ||
        !('success' in result) ||
        typeof result.success !== 'boolean' ||
        ('message' in result && typeof result.message !== 'string')
      )
        return
      receiveTaskActionResult(requestId as number, {
        success: result.success,
        ...('message' in result ? { message: result.message as string } : {}),
      })
    }
  )
  ipcMain.handle('desktop-mascot:idle-message', (event, message?: DesktopMascotIdleMessage) => {
    if (
      event.sender !== getMainWindow()?.webContents ||
      !message ||
      typeof message.text !== 'string' ||
      typeof message.author !== 'string'
    )
      return
    service.setIdleMessage(message)
  })
  const onPointer = (event: Electron.IpcMainEvent, action: unknown, session: unknown): void =>
    service.handlePointer(event.sender, action, session)
  ipcMain.on('desktop-mascot:pointer', onPointer)
  const onReactionEnded = (event: Electron.IpcMainEvent, id: unknown): void =>
    service.finishReaction(event.sender, id)
  ipcMain.on('desktop-mascot:reaction-ended', onReactionEnded)
  const onImageDecoded = (
    event: Electron.IpcMainEvent,
    imageUrl: unknown,
    pngDataUrl: unknown
  ): void => {
    if (
      typeof imageUrl !== 'string' ||
      typeof pngDataUrl !== 'string' ||
      !pngDataUrl.startsWith('data:image/png;base64,')
    )
      return
    service.setDecodedImage(event.sender, imageUrl, pngDataUrl)
  }
  ipcMain.on('desktop-mascot:image-decoded', onImageDecoded)
  ipcMain.handle('desktop-mascot:activity', (event, working: unknown, animate: unknown) => {
    if (
      event.sender !== getMainWindow()?.webContents ||
      typeof working !== 'boolean' ||
      typeof animate !== 'boolean'
    )
      return
    service.setActivity(working, animate)
  })
  ipcMain.handle(
    'desktop-mascot:notice',
    (event, text: unknown, reaction: unknown, key: unknown) => {
      if (event.sender !== getMainWindow()?.webContents || typeof text !== 'string') return
      service.showNotice(
        text,
        reaction === 'success' || reaction === 'failure' || reaction === 'stopped'
          ? reaction
          : undefined,
        typeof key === 'string' ? key.slice(0, 120) : undefined
      )
    }
  )

  return () => {
    for (const channel of [
      'desktop-mascot:ready',
      'desktop-mascot:get',
      'desktop-mascot:task-menu',
      'desktop-mascot:task-action-result',
      'desktop-mascot:drag-start',
      'desktop-mascot:idle-message',
      'desktop-mascot:activity',
      'desktop-mascot:notice',
    ])
      ipcMain.removeHandler(channel)
    ipcMain.removeListener('desktop-mascot:pointer', onPointer)
    ipcMain.removeListener('desktop-mascot:reaction-ended', onReactionEnded)
    ipcMain.removeListener('desktop-mascot:image-decoded', onImageDecoded)
  }
}
