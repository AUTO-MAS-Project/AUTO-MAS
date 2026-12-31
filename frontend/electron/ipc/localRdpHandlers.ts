import { app, BrowserWindow, dialog, ipcMain, net } from 'electron'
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
import {
  guardSessionPreviewClose,
  previewHostRequest,
  retirePreviewWindow,
  PreviewReleased,
} from '../services/sessionPreviewClose'
import { desktopSessionControlToken } from '../services/desktopSessionControl'
import { startTemporaryChannelTask } from '../services/temporarySessionTasks'
import { getBackendOwnership, getDevelopmentServerUrl } from '../services/instanceConfig'
import { getAppRoot } from '../services/environmentService'
import {
  resolveLocalRdpComponentRoot,
  resolveRuntimeDirectories,
} from '../services/runtime/launchConfig'
import { createNetRequestFetch } from '../services/onlineAppearanceFetch'
import {
  createLocalRdpComponentService,
  LocalRdpComponentError,
} from '../services/localRdpComponentService'
import type {
  PreviewPrompt,
  PreviewAnswer,
  LocalRdpPreviewPreferences,
  LocalRdpPreviewState,
} from '../services/localRdpPreviewProtocol'
import type {
  ChildSessionState,
  LocalRdpChannel,
  LocalRdpComponentResult,
  LocalRdpResolution,
  LocalRdpState,
} from '../services/localRdpProtocol'

type Preview = {
  window: BrowserWindow
  requestId: string
  abort: AbortController
  resolution: LocalRdpResolution
  username?: string
  shown: boolean
  trayHidden?: boolean
  parked?: boolean
  queue?: Promise<void>
  surface: ReturnType<typeof previewSurface>
  size?: [number, number]
  mode?: LocalRdpChannel['controlMode']
  toolbarBusy?: boolean
  rendererReady?: boolean
  prompt?: PreviewPrompt & { resolve: (choice: PreviewAnswer) => void }
  finishPicker?: () => void
  connected: boolean
  retiring?: boolean
  retryRetiring?: () => void
  submitted?: boolean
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
  confirmInApp?: (owner: BrowserWindow, copy: AppConfirmation) => Promise<boolean | null>,
  tray: { refresh(ensureVisible?: boolean): boolean } = { refresh: () => false },
  componentService?: ReturnType<typeof createLocalRdpComponentService>
): {
  readonly hiddenToTray: boolean
  readonly trayItems: { label: string; click: () => void }[]
  refreshMinimizePreference: () => void
  readonly pendingSystemOperations: boolean
  waitForSystemOperations: () => Promise<void>
  backendExited: () => void
  finalizePreviewForQuit: () => void
} {
  const supported = process.platform === 'win32' && process.arch === 'x64'
  const previews = new Map<string, Preview>()
  let observedState: LocalRdpState | undefined
  const pendingSystem = new Set<Promise<void>>()
  let statusTimer: NodeJS.Timeout | undefined
  let appQuitting = false
  const nativePromptAbort = new AbortController()
  let components = componentService

  function getComponentService(): ReturnType<typeof createLocalRdpComponentService> {
    if (components) return components
    components = createLocalRdpComponentService({
      fetch: createNetRequestFetch(net),
      targetBaseDir: () => resolveLocalRdpComponentRoot(getAppRoot()),
      versionFilePaths: () => {
        const appRoot = getAppRoot()
        const repoRoot = resolveRuntimeDirectories(appRoot).repo ?? join(appRoot, 'repo')
        return [
          join(repoRoot, 'res', 'local-rdp-version.txt'),
          join(appRoot, 'repo', 'res', 'local-rdp-version.txt'),
          join(appRoot, 'res', 'local-rdp-version.txt'),
          ...(process.resourcesPath ? [join(process.resourcesPath, 'local-rdp-version.txt')] : []),
        ]
      },
      assertIdle: async () => {
        if (appQuitting || quitPending()) throw new Error('session_app_transition')
        if (previews.size > 0) throw new Error('local_session_mode_busy')
        try {
          const snapshot = await host<LocalRdpState>('local-preview/state')
          if (
            snapshot.busy ||
            snapshot.channels.some(channel => channel.phase !== 'idle' && channel.phase !== 'error')
          ) {
            throw new Error('local_session_mode_busy')
          }
        } catch (error) {
          if (error instanceof Error && error.message === 'local_session_mode_busy') {
            throw error
          }
          // 后端暂不可达时仍允许从主进程完成组件补齐。
        }
      },
    })
    return components
  }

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
    components?.cancelDownload()
    if (statusTimer) clearTimeout(statusTimer)
    statusTimer = undefined
    // The backend has already finished its session policy. Never ask it again.
    for (const [id, preview] of previews) releaseWindow(id, preview)
  }

  function backendExited(): void {
    for (const [id, preview] of previews) releaseWindow(id, preview)
  }

  function retireWindow(id: string, p: Preview) {
    if (p.retiring || p.released || previews.get(id) !== p) return
    p.retiring = true
    p.shown = false
    if (p.trayHidden) {
      p.trayHidden = false
      tray.refresh()
    }
    cancelPrompt(p)
    p.retryRetiring = retirePreviewWindow(
      p.window,
      () => detach(id, p),
      () => releaseWindow(id, p)
    )
  }

  function waitOnHost<T>(id: string, preview: Preview, work: Promise<T>, owner = preview.window) {
    return previewHostRequest(
      preview.window,
      work,
      desktopMessages[previewLocale(preferences().language)].previewClose,
      () => retireWindow(id, preview),
      owner
    )
  }

  function releaseWindow(id: string, preview: Preview): void {
    if (preview.released) return
    preview.released = true
    preview.abort.abort()
    if (previews.get(id) === preview) previews.delete(id)
    if (preview.trayHidden) tray.refresh()
    if (!preview.window.isDestroyed()) preview.window.destroy()
  }

  function withPreviewState(snapshot: LocalRdpState): LocalRdpState {
    observedState = snapshot
    return {
      ...snapshot,
      channels: snapshot.channels.map(channel => {
        const preview = previews.get(channel.id)
        if (preview) preview.mode = channel.phase === 'connected' ? channel.controlMode : undefined
        let previewState: LocalRdpChannel['previewState'] = 'none'
        if (preview && !preview.released && !preview.window.isDestroyed()) {
          previewState = preview.retiring
            ? 'unconfirmed'
            : preview.detaching
              ? 'closing'
              : preview.connected
                ? 'attached'
                : preview.parked
                  ? 'none'
                  : 'opening'
        }
        return {
          ...channel,
          previewState,
          ...(previewState === 'unconfirmed' ? { retryRequestId: preview!.requestId } : {}),
        }
      }),
    }
  }

  async function state(): Promise<LocalRdpState> {
    if (!supported) return { supported: false, mode: 'desktop-session', busy: false, channels: [] }
    const opened = [...previews]
      .filter(
        ([, preview]) =>
          preview.connected &&
          !preview.queue &&
          !preview.retiring &&
          !preview.detaching &&
          !preview.window.isDestroyed()
      )
      .map(([id, p]) => [id, p, p.requestId] as const)
    const snapshot = await host<LocalRdpState>('local-preview/state')
    for (const [id, preview, requestId] of opened) {
      if (
        previews.get(id) === preview &&
        preview.requestId === requestId &&
        preview.connected &&
        !preview.queue &&
        !preview.retiring &&
        !preview.detaching &&
        !preview.window.isDestroyed() &&
        !snapshot.channels.some(channel => channel.id === id && channel.phase !== 'idle')
      ) {
        // A polling snapshot is not an acknowledgement for an HWND. A stale
        // idle snapshot must never destroy a newly attached task transport.
        void detach(id, preview)
          .then(() => releaseWindow(id, preview))
          .catch(() => undefined)
      }
    }
    return withPreviewState(snapshot)
  }

  function detach(id: string, preview: Preview): Promise<void> {
    if (preview.detaching) return preview.detaching
    const operation = (async () => {
      if (!preview.submitted) {
        preview.abort.abort()
        return
      }
      // /detach cancels an opening attach, then waits for the exact request
      // and its native detach ACK. Do not destroy/abort its carrier locally.
      const result = await host<LocalRdpState & { detachedRequestId?: string }>(
        'local-preview/detach',
        { id, requestId: preview.requestId }
      )
      if (result.detachedRequestId !== preview.requestId)
        throw new Error('local_preview_view_unconfirmed')
      observedState = result
    })()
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

  function askPreview(
    p: Preview,
    kind: PreviewPrompt['kind'],
    risk?: Pick<PreviewPrompt, 'activeTasks' | 'pendingTasks' | 'activeTaskNames'>
  ): Promise<PreviewAnswer> {
    if (!p.shown || p.prompt || !p.rendererReady || p.window.isDestroyed())
      return Promise.resolve('cancel')
    const id = randomUUID()
    return new Promise(resolve => {
      p.prompt = { id, kind, ...risk, resolve }
      p.window.webContents.send('local-rdp:prompt', { id, kind, ...risk })
    })
  }

  function cancelPrompt(p: Preview) {
    p.rendererReady = false
    p.prompt?.resolve('cancel')
    p.prompt = undefined
  }

  // The initial, still-invisible login is cancellable by /detach. Once open,
  // every change of native ownership goes through this window's queue.
  function serialize<T>(p: Preview, work: () => Promise<T>): Promise<T> {
    const result = (p.queue ?? Promise.resolve()).then(work)
    const done = () => {
      if (p.queue === tail) p.queue = undefined
    }
    const tail = result.then(done, done)
    p.queue = tail
    return result
  }

  function reveal(p: Preview) {
    if (!p.shown || p.released || p.retiring || p.window.isDestroyed()) return
    if (p.trayHidden) {
      p.trayHidden = false
      p.window.setSkipTaskbar(false)
      tray.refresh()
    }
    if (p.window.isMinimized()) p.window.restore()
    p.window.show()
    p.window.focus()
    p.surface.show()
    watchWindows()
  }

  function minimizeToTray(p: Preview) {
    if (p.trayHidden || !preferences().minimizeToTray) return
    p.trayHidden = true
    try {
      if (tray.refresh(true)) {
        p.window.setSkipTaskbar(true)
        p.window.hide()
        return
      }
    } catch {
      if (!p.window.isDestroyed()) p.window.setSkipTaskbar(false)
    }
    p.trayHidden = false
    tray.refresh()
  }

  function background(id: string, p: Preview) {
    if (!p.shown || p.retiring || p.released || appQuitting) return
    p.shown = false
    p.surface.suspend()
    if (p.prompt) {
      const pending = p.prompt
      p.prompt = undefined
      pending.resolve('cancel')
      if (!p.window.webContents.isDestroyed())
        p.window.webContents.send('local-rdp:prompt', { kind: 'dismiss', id: pending.id })
    }
    void serialize(p, async () => {
      if (p.released || p.retiring || !p.connected) return
      try {
        await detach(id, p)
        p.detaching = undefined
        p.submitted = p.connected = false
        p.parked = true
      } catch {
        retireWindow(id, p)
      }
    })
  }

  function reopen(id: string, p: Preview): Promise<LocalRdpState> {
    p.shown = true
    return serialize(p, async () => {
      if (p.retiring || p.detaching) {
        p.retryRetiring?.()
        throw new Error('session_preview_closing')
      }
      if (p.released || !p.shown || quitPending() || appQuitting || previews.get(id) !== p)
        return observedState ? withPreviewState(observedState) : state()
      if (p.parked) {
        const previous = p.requestId
        p.requestId = randomUUID()
        p.parked = false
        p.abort = new AbortController()
        return attachWindow(id, p, true, previous)
      }
      const snapshot = await host<LocalRdpState>('local-preview/state')
      if (p.connected && !p.released) {
        if (snapshot.channels.some(c => c.id === id && c.phase !== 'idle')) reveal(p)
        else {
          await waitOnHost(id, p, detach(id, p))
          releaseWindow(id, p)
        }
      }
      return withPreviewState(snapshot)
    })
  }

  async function connect(
    id: string,
    resolution: LocalRdpResolution,
    existingOnly = false
  ): Promise<LocalRdpState> {
    const existing = previews.get(id)
    if (existing && !existing.window.isDestroyed()) return reopen(id, existing)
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
      resolution,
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
    window.on('unresponsive', () => cancelPrompt(preview))
    window.on('minimize', () => {
      background(id, preview)
      if (!preview.retiring && !preview.released && !appQuitting) minimizeToTray(preview)
    })
    window.on('hide', () => background(id, preview))
    const restorePreview = () => {
      if (
        !preview.shown &&
        !preview.trayHidden &&
        !preview.retiring &&
        !preview.released &&
        !appQuitting
      )
        void reopen(id, preview).catch(() => undefined)
    }
    window.on('restore', restorePreview)
    window.on('show', () => {
      if (!preview.trayHidden && !window.isMinimized()) restorePreview()
    })
    guardSessionPreviewClose(
      window,
      () => preview.released || appQuitting,
      () =>
        serialize(preview, async () => {
          if (quitPending() || preview.retiring || preview.released) return
          if (!preview.connected) {
            await waitOnHost(id, preview, detach(id, preview))
              .then(() => releaseWindow(id, preview))
              .catch(() => undefined)
            return
          }
          if (preview.prompt || preview.toolbarBusy) {
            // A modal/toolbar operation must not permanently consume × when its host dies.
            await waitOnHost(id, preview, host<LocalRdpState>('local-preview/state')).catch(
              () => undefined
            )
            return
          }
          const restore = surface.park()
          try {
            const snapshot = await waitOnHost(
              id,
              preview,
              host<LocalRdpState>('local-preview/state')
            )
            const row = snapshot.channels.find(channel => channel.id === id)
            if (previews.get(id) !== preview || !preview.shown) return
            if (!row || row.phase === 'idle') {
              await waitOnHost(id, preview, detach(id, preview))
              releaseWindow(id, preview)
              return
            }
            const risk = {
              activeTasks: row.activeTasks,
              pendingTasks: row.pendingTasks,
              activeTaskNames: row.activeTaskNames,
            }
            const key = previewLocale(preferences().language)
            const labels = messages[key]
            const hints = desktopMessages[key].previewClose
            const options = risk.activeTasks
              ? (['cancel', 'detach'] as const)
              : (['cancel', 'detach', 'logoff'] as const)
            const choice = preview.rendererReady
              ? await askPreview(preview, 'close', risk)
              : options[
                  (
                    await dialog.showMessageBox(window, {
                      type: 'question',
                      title: labels.previewDialog.title,
                      message: risk.activeTasks ? hints.active : labels.logoffWarning,
                      detail: [
                        risk.activeTaskNames?.join(', '),
                        risk.pendingTasks ? hints.pending : '',
                      ]
                        .filter(Boolean)
                        .join('\n'),
                      buttons: options.map(action =>
                        action === 'cancel'
                          ? labels.cancel
                          : action === 'detach'
                            ? labels.disconnect
                            : labels.logoffChannel
                      ),
                      cancelId: 0,
                      defaultId: 0,
                      signal: nativePromptAbort.signal,
                    })
                  ).response
                ]
            if (appQuitting || quitPending() || previews.get(id) !== preview) return
            if (choice === 'detach') await waitOnHost(id, preview, detach(id, preview))
            else if (choice === 'logoff') {
              await waitOnHost(
                id,
                preview,
                host('local-preview/close', { id, requestId: preview.requestId, mode: 'logoff' })
              )
            } else return
            releaseWindow(id, preview)
          } catch (error) {
            if (error instanceof PreviewReleased) return
            if (preview.shown && !appQuitting && !quitPending() && !window.isDestroyed()) {
              if (preview.rendererReady) await askPreview(preview, 'failure')
              else
                await dialog
                  .showMessageBox(window, {
                    type: 'warning',
                    message: messages[previewLocale(preferences().language)].previewDialog.failed,
                    signal: nativePromptAbort.signal,
                  })
                  .catch(() => undefined)
            }
          } finally {
            restore()
          }
        })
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
    } catch (error) {
      releaseWindow(id, preview)
      throw error
    }
    return attachWindow(id, preview, existingOnly)
  }

  async function attachWindow(
    id: string,
    preview: Preview,
    existingOnly: boolean,
    resumeFrom?: string
  ): Promise<LocalRdpState> {
    const { window, surface, resolution } = preview
    try {
      preview.submitted = true
      const snapshot = await host<LocalRdpState & { size?: [number, number] }>(
        'local-preview/attach',
        {
          id,
          requestId: preview.requestId,
          hwnd: surface.handle.toString(),
          parentPid: process.pid,
          ...(existingOnly ? { existingOnly: true, resumeFrom } : {}),
          resolution,
        },
        preview.abort.signal
      )
      // Detach can own the window even while its acknowledgement is in flight.
      if (
        window.isDestroyed() ||
        preview.retiring ||
        preview.detaching ||
        preview.abort.signal.aborted ||
        previews.get(id) !== preview
      )
        return withPreviewState(snapshot)
      const channel = snapshot.channels.find(item => item.id === id && item.phase === 'connected')
      if (!channel) throw new Error('local_preview_disconnected')
      window.setTitle(
        `${messages[previewLocale(preferences().language)].title} · ${channel.username} - AUTO-MAS`
      )
      preview.size = snapshot.size
      preview.mode = channel.controlMode
      preview.connected = true
      preview.username = channel.username
      if (resumeFrom) reveal(preview)
      else {
        preview.shown = true
        window.show()
        surface.show()
        watchWindows()
      }
      return withPreviewState(snapshot)
    } catch (error) {
      if (preview.detaching || preview.retiring || preview.released) {
        if (observedState) return withPreviewState(observedState)
        throw error
      }
      if (existingOnly && error instanceof Error && error.message === 'session_changed') {
        // Even an expired session must acknowledge this specific HWND request.
        try {
          await detach(id, preview)
          releaseWindow(id, preview)
          return observedState ? withPreviewState(observedState) : state()
        } catch {
          retireWindow(id, preview)
          throw error
        }
      }
      if (preview.submitted) {
        // Response loss after a native move is ambiguous. The scoped cleanup
        // owns destruction; an attach exception alone cannot destroy the HWND.
        retireWindow(id, preview)
      } else releaseWindow(id, preview)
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
        return connect(id, resolveResolution(preferences().resolution), true)
      }
      return withPreviewState(snapshot)
    }
    return reopen(id, preview)
  }

  function disconnect(id: string, p: Preview, owner = p.window) {
    return serialize(p, async () => {
      if (p.released || p.retiring) return
      await waitOnHost(id, p, detach(id, p), owner)
      releaseWindow(id, p)
    })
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
    if (action === 'componentStatus') return getComponentService().getStatus()
    if (!supported) throw new Error('local_preview_unavailable')
    if (action === 'downloadComponent') {
      if (appQuitting || quitPending()) throw new Error('session_app_transition')
      const notifyStatus = (status: LocalRdpComponentResult) => {
        const currentOwner = mainWindow()
        if (
          currentOwner &&
          !currentOwner.isDestroyed() &&
          !currentOwner.webContents.isDestroyed()
        ) {
          currentOwner.webContents.send('local-rdp:component-status', status)
        }
      }
      return trackSystem(
        getComponentService()
          .downloadComponent(progress => {
            const currentOwner = mainWindow()
            if (
              currentOwner &&
              !currentOwner.isDestroyed() &&
              !currentOwner.webContents.isDestroyed()
            ) {
              currentOwner.webContents.send('local-rdp:component-progress', progress)
            }
          })
          .then(
            status => {
              notifyStatus({ ...status, outcome: 'installed' })
              return status
            },
            error => {
              const cancelled =
                error instanceof LocalRdpComponentError &&
                error.code === 'local_rdp_component_cancelled'
              notifyStatus({
                ...getComponentService().getStatus(),
                outcome: cancelled ? 'cancelled' : 'failed',
              })
              throw error
            }
          )
      )
    }
    if (action === 'cancelComponentDownload') return getComponentService().cancelDownload()
    const input = payload && typeof payload === 'object' ? payload : {}
    if (action === 'childState') {
      if (getBackendOwnership() !== 'owned') throw new Error('host_unavailable')
      const { enabled, session } = await host<Partial<ChildSessionState>>('local-mode/child')
      if (
        typeof enabled !== 'boolean' ||
        !session ||
        !['none', 'unmanaged', 'connected', 'busy'].includes(session)
      )
        throw new Error('session_mode_unknown')
      return { enabled, session }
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
      if (action === 'retryDetach') {
        const preview = previews.get(id)
        if (preview?.retiring && 'requestId' in input && input.requestId === preview.requestId) {
          preview.retryRetiring?.()
          if (observedState) return withPreviewState(observedState)
        }
        // A stale settings row must never act on a replacement window.
        return state()
      }
      if (previews.get(id)?.retiring && action !== 'show')
        throw new Error('session_preview_closing')
      if (action === 'logoff') {
        const allowed = () =>
          !previews.get(id)?.retiring &&
          !appQuitting &&
          !quitPending() &&
          !owner.isDestroyed() &&
          mainWindow() === owner &&
          isApplicationWindowSender(event, owner, { allowDevelopment: true }) &&
          getBackendOwnership() === 'owned'
        if (!id || !allowed()) throw new Error('local_channel_unavailable')
        // Keep the session token in the main process, including for detached channels.
        const { username, sessionToken, pendingTasks } = await host<{
          username: string
          sessionToken: string
          pendingTasks?: boolean
        }>('local-preview/logoff-target', { id })
        if (!allowed() || !username || !/^[0-9a-f]{32}$/.test(sessionToken))
          throw new Error('session_changed')
        const labels = messages[previewLocale(preferences().language)]
        const copy = {
          title: labels.logoffChannel,
          message: labels.logoffQuestion.replace('{name}', () => username),
          detail: pendingTasks
            ? desktopMessages[previewLocale(preferences().language)].previewClose.pending
            : labels.logoffWarning,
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
        const logoff = async () => {
          if (!allowed() || previews.get(id) !== current) throw new Error('session_changed')
          const snapshot = await host<LocalRdpState>('local-preview/logoff', { id, sessionToken })
          if (current && previews.get(id) === current) releaseWindow(id, current)
          return withPreviewState(snapshot)
        }
        return trackSystem(current ? serialize(current, logoff) : logoff())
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
          !previews.get(id)?.retiring &&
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
          try {
            await disconnect(id, preview, owner)
          } catch (error) {
            if (!(error instanceof PreviewReleased)) throw error
            if (observedState) return withPreviewState(observedState)
            throw new Error('local_preview_view_unconfirmed')
          }
          if (observedState) return withPreviewState(observedState)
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
      !p.retiring &&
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
          activeHint: desktopMessages[key].previewClose.active,
          pendingHint: desktopMessages[key].previewClose.pending,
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
            invalid_device: desktopMessages[key].reasons.invalid_device,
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
          (prompt.kind === 'close' &&
            (choice === 'detach' || (choice === 'logoff' && !prompt.activeTasks))) ||
          (prompt.kind === 'takeover' && choice === 'takeover')
        )
      )
        throw new Error('local_preview_input_invalid')
      p.prompt = undefined
      prompt.resolve(quitPending() ? 'cancel' : choice)
      return
    }
    if (!p.shown || !p.connected || p.toolbarBusy || (p.prompt && action !== 'cancel'))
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
        try {
          await disconnect(id, p)
        } catch (error) {
          if (!(error instanceof PreviewReleased)) throw error
        }
        return
      }
      throw new Error('local_preview_input_invalid')
    } finally {
      p.toolbarBusy = false
    }
  })

  return {
    get hiddenToTray() {
      return [...previews.values()].some(p => p.trayHidden)
    },
    get trayItems() {
      return [...previews]
        .filter(([, p]) => p.trayHidden && !p.retiring)
        .map(([id, p]) => ({
          label:
            messages[previewLocale(preferences().language)].title +
            ' · ' +
            (p.username ?? '').replaceAll('&', '&&'),
          click: () => {
            if (previews.get(id) === p && p.trayHidden) void reopen(id, p).catch(() => undefined)
          },
        }))
    },
    refreshMinimizePreference() {
      for (const p of previews.values()) {
        if (
          p.retiring ||
          p.released ||
          p.shown ||
          p.window.isDestroyed() ||
          (!p.trayHidden && !p.window.isMinimized())
        )
          continue
        if (preferences().minimizeToTray) minimizeToTray(p)
        else if (p.trayHidden) {
          p.window.setSkipTaskbar(false)
          p.window.showInactive()
          p.window.minimize()
          p.trayHidden = false
          tray.refresh()
        }
      }
    },
    get pendingSystemOperations(): boolean {
      return pendingSystem.size > 0
    },
    waitForSystemOperations,
    backendExited,
    finalizePreviewForQuit,
  }
}
