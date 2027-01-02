import type { BrowserWindow } from 'electron'
import { loadPreviewChild } from './previewChild'

import type { LocalRdpPreviewViewport } from './localRdpPreviewProtocol'

const viewportKeys = ['x', 'y', 'width', 'height', 'clientWidth', 'clientHeight'] as const

function validViewport(value: unknown): value is LocalRdpPreviewViewport {
  if (!value || typeof value !== 'object') return false
  const area = value as LocalRdpPreviewViewport
  return (
    viewportKeys.every(key => Number.isSafeInteger(area[key]) && area[key] >= 0) &&
    area.width > 0 &&
    area.height > 0 &&
    area.x + area.width <= area.clientWidth &&
    area.y + area.height <= area.clientHeight
  )
}

// The HWND lives on the shell's UI thread and is destroyed with its parent.
// Only client-relative coordinates are passed to Win32. Moving needs no synchronization.
export function previewSurface(shell: BrowserWindow) {
  const native = loadPreviewChild()
  const parent = shell.getNativeWindowHandle().readBigUInt64LE()
  const handle = native.create(parent)
  let active = false
  let parked = 0
  let viewport: LocalRdpPreviewViewport | undefined
  const hide = () => {
    if (!shell.isDestroyed()) native.layout(parent, handle)
  }
  const sync = () => {
    if (shell.isDestroyed()) return
    const { width, height } = shell.getContentBounds()
    // Wait for the new viewport after a resize so video cannot obscure the toolbar.
    if (
      !active ||
      parked ||
      !viewport ||
      !shell.isVisible() ||
      shell.isMinimized() ||
      Math.abs(width - viewport.clientWidth) > 1 ||
      Math.abs(height - viewport.clientHeight) > 1
    ) {
      hide()
      return
    }
    const v = viewport
    native.layout(parent, handle, v.x, v.y, v.width, v.height, v.clientWidth, v.clientHeight)
  }
  // Chromium may raise its input HWND after Electron emits restore/show.
  // Reposition only within the client area once the native transition settles.
  let pending: ReturnType<typeof setTimeout> | undefined
  const refresh = () => {
    sync()
    clearTimeout(pending)
    pending = setTimeout(sync, 100)
  }
  shell.once('closed', () => clearTimeout(pending))
  shell.on('resize', refresh)
  shell.on('restore', refresh)
  shell.on('show', refresh)
  shell.on('focus', refresh)
  shell.on('maximize', refresh)
  shell.on('unmaximize', refresh)
  shell.on('minimize', hide)
  shell.on('hide', hide)
  shell.on('enter-full-screen', sync)
  shell.on('leave-full-screen', sync)
  return {
    handle,
    setViewport(value: unknown) {
      if (!validViewport(value)) return false
      viewport = value
      sync()
      return true
    },
    show() {
      active = true
      sync()
    },
    suspend() {
      active = false
      hide()
    },
    park() {
      parked++
      sync()
      let restored = false
      return () => {
        if (!restored) {
          restored = true
          parked--
          sync()
        }
      }
    },
  }
}
