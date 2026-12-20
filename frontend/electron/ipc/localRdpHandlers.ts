import { app, BrowserWindow, dialog, ipcMain } from 'electron'
import { randomUUID } from 'node:crypto'
import { getLocalApiEndpoint } from './initializationHandlers'
import { isApplicationWindowSender } from './analyticsHandlers'
import { guardSessionPreviewClose } from '../services/sessionPreviewClose'
import { desktopSessionControlToken } from '../services/desktopSessionControl'
import { startTemporaryChannelTask } from '../services/temporarySessionTasks'
import { getBackendOwnership } from '../services/instanceConfig'
import type {
  LocalRdpChannel,
  LocalRdpResolution,
  LocalRdpState,
} from '../services/localRdpProtocol'

type Preview = {
  window: BrowserWindow
  requestId: string
  abort: AbortController
  shown: boolean
  connected: boolean
  released: boolean
  detaching?: Promise<void>
}

const RESOLUTIONS: readonly LocalRdpResolution[] = ['1080p', '1440p', 'primary']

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

export function registerLocalRdp(
  mainWindow: () => BrowserWindow | null,
  quitPending: () => boolean = () => false
): {
  readonly pendingSystemOperations: boolean
  waitForSystemOperations: () => Promise<void>
  finalizePreviewForQuit: () => void
} {
  const supported = process.platform === 'win32' && process.arch === 'x64'
  const previews = new Map<string, Preview>()
  const pendingSystem = new Set<Promise<void>>()
  let statusTimer: NodeJS.Timeout | undefined
  let appQuitting = false
  const nativePromptAbort = new AbortController()

  // 系统设置类操作已受理后必须结算，关闭/重启应用不能提前强杀宿主或释放互斥占用。
  function trackSystem<T>(task: Promise<T>): Promise<T> {
    const settled = task.then(
      () => undefined,
      () => undefined
    )
    pendingSystem.add(settled)
    void settled.finally(() => pendingSystem.delete(settled))
    return task
  }

  async function waitForSystemOperations(): Promise<void> {
    while (pendingSystem.size) await Promise.all([...pendingSystem])
  }

  if (app && typeof app.on === 'function') {
    app.on('before-quit', event => {
      if (!event.defaultPrevented) appQuitting = true
    })
  }

  function watchWindows(): void {
    if (
      statusTimer ||
      ![...previews.values()].some(
        preview => !preview.window.isDestroyed() && preview.connected && preview.shown
      )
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

  function finalizePreviewForQuit(): void {
    appQuitting = true
    nativePromptAbort.abort()
    if (statusTimer) clearTimeout(statusTimer)
    statusTimer = undefined
    // The backend has already finished its session policy. Never ask it again.
    for (const [id, preview] of previews) releaseWindow(id, preview)
  }

  function releaseWindow(id: string, preview: Preview): void {
    preview.released = true
    preview.abort.abort()
    if (previews.get(id) === preview) previews.delete(id)
    if (!preview.window.isDestroyed()) preview.window.destroy()
  }

  function withPreviewState(snapshot: LocalRdpState): LocalRdpState {
    return {
      ...snapshot,
      channels: snapshot.channels.map(channel => {
        const preview = previews.get(channel.id)
        let previewState: LocalRdpChannel['previewState'] = 'none'
        if (preview && !preview.released && !preview.window.isDestroyed()) {
          previewState = preview.detaching ? 'closing' : preview.connected ? 'attached' : 'opening'
        }
        return { ...channel, previewState }
      }),
    }
  }

  async function state(): Promise<LocalRdpState> {
    if (!supported) return { supported: false, mode: 'desktop-session', busy: false, channels: [] }
    const opened = [...previews].filter(
      ([, preview]) => preview.connected && !preview.window.isDestroyed()
    )
    const snapshot = await host<LocalRdpState>('local-preview/state')
    for (const [id, preview] of opened) {
      if (
        previews.get(id) === preview &&
        !preview.window.isDestroyed() &&
        !snapshot.channels.some(channel => channel.id === id && channel.phase !== 'idle')
      ) {
        releaseWindow(id, preview)
      }
    }
    return withPreviewState(snapshot)
  }

  function detach(id: string, preview: Preview): Promise<void> {
    if (preview.detaching) return preview.detaching
    preview.abort.abort()
    const operation = host('local-preview/detach', { id, requestId: preview.requestId }).then(
      () => {
        preview.released = true
        if (previews.get(id) === preview) previews.delete(id)
      }
    )
    preview.detaching = operation
    void operation.catch(() => {
      if (preview.detaching === operation) preview.detaching = undefined
    })
    return operation
  }

  async function connect(
    id: string,
    owner: BrowserWindow,
    resolution: LocalRdpResolution
  ): Promise<LocalRdpState> {
    const existing = previews.get(id)
    if (existing) {
      if (!existing.window.isDestroyed()) {
        const snapshot = await host<LocalRdpState>('local-preview/state')
        const active = snapshot.channels.some(
          channel => channel.id === id && channel.phase !== 'idle'
        )
        if (active) {
          if (existing.connected) {
            existing.shown = true
            existing.window.show()
            existing.window.focus()
            watchWindows()
          }
          return withPreviewState(snapshot)
        }
        releaseWindow(id, existing)
      } else {
        previews.delete(id)
      }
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
    const preview: Preview = {
      window,
      requestId: randomUUID(),
      abort: new AbortController(),
      shown: false,
      connected: false,
      released: false,
    }
    previews.set(id, preview)
    guardSessionPreviewClose(
      window,
      () => preview.released || appQuitting,
      async () => {
        if (quitPending()) return
        if (!preview.connected) {
          await detach(id, preview)
            .then(() => releaseWindow(id, preview))
            .catch(() => undefined)
          return
        }
        try {
          const { response } = await dialog.showMessageBox(window, {
            type: 'question',
            title: '本地多用户预览',
            message:
              '手动接管时仅断开预览会保留会话；MAS 接管仍按任务与空闲规则收尾。注销会结束该会话中的程序。',
            buttons: ['取消', '仅断开预览', '注销会话'],
            cancelId: 0,
            defaultId: 0,
            signal: nativePromptAbort.signal,
          })
          if (appQuitting || quitPending() || previews.get(id) !== preview) return
          if (response === 1) await detach(id, preview)
          else if (response === 2) {
            await host('local-preview/close', { id, requestId: preview.requestId, mode: 'logoff' })
          } else return
          releaseWindow(id, preview)
        } catch {
          if (!appQuitting && !quitPending() && !window.isDestroyed()) {
            await dialog
              .showMessageBox(window, {
                type: 'warning',
                message: '未能确认本地会话已收尾；预览保留，请确认没有运行或排队任务后重试。',
                signal: nativePromptAbort.signal,
              })
              .catch(() => undefined)
          }
        }
      }
    )
    window.on('closed', () => {
      if (previews.get(id) === preview) previews.delete(id)
      if (!preview.released && !preview.detaching && !appQuitting) {
        void detach(id, preview).catch(() => undefined)
      }
    })
    try {
      const snapshot = await host<LocalRdpState>(
        'local-preview/attach',
        {
          id,
          requestId: preview.requestId,
          hwnd: window.getNativeWindowHandle().readBigUInt64LE().toString(),
          parentPid: process.pid,
          resolution,
        },
        preview.abort.signal
      )
      if (window.isDestroyed()) return state()
      const channel = snapshot.channels.find(item => item.id === id && item.phase === 'connected')
      if (!channel) throw new Error('local_preview_disconnected')
      window.setTitle(`RDP · ${channel.username}`)
      preview.connected = true
      preview.shown = true
      window.show()
      watchWindows()
      return withPreviewState(snapshot)
    } catch (error) {
      const cancelled = preview.abort.signal.aborted
      preview.released = true
      if (previews.get(id) === preview) previews.delete(id)
      if (!window.isDestroyed()) window.destroy()
      if (cancelled) return state()
      throw error
    }
  }

  async function show(id: string): Promise<LocalRdpState> {
    const preview = previews.get(id)
    if (!preview || preview.window.isDestroyed()) {
      const snapshot = await host<LocalRdpState>('local-preview/state')
      const owner = mainWindow()
      if (
        owner &&
        snapshot.channels.some(channel => channel.id === id && channel.phase === 'connected')
      ) {
        return connect(id, owner, '1080p')
      }
      return withPreviewState(snapshot)
    }
    const snapshot = await host<LocalRdpState>('local-preview/state')
    const active = snapshot.channels.some(channel => channel.id === id && channel.phase !== 'idle')
    if (!active) {
      releaseWindow(id, preview)
      return withPreviewState(snapshot)
    }
    if (preview.connected) {
      preview.shown = true
      preview.window.show()
      preview.window.focus()
      watchWindows()
    }
    return withPreviewState(snapshot)
  }

  ipcMain.handle('local-rdp:invoke', async (event, action: unknown, payload: unknown) => {
    const owner = mainWindow()
    if (!owner || !isApplicationWindowSender(event, owner, { allowDevelopment: true })) {
      throw new Error('local_preview_unavailable')
    }
    if (action === 'state') return state()
    if (action === 'modeState') {
      if (!supported) return { supported: false, mode: 'desktop-session' }
      const { mode } = await host<Pick<LocalRdpState, 'mode'>>('local-mode')
      return { supported: true, mode }
    }
    if (!supported) throw new Error('local_preview_unavailable')
    const input = payload && typeof payload === 'object' ? payload : {}
    if (action === 'detect') return host('local-preview/detect')
    if (action === 'saveIni' && 'content' in input && typeof input.content === 'string') {
      return trackSystem(host('local-preview/ini', { content: input.content }, undefined, 120000))
    }
    if (action === 'unlock') {
      return trackSystem(host('local-preview/unlock', {}, undefined, 600000))
    }
    if (action === 'uninstall') {
      return trackSystem(host('local-preview/uninstall', {}, undefined, 600000))
    }
    if (
      action === 'recover' &&
      'transactionId' in input &&
      typeof input.transactionId === 'string'
    ) {
      if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(input.transactionId)) {
        throw new Error('local_preview_input_invalid')
      }
      return trackSystem(
        host('local-preview/recover', { transactionId: input.transactionId }, undefined, 600000)
      )
    }
    if (action === 'scan') return host('local-preview/accounts')
    if (action === 'add') return host('local-preview/accounts', input)
    if (
      action === 'mode' &&
      'mode' in input &&
      'expectedMode' in input &&
      'checkOnly' in input &&
      typeof input.checkOnly === 'boolean'
    ) {
      return host('local-mode', {
        mode: input.mode,
        expectedMode: input.expectedMode,
        checkOnly: input.checkOnly,
      })
    }
    if ('id' in input && typeof input.id === 'string' && input.id.length <= 128) {
      const id = input.id
      if (action === 'startTask') {
        if (
          !id ||
          !('target' in input) ||
          typeof input.target !== 'string' ||
          !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(input.target)
        ) {
          throw new Error('local_preview_input_invalid')
        }
        const stillAllowed = () =>
          !appQuitting &&
          !quitPending() &&
          !owner.isDestroyed() &&
          mainWindow() === owner &&
          isApplicationWindowSender(event, owner, { allowDevelopment: true }) &&
          getBackendOwnership() === 'owned'
        if (!stillAllowed()) throw new Error('local_channel_unavailable')
        const task = await startTemporaryChannelTask(
          host,
          id,
          input.target.toLowerCase(),
          stillAllowed
        )
        if (stillAllowed() && !owner.webContents.isDestroyed())
          owner.webContents.send('desktop-session:tasks-started', [task])
        return task
      }
      if (action === 'connect') {
        const resolution = 'resolution' in input ? input.resolution : '1080p'
        if (!RESOLUTIONS.includes(resolution as LocalRdpResolution)) {
          throw new Error('local_preview_input_invalid')
        }
        return connect(id, owner, resolution as LocalRdpResolution)
      }
      const preview = previews.get(id)
      if (action === 'disconnect') {
        if (preview) {
          await detach(id, preview)
          if (!preview.window.isDestroyed()) {
            preview.released = true
            preview.window.destroy()
          }
        }
        return state()
      }
      if (action === 'show') return show(id)
      if (action === 'control' && preview && 'mode' in input) {
        return withPreviewState(
          await host<LocalRdpState>('local-preview/control-mode', {
            id,
            requestId: preview.requestId,
            mode: input.mode,
          })
        )
      }
    }
    throw new Error('local_preview_input_invalid')
  })

  ipcMain.handle('local-rdp:wait-idle', async event => {
    const owner = mainWindow()
    if (!owner || !isApplicationWindowSender(event, owner, { allowDevelopment: true })) {
      throw new Error('local_preview_unavailable')
    }
    await waitForSystemOperations()
  })

  return {
    get pendingSystemOperations(): boolean {
      return pendingSystem.size > 0
    },
    waitForSystemOperations,
    finalizePreviewForQuit,
  }
}
