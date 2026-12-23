import { app, BrowserWindow, dialog, ipcMain } from 'electron'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import type { AppConfirmation } from '../services/desktopSessionProtocol'
import messages from '../services/localRdpMessages.json'
import desktopMessages from '../services/desktopSessionMessages.json'
import { previewSurface } from '../services/localPreviewSurface'
import { randomUUID } from 'node:crypto'
import { getLocalApiEndpoint } from './initializationHandlers'
import { isApplicationWindowSender } from './analyticsHandlers'
import { createSessionPreviewWindow } from '../services/sessionPreviewWindow'
import { guardSessionPreviewClose } from '../services/sessionPreviewClose'
import { desktopSessionControlToken } from '../services/desktopSessionControl'
import { startTemporaryChannelTask } from '../services/temporarySessionTasks'
import { getBackendOwnership, getDevelopmentServerUrl } from '../services/instanceConfig'
import type {
  PreviewPrompt,
  PreviewAnswer,
  LocalRdpPreviewPreferences,
  LocalRdpPreviewState,
} from '../services/localRdpPreviewProtocol'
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
  surface: ReturnType<typeof previewSurface>
  size?: [number, number]
  mode?: LocalRdpChannel['controlMode']
  toolbarBusy?: boolean
  rendererReady?: boolean
  prompt?: PreviewPrompt & { resolve: (choice: PreviewAnswer) => void }
  finishPicker?: () => void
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
  quitPending: () => boolean = () => false,
  preferences: () => LocalRdpPreviewPreferences = () => ({}),
  icon?: string,
  confirmInApp?: (owner: BrowserWindow, copy: AppConfirmation) => Promise<boolean | null>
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
        if (preview) preview.mode = channel.phase === 'connected' ? channel.controlMode : undefined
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

  const toolbarPath = join(__dirname, '../../dist/local-rdp-preview.html')
  const devServer = getDevelopmentServerUrl()
  const toolbarUrl = devServer
    ? new URL('local-rdp-preview.html', devServer).href
    : pathToFileURL(toolbarPath).href

  function previewLocale(language: unknown) {
    const locale =
      typeof language === 'string' && language !== 'system' ? language : app.getLocale()
    const keys = Object.keys(messages) as (keyof typeof messages)[]
    return (
      keys.find(k => k === locale) ??
      keys.find(k => k.split('-')[0] === locale.split('-')[0]) ??
      'en-US'
    )
  }

  function askPreview(p: Preview, kind: PreviewPrompt['kind']): Promise<PreviewAnswer> {
    if (p.prompt || !p.rendererReady || p.window.isDestroyed()) return Promise.resolve('cancel')
    const id = randomUUID()
    return new Promise(resolve => {
      p.prompt = { id, kind, resolve }
      p.window.webContents.send('local-rdp:prompt', { id, kind })
    })
  }

  function cancelPrompt(p: Preview) {
    p.rendererReady = false
    p.prompt?.resolve('cancel')
    p.prompt = undefined
  }

  function reveal(preview: Preview) {
    preview.shown = true
    if (preview.window.isMinimized()) preview.window.restore()
    preview.window.show()
    preview.window.focus()
    watchWindows()
  }

  async function connect(id: string, resolution: LocalRdpResolution): Promise<LocalRdpState> {
    const existing = previews.get(id)
    if (existing) {
      if (!existing.window.isDestroyed()) {
        const snapshot = await host<LocalRdpState>('local-preview/state')
        const active = snapshot.channels.some(
          channel => channel.id === id && channel.phase !== 'idle'
        )
        if (active) {
          if (existing.connected) reveal(existing)
          return withPreviewState(snapshot)
        }
        releaseWindow(id, existing)
      } else {
        previews.delete(id)
      }
    }
    const window = createSessionPreviewWindow('AUTO-MAS · RDP', icon, {
      sandbox: true,
      preload: join(__dirname, '../localRdpPreviewPreload.js'),
    })
    window.setMenu(null)
    let surface: Preview['surface']
    try {
      surface = previewSurface(window)
    } catch (error) {
      window.destroy()
      throw new Error('local_preview_window_invalid', { cause: error })
    }
    const preview: Preview = {
      surface,
      window,
      requestId: randomUUID(),
      abort: new AbortController(),
      shown: false,
      connected: false,
      released: false,
    }
    previews.set(id, preview)
    window.webContents.on('render-process-gone', () => cancelPrompt(preview))
    window.webContents.on('did-start-loading', () => cancelPrompt(preview))
    window.once('closed', () => cancelPrompt(preview))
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
        if (preview.prompt || preview.toolbarBusy) return
        const restore = surface.park()
        try {
          // Only use a native prompt if the sandboxed preview has not initialized or crashed.
          const choice = preview.rendererReady
            ? await askPreview(preview, 'close')
            : (['cancel', 'detach', 'logoff'] as const)[
                (
                  await dialog.showMessageBox(window, {
                    type: 'question',
                    title: '本地多用户预览',
                    message:
                      '手动接管时仅断开预览会保留会话；MAS 接管仍按任务与空闲规则收尾。注销会结束该会话中的程序。',
                    buttons: ['取消', '仅断开预览', '注销会话'],
                    cancelId: 0,
                    defaultId: 0,
                    signal: nativePromptAbort.signal,
                  })
                ).response
              ]
          if (appQuitting || quitPending() || previews.get(id) !== preview) return
          if (choice === 'detach') await detach(id, preview)
          else if (choice === 'logoff') {
            await host('local-preview/close', { id, requestId: preview.requestId, mode: 'logoff' })
          } else return
          releaseWindow(id, preview)
        } catch {
          if (!appQuitting && !quitPending() && !window.isDestroyed()) {
            if (preview.rendererReady) await askPreview(preview, 'failure')
            else
              await dialog
                .showMessageBox(window, {
                  type: 'warning',
                  message: '未能确认本地会话已收尾；预览保留，请确认没有运行或排队任务后重试。',
                  signal: nativePromptAbort.signal,
                })
                .catch(() => undefined)
          }
        } finally {
          restore()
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
      if (devServer) await window.loadURL(toolbarUrl)
      else await window.loadFile(toolbarPath)
      if (
        previews.get(id) !== preview ||
        preview.abort.signal.aborted ||
        appQuitting ||
        quitPending()
      )
        throw new Error('session_app_transition')
      const snapshot = await host<LocalRdpState & { size?: [number, number] }>(
        'local-preview/attach',
        {
          id,
          requestId: preview.requestId,
          hwnd: surface.handle.toString(),
          parentPid: process.pid,
          resolution,
        },
        preview.abort.signal
      )
      // Detach can own the window even while its acknowledgement is in flight.
      if (window.isDestroyed() || preview.abort.signal.aborted || previews.get(id) !== preview)
        return state()
      const channel = snapshot.channels.find(item => item.id === id && item.phase === 'connected')
      if (!channel) throw new Error('local_preview_disconnected')
      window.setTitle(
        `${messages[previewLocale(preferences().language)].title} · ${channel.username} - AUTO-MAS`
      )
      preview.size = snapshot.size
      preview.mode = channel.controlMode
      preview.connected = true
      preview.shown = true
      window.show()
      surface.show()
      watchWindows()
      return withPreviewState(snapshot)
    } catch (error) {
      const cancelled = preview.abort.signal.aborted
      preview.abort.abort()
      preview.released = true
      if (previews.get(id) === preview) previews.delete(id)
      if (!window.isDestroyed()) window.destroy()
      if (cancelled) return state()
      throw error
    }
  }

  function resolveResolution(value: unknown): LocalRdpResolution {
    return RESOLUTIONS.includes(value as LocalRdpResolution)
      ? (value as LocalRdpResolution)
      : '1080p'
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
        return connect(id, resolveResolution(preferences().resolution))
      }
      return withPreviewState(snapshot)
    }
    const snapshot = await host<LocalRdpState>('local-preview/state')
    const active = snapshot.channels.some(channel => channel.id === id && channel.phase !== 'idle')
    if (!active) {
      releaseWindow(id, preview)
      return withPreviewState(snapshot)
    }
    if (preview.connected) reveal(preview)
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
    if (action === 'childState') {
      if (getBackendOwnership() !== 'owned') throw new Error('host_unavailable')
      const result = await host<{ enabled?: boolean }>('local-mode/child')
      if (typeof result.enabled !== 'boolean') throw new Error('session_mode_unknown')
      return { enabled: result.enabled }
    }
    if (action === 'disableChildForSwitch' || action === 'enableChild') {
      if (!('expectedMode' in input) || input.expectedMode !== 'desktop-session') {
        throw new Error('local_preview_input_invalid')
      }
      if (appQuitting || quitPending()) throw new Error('session_app_transition')
      if (getBackendOwnership() !== 'owned') throw new Error('host_unavailable')
      if (action === 'enableChild') {
        return trackSystem(
          host<{ enabled?: boolean }>('local-mode/enable-child', {
            expectedMode: input.expectedMode,
          }).then(result => {
            if (result.enabled !== true) throw new Error('child_session_enable_failed')
            return { enabled: true }
          })
        )
      }
      return trackSystem(
        host<{ disabled?: boolean }>('local-mode/disable-child', {
          expectedMode: input.expectedMode,
        }).then(result => {
          if (result.disabled !== true) throw new Error('child_session_disable_failed')
          return { disabled: true }
        })
      )
    }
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
      if (action === 'logoff') {
        const allowed = () =>
          !appQuitting &&
          !quitPending() &&
          !owner.isDestroyed() &&
          mainWindow() === owner &&
          isApplicationWindowSender(event, owner, { allowDevelopment: true }) &&
          getBackendOwnership() === 'owned'
        if (!id || !allowed()) throw new Error('local_channel_unavailable')
        // Keep the session token in the main process, including for detached channels.
        const { username, sessionToken } = await host<{ username: string; sessionToken: string }>(
          'local-preview/logoff-target',
          { id }
        )
        if (!allowed() || !username || !/^[0-9a-f]{32}$/.test(sessionToken))
          throw new Error('session_changed')
        const labels = messages[previewLocale(preferences().language)]
        const copy = {
          title: labels.logoffChannel,
          message: labels.logoffQuestion.replace('{name}', () => username),
          detail: labels.logoffWarning,
          cancel: labels.cancel,
          confirm: labels.logoffChannel,
          danger: true,
        }
        let approved = await confirmInApp?.(owner, copy)
        if (!allowed()) throw new Error('local_channel_unavailable')
        if (approved == null) {
          const { response } = await dialog.showMessageBox(owner, {
            type: 'warning',
            title: copy.title,
            message: copy.message,
            detail: copy.detail,
            buttons: [copy.cancel, copy.confirm],
            cancelId: 0,
            defaultId: 0,
            noLink: true,
            signal: nativePromptAbort.signal,
          })
          approved = response === 1
        }
        if (!allowed()) throw new Error('local_channel_unavailable')
        if (!approved) return state()
        const current = previews.get(id)
        const snapshot = await trackSystem(
          host<LocalRdpState>('local-preview/logoff', { id, sessionToken })
        )
        if (current && previews.get(id) === current) releaseWindow(id, current)
        return withPreviewState(snapshot)
      }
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
        return connect(id, resolution as LocalRdpResolution)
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

  ipcMain.handle('local-rdp:open-for-task', async (event, id: unknown, options: unknown) => {
    const owner = mainWindow()
    if (
      !owner ||
      !isApplicationWindowSender(event, owner, { allowDevelopment: true }) ||
      !supported ||
      typeof id !== 'string' ||
      !id ||
      id.length > 128 ||
      appQuitting ||
      quitPending()
    ) {
      return
    }
    const silent = Boolean(
      options && typeof options === 'object' && (options as { silent?: unknown }).silent === true
    )
    if (silent) {
      if (!owner.isDestroyed() && owner.isVisible() && !owner.isMinimized()) {
        owner.minimize()
      }
      return
    }
    await show(id)
  })

  ipcMain.handle('local-rdp:toolbar', async (event, action: unknown, value?: unknown) => {
    const owner = mainWindow()
    const bound = [...previews].find(([, p]) => p.window.webContents === event.sender)
    if (!bound || !owner || owner.isDestroyed()) throw new Error('local_preview_unavailable')
    const [id, p] = bound
    const allowed = () =>
      previews.get(id) === p &&
      !p.released &&
      !p.detaching &&
      !p.window.isDestroyed() &&
      !p.window.webContents.isDestroyed() &&
      event.senderFrame === p.window.webContents.mainFrame &&
      event.senderFrame?.url === toolbarUrl &&
      mainWindow() === owner &&
      !owner.isDestroyed() &&
      !appQuitting &&
      (action === 'answer' || !quitPending()) &&
      getBackendOwnership() === 'owned'
    if (!allowed()) throw new Error('local_preview_unavailable')
    if (action === 'state') {
      p.rendererReady = true
      const { language, themeMode, themeColor } = preferences()
      const key = previewLocale(language)
      const {
        previewMas,
        controlManual,
        switchToMas,
        switchToManual,
        runOnce,
        disconnect,
        chooseTask,
        cancel,
        taskFailed,
        previewConnected,
        channelIdle,
        detecting,
      } = messages[key]
      return {
        size: p.size,
        mode: p.connected ? p.mode : undefined,
        locale: key,
        themeMode: themeMode === 'light' || themeMode === 'dark' ? themeMode : 'system',
        themeColor: typeof themeColor === 'string' ? themeColor : 'blue',
        labels: {
          dialog: messages[key].previewDialog,
          controlFailed: messages[key].controlFailed,
          logoffWarning: messages[key].logoffWarning,
          logoffChannel: messages[key].logoffChannel,
          controlMas: previewMas,
          controlManual,
          switchToMas,
          switchToManual,
          runOnce,
          disconnect,
          chooseTask,
          cancel,
          taskFailed,
          taskErrors: {
            ...desktopMessages[key].dispatchReasons,
            plugin_unavailable: desktopMessages[key].reasons.plugin_unavailable,
            unsupported_target: messages[key].taskUnsupported,
            target_missing: messages[key].taskMissing,
            local_channel_unavailable: messages[key].taskChannelUnavailable,
          },
          channelConnected: previewConnected,
          channelIdle,
          detecting,
        },
      } satisfies LocalRdpPreviewState
    }
    if (action === 'bounds') {
      if (!p.surface.setViewport(value)) throw new Error('local_preview_input_invalid')
      return
    }
    if (action === 'answer') {
      const prompt = p.prompt
      if (
        !prompt ||
        !value ||
        typeof value !== 'object' ||
        !('id' in value) ||
        value.id !== prompt.id ||
        !('choice' in value)
      )
        throw new Error('local_preview_input_invalid')
      const choice = value.choice
      if (
        !(
          choice === 'cancel' ||
          (prompt.kind === 'close' && (choice === 'detach' || choice === 'logoff')) ||
          (prompt.kind === 'takeover' && choice === 'takeover')
        )
      )
        throw new Error('local_preview_input_invalid')
      p.prompt = undefined
      prompt.resolve(quitPending() ? 'cancel' : choice)
      return
    }
    if (!p.connected || p.toolbarBusy || (p.prompt && action !== 'cancel'))
      throw new Error('local_channel_unavailable')
    p.toolbarBusy = true
    try {
      if (action === 'cancel') {
        p.finishPicker?.()
        p.finishPicker = undefined
        return
      }
      if (action === 'tasks') {
        if (!p.finishPicker) p.finishPicker = p.surface.park()
        try {
          const { targets } = await host<{ targets: { value: string; label: string }[] }>(
            'local-preview/task-options'
          )
          if (!allowed()) throw new Error('local_channel_unavailable')
          return targets
        } catch (error) {
          p.finishPicker?.()
          p.finishPicker = undefined
          throw error
        }
      }
      if (
        action === 'run' &&
        p.finishPicker &&
        typeof value === 'string' &&
        /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
      ) {
        const task = await startTemporaryChannelTask(host, id, value.toLowerCase(), allowed)
        if (allowed() && !owner.webContents.isDestroyed())
          owner.webContents.send('desktop-session:tasks-started', [task])
        return
      }
      if (action === 'control' && (value === 'mas' || value === 'manual') && p.mode) {
        const change = (confirmAdopted = false) =>
          host<LocalRdpState>('local-preview/control-mode', {
            id,
            requestId: p.requestId,
            mode: value,
            ...(confirmAdopted ? { confirmAdopted: true } : {}),
          })
        let snapshot: LocalRdpState
        try {
          snapshot = await change()
        } catch (error) {
          if (
            value !== 'mas' ||
            !(error instanceof Error) ||
            error.message !== 'local_session_not_owned' ||
            !allowed()
          )
            throw error
          const restore = p.surface.park()
          try {
            if ((await askPreview(p, 'takeover')) !== 'takeover' || !allowed()) return
            snapshot = await change(true)
          } finally {
            restore()
          }
        }
        if (!allowed()) throw new Error('local_preview_unavailable')
        withPreviewState(snapshot)
        if (
          !snapshot.channels.some(
            channel =>
              channel.id === id && channel.phase === 'connected' && channel.controlMode === value
          )
        )
          throw new Error('local_preview_control_unconfirmed')
        return p.mode
      }
      if (action === 'detach') {
        await detach(id, p)
        releaseWindow(id, p)
        return
      }
      throw new Error('local_preview_input_invalid')
    } finally {
      p.toolbarBusy = false
    }
  })

  return {
    get pendingSystemOperations(): boolean {
      return pendingSystem.size > 0
    },
    waitForSystemOperations,
    finalizePreviewForQuit,
  }
}
