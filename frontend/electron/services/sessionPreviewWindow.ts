import { BrowserWindow, type WebPreferences } from 'electron'

// Keep both previews independent of the main window. Only the native video surface
// belongs to its preview. Each renderer keeps its own preload and permission boundary.
export function createSessionPreviewWindow(
  title: string,
  icon: string | undefined,
  webPreferences: WebPreferences
) {
  const window = new BrowserWindow({
    title,
    icon,
    width: 1100,
    height: 735,
    minWidth: 720,
    minHeight: 470,
    show: false,
    autoHideMenuBar: true,
    webPreferences: { ...webPreferences, contextIsolation: true, nodeIntegration: false },
  })
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  window.webContents.on('will-navigate', event => event.preventDefault())
  window.on('page-title-updated', event => event.preventDefault())
  return window
}
