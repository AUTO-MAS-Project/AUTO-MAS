import { app, BrowserWindow, dialog, ipcMain } from 'electron'
import { join } from 'node:path'
import { getAppRoot } from '../services/environmentService'
import type { LocalRdpAccountInput, LocalRdpDetection } from '../services/localRdpProtocol'
import { LocalRdpService } from '../services/localRdpService'
import localRdpMessages from '../services/localRdpMessages.json'
import { isApplicationWindowSender } from './analyticsHandlers'

function accountInput(input: object): LocalRdpAccountInput {
  const value = input as Partial<LocalRdpAccountInput>
  if (
    typeof value.username !== 'string' ||
    !value.username.trim() ||
    value.username.length > 256 ||
    value.username.includes('\0') ||
    typeof value.password !== 'string' ||
    !value.password ||
    value.password.length > 512 ||
    value.password.includes('\0') ||
    typeof value.create !== 'boolean' ||
    typeof value.grantAccess !== 'boolean'
  ) {
    throw new Error('无效的通道用户')
  }
  return {
    username: value.username.trim(),
    password: value.password,
    create: value.create,
    grantAccess: value.grantAccess,
  }
}

export function registerLocalRdp(
  getMainWindow: () => BrowserWindow | null,
  desktopActive: () => boolean,
  locale: () => unknown
): LocalRdpService {
  const service = new LocalRdpService(
    getAppRoot,
    () =>
      join(
        app.isPackaged ? process.resourcesPath : join(app.getAppPath(), 'build-native'),
        'local-rdp',
        'auto-mas-local-rdp.exe'
      ),
    desktopActive,
    state => {
      const window = getMainWindow()
      if (window && !window.isDestroyed() && !window.webContents.isDestroyed()) {
        window.webContents.send('local-rdp:state', state)
      }
    }
  )

  ipcMain.handle('local-rdp:invoke', async (event, action: unknown, payload: unknown) => {
    const window = getMainWindow()
    if (!window || !isApplicationWindowSender(event, window, { allowDevelopment: true })) {
      throw new Error('本地多用户只允许从主窗口操作')
    }
    const input = payload && typeof payload === 'object' ? payload : {}
    switch (action) {
      case 'state':
        return service.refreshState()
      case 'mode':
        if ('mode' in input && (input.mode === 'desktop-session' || input.mode === 'local-rdp')) {
          return service.setMode(input.mode)
        }
        break
      case 'detect':
      case 'scan':
        return service.operation(action)
      case 'add':
        return service.addAccount(accountInput(input))
      case 'unlock':
        return service.unlock<LocalRdpDetection>(async () => {
          const language = String(locale() || app.getLocale()).toLowerCase()
          const labels =
            localRdpMessages[
              language.startsWith('zh') ? 'zh-CN' : language.startsWith('ja') ? 'ja-JP' : 'en-US'
            ]
          const result = await dialog.showMessageBox(window, {
            type: 'warning',
            message: labels.unlockTitle,
            detail: labels.unlockDetails,
            buttons: [labels.cancel, labels.unlock],
            cancelId: 0,
            defaultId: 0,
            noLink: true,
          })
          return result.response === 1
        })
      case 'connect':
      case 'disconnect':
        if ('id' in input && typeof input.id === 'string' && input.id.length <= 64) {
          return action === 'connect'
            ? service.connect(input.id, window)
            : service.disconnect(input.id)
        }
        break
    }
    throw new Error('无效的本地多用户请求')
  })
  return service
}
