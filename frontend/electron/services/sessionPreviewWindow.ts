import { BrowserWindow, type WebPreferences } from 'electron'

import { guardSessionPreviewClose } from './sessionPreviewClose'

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

// Only explicit reopen requests should activate the window. Initial display
// waits for the desktop tray policy or the RDP surface to be ready.
export function revealSessionPreview(window: BrowserWindow) {
  if (window.isDestroyed()) return
  if (window.isMinimized()) window.restore()
  window.show()
  window.focus()
}

interface PreviewLifecycle {
  released: () => boolean
  requestClose: () => Promise<unknown>
  closed: () => void
  rendererGone: () => void
  unresponsive: () => void
  responsive?: () => void
}

export function bindSessionPreviewLifecycle(window: BrowserWindow, hooks: PreviewLifecycle) {
  guardSessionPreviewClose(window, hooks.released, hooks.requestClose)
  window.webContents.on('render-process-gone', hooks.rendererGone)
  window.on('unresponsive', hooks.unresponsive)
  if (hooks.responsive) window.on('responsive', hooks.responsive)
  window.once('closed', hooks.closed)
}
