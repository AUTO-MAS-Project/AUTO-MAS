import { ipcMain, type BrowserWindow } from 'electron'
import { isApplicationWindowSender } from './analyticsHandlers'
import { resolveGeneralLogPreview } from '../services/generalLogPreviewService'

export function registerGeneralLogPreviewHandlers(
  getMainWindow: () => BrowserWindow | null,
  getBackendUrl: () => string
): void {
  ipcMain.handle(
    'general-log-preview:resolve',
    (event, scriptId: string, logPath: string, logPathFormat: string) => {
      if (!isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })) {
        throw new Error('仅主应用页面可定位日志预览文件')
      }
      return resolveGeneralLogPreview(getBackendUrl(), scriptId, logPath, logPathFormat)
    }
  )
}
