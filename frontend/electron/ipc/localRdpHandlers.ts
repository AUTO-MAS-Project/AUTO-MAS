import { BrowserWindow, ipcMain } from 'electron'
import { randomUUID } from 'node:crypto'
import { getLocalApiEndpoint } from './initializationHandlers'
import { isApplicationWindowSender } from './analyticsHandlers'
import { desktopSessionControlToken } from '../services/desktopSessionControl'
import type { LocalRdpState } from '../services/localRdpProtocol'

type Preview = {
  window: BrowserWindow
  requestId: string
  abort: AbortController
  shown: boolean
  detaching?: Promise<void>
}

async function host<T extends object>(
  path: string,
  body?: object,
  cancel?: AbortSignal,
  timeoutMs = body ? 65000 : 8000
): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs)
  const response = await fetch(getLocalApiEndpoint() + '/internal/execution-session/' + path, {
    method: body ? 'POST' : 'GET',
    signal: cancel ? AbortSignal.any([timeout, cancel]) : timeout,
    headers: {
      'x-mas-desktop-session': desktopSessionControlToken,
      'content-type': 'application/json',
    },
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) throw new Error('host_unavailable')
  const result = (await response.json()) as T & { code?: string }
  if (result.code) throw new Error(result.code)
  return result
}

export function registerLocalRdp(mainWindow: () => BrowserWindow | null): void {
  const supported = process.platform === 'win32' && process.arch === 'x64'
  const previews = new Map<string, Preview>()
  let statusTimer: NodeJS.Timeout | undefined

  function watchWindows(): void {
    if (
      statusTimer ||
      ![...previews.values()].some(preview => !preview.window.isDestroyed() && preview.shown)
    )
      return
    statusTimer = setTimeout(async () => {
      try {
        await state()
      } catch {
        // 后端暂时不可达时保留窗口，直到宿主确认连接已断开。
      } finally {
        statusTimer = undefined
        watchWindows()
      }
    }, 1500)
    statusTimer.unref()
  }

  async function state(): Promise<LocalRdpState> {
    if (!supported) return { supported: false, mode: 'desktop-session', busy: false, channels: [] }
    const opened = [...previews].filter(([, preview]) => preview.shown)
    const snapshot = await host<LocalRdpState>('local-preview/state')
    for (const [id, preview] of opened) {
      if (
        previews.get(id) === preview &&
        !preview.window.isDestroyed() &&
        !snapshot.channels.some(channel => channel.id === id && channel.phase !== 'idle')
      ) {
        preview.window.destroy()
      }
    }
    return snapshot
  }

  function detach(id: string, preview: Preview): Promise<void> {
    if (preview.detaching) return preview.detaching
    preview.abort.abort()
    const operation = host('local-preview/detach', { id, requestId: preview.requestId }).then(
      () => {
        if (previews.get(id) === preview) previews.delete(id)
      }
    )
    preview.detaching = operation
    void operation.catch(() => {
      if (preview.detaching === operation) preview.detaching = undefined
    })
    return operation
  }

  async function connect(id: string, owner: BrowserWindow): Promise<LocalRdpState> {
    const existing = previews.get(id)
    if (existing) {
      if (!existing.window.isDestroyed()) {
        if (existing.shown) existing.window.show()
        return state()
      }
      await detach(id, existing)
      if (previews.has(id)) return state()
    }
    const window = new BrowserWindow({
      parent: owner,
      title: 'AUTO-MAS · RDP',
      width: 1080,
      height: 700,
      minWidth: 480,
      minHeight: 300,
      show: false,
      webPreferences: { sandbox: true, contextIsolation: true },
    })
    const preview = { window, requestId: randomUUID(), abort: new AbortController(), shown: false }
    previews.set(id, preview)
    window.once('closed', () => void detach(id, preview).catch(() => undefined))
    const { width, height } = window.getContentBounds()
    try {
      const snapshot = await host<LocalRdpState>(
        'local-preview/attach',
        {
          id,
          requestId: preview.requestId,
          hwnd: window.getNativeWindowHandle().readBigUInt64LE().toString(),
          parentPid: process.pid,
          width,
          height,
        },
        preview.abort.signal
      )
      if (window.isDestroyed()) return state()
      const channel = snapshot.channels.find(item => item.id === id && item.phase === 'connected')
      if (!channel) throw new Error('local_preview_disconnected')
      window.setTitle(`RDP · ${channel.username}`)
      preview.shown = true
      window.show()
      watchWindows()
      return snapshot
    } catch (error) {
      const cancelled = preview.abort.signal.aborted
      if (!window.isDestroyed()) window.destroy()
      if (cancelled) return state()
      throw error
    }
  }

  ipcMain.handle('local-rdp:invoke', async (event, action: unknown, payload: unknown) => {
    const owner = mainWindow()
    if (!owner || !isApplicationWindowSender(event, owner, { allowDevelopment: true })) {
      throw new Error('local_preview_unavailable')
    }
    if (action === 'state') return state()
    if (!supported) throw new Error('local_preview_unavailable')
    const input = payload && typeof payload === 'object' ? payload : {}
    if (action === 'detect') return host('local-preview/detect')
    if (action === 'saveIni' && 'content' in input && typeof input.content === 'string') {
      return host('local-preview/ini', { content: input.content }, undefined, 120000)
    }
    if (action === 'unlock') return host('local-preview/unlock', {}, undefined, 600000)
    if (
      action === 'recover' &&
      'transactionId' in input &&
      typeof input.transactionId === 'string'
    ) {
      if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(input.transactionId)) {
        throw new Error('local_preview_input_invalid')
      }
      return host(
        'local-preview/recover',
        { transactionId: input.transactionId },
        undefined,
        600000
      )
    }
    if (action === 'scan') return host('local-preview/accounts')
    if (action === 'add') return host('local-preview/accounts', input)
    if (action === 'mode' && 'mode' in input) {
      await host('local-mode', { mode: input.mode })
      return state()
    }
    if ('id' in input && typeof input.id === 'string' && input.id.length <= 128) {
      const id = input.id
      if (action === 'connect') return connect(id, owner)
      const preview = previews.get(id)
      if (action === 'disconnect') {
        if (preview) {
          await detach(id, preview)
          if (!preview.window.isDestroyed()) preview.window.destroy()
        }
        return state()
      }
      if (action === 'control' && preview && 'mode' in input) {
        return host('local-preview/control-mode', {
          id,
          requestId: preview.requestId,
          mode: input.mode,
        })
      }
    }
    throw new Error('local_preview_input_invalid')
  })
}
