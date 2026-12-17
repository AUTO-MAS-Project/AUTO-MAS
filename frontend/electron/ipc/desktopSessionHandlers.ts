import {
  app,
  BrowserWindow,
  dialog,
  ipcMain,
  screen,
  shell,
  type IpcMainInvokeEvent,
  type MessageBoxOptions,
  type Rectangle,
} from 'electron'
import { join } from 'node:path'
import { readdir, readFile } from 'node:fs/promises'
import AdmZip = require('adm-zip')
import {
  DesktopSessionService,
  type DesktopSessionCloseOutcome,
} from '../services/desktopSessionService'
import { beginMainFeature } from '../services/featureAnalytics'
import {
  MAX_DESKTOP_SESSION_TARGETS,
  desktopSessionDetachLabel,
  type DesktopRdpStatus,
  type DesktopSessionCloseRisk,
  type DesktopSessionConnectResult,
  type DesktopQueueResult,
  type DesktopSessionPrompt,
  type DesktopSessionPromptAction,
  type DesktopSessionPromptContent,
  type DesktopSessionRequest,
} from '../services/desktopSessionProtocol'
import {
  getBackendOwnership,
  getDevelopmentServerUrl,
  getRendererEnvironmentArguments,
} from '../services/instanceConfig'
import { isApplicationWindowSender } from './analyticsHandlers'
import { createHmac } from 'node:crypto'
import { desktopSessionControlToken } from '../services/desktopSessionControl'
import { getLocalApiEndpoint } from './initializationHandlers'
import { normalizeLocale } from '../utils/appLocale'
import desktopSessionMessages from '../services/desktopSessionMessages.json'

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

const PREVIEW_ACCEPT_TIMEOUT_MS = 300_000

const RESOLUTIONS: readonly DesktopSessionRequest['resolution'][] = ['1080p', '1440p', 'primary']

function promptTarget({ label, targetKind, reason }: DesktopQueueResult) {
  return { label, targetKind, reason }
}

const promptActions: Record<DesktopSessionPrompt['kind'], readonly DesktopSessionPromptAction[]> = {
  dispatch: ['split', 'desktop', 'cancel'],
  takeover: ['takeover', 'cancel'],
  close: ['logoff', 'cancel'],
  'close-running': ['detach', 'logoff', 'cancel'],
  'close-idle': ['logoff', 'detach', 'cancel'],
  'close-adopted': ['disconnect', 'logoff', 'cancel'],
  quit: ['logoff', 'cancel'],
  'close-failed': ['acknowledge'],
}

type CloseOutcome = DesktopSessionCloseOutcome | 'cancelled' | 'idle'

interface PendingPrompt {
  data: DesktopSessionPrompt
  ready: boolean
  finish: (action: DesktopSessionPromptAction | null) => void
}

function hasRenderer(window: BrowserWindow | null): window is BrowserWindow {
  return (
    !!window &&
    !window.isDestroyed() &&
    !window.webContents.isDestroyed() &&
    !window.webContents.isCrashed()
  )
}

/** 入口与启动都走同一份校验；区别只在非法请求怎么报告，由调用方决定。 */
function normalizeRequest(input: unknown): DesktopSessionRequest | null {
  if (!input || typeof input !== 'object') return null
  const request = input as Partial<DesktopSessionRequest>
  if (
    !Array.isArray(request.queueIds) ||
    request.queueIds.length > MAX_DESKTOP_SESSION_TARGETS ||
    request.queueIds.some(id => typeof id !== 'string' || !uuid.test(id)) ||
    !RESOLUTIONS.includes(request.resolution as DesktopSessionRequest['resolution'])
  ) {
    return null
  }
  return {
    queueIds: [...new Set(request.queueIds.map(id => id.toLowerCase()))],
    resolution: request.resolution as DesktopSessionRequest['resolution'],
  }
}

function supportsDesktopSession(): boolean {
  return process.platform === 'win32' && process.arch === 'x64' && getBackendOwnership() === 'owned'
}

/** 设置页保存的连接参数；单独启动托管时自动打开的分身沿用它们，非法值回退到默认。 */
export interface DesktopSessionConnectionPreferences {
  minimizeToTray?: boolean
  resolution?: unknown
}

interface DesktopSessionTrayBridge {
  refresh(ensureVisible?: boolean): boolean
}

export function registerDesktopSession(
  getMainWindow: () => BrowserWindow | null,
  icon: string,
  getLanguage: () => unknown,
  getConnectionPreferences: () => DesktopSessionConnectionPreferences = () => ({}),
  tray: DesktopSessionTrayBridge = { refresh: () => false }
) {
  function taskConnectRequest(): DesktopSessionRequest {
    let preferences: DesktopSessionConnectionPreferences = {}
    try {
      preferences = getConnectionPreferences() ?? {}
    } catch {
      // 读不到偏好时按默认参数连接，不挡住任务启动。
    }
    const { resolution } = preferences
    return {
      queueIds: [],
      resolution: RESOLUTIONS.includes(resolution as DesktopSessionRequest['resolution'])
        ? (resolution as DesktopSessionRequest['resolution'])
        : '1080p',
    }
  }
  function labels() {
    const configured = getLanguage()
    return desktopSessionMessages[
      normalizeLocale(typeof configured === 'string' ? configured : app.getLocale())
    ]
  }
  let preview: BrowserWindow | null = null
  let previewLoadFailed = false
  let viewport: Rectangle | null = null
  const pending: DesktopSessionRequest[] = []
  let nextTaskConnectId = 0
  let autoConnect: {
    id: number
    acceptTimer?: ReturnType<typeof setTimeout>
    request: DesktopSessionRequest
    result: Promise<DesktopSessionConnectResult>
    phase: 'waiting-preview' | 'connecting' | 'start-finished'
    finish: (result: DesktopSessionConnectResult) => void
  } | null = null
  let trayHidden = false
  let closeFlight: Promise<CloseOutcome> | null = null
  let promptId = 0
  const prompts = new Map<BrowserWindow, PendingPrompt>()
  const unresponsive = new WeakSet<BrowserWindow>()

  let connectedId: number | null = null
  ipcMain.handle('tool-panel:authorize', (event, base, plugin, activation, page) => {
    const win = getMainWindow()
    if (
      !isApplicationWindowSender(event, win, { allowDevelopment: true }) ||
      !win?.isVisible() ||
      win.isMinimized() ||
      getBackendOwnership() !== 'owned' ||
      base !== getLocalApiEndpoint() ||
      ![plugin, activation, page].every(
        value =>
          typeof value === 'string' &&
          value.length > 0 &&
          value.length <= 256 &&
          !/[\r\n]/.test(value)
      )
    )
      return null
    const issued = Math.floor(Date.now() / 1000).toString()
    const payload = ['local-tool-v1', plugin, activation, page, issued].join('\n')
    return (
      issued + '.' + createHmac('sha256', desktopSessionControlToken).update(payload).digest('hex')
    )
  })
  const service = new DesktopSessionService(
    snapshot => {
      const sid = snapshot.state === 'connected' ? (snapshot.sessionId ?? null) : null
      if (connectedId !== sid) {
        connectedId = sid
        const main = getMainWindow()
        if (hasRenderer(main)) main.webContents.send('desktop-session:connection-changed', sid)
        tray.refresh()
      }
      if (hasRenderer(preview)) preview.webContents.send('desktop-session:state', snapshot)
    },
    tasks => {
      const main = getMainWindow()
      if (hasRenderer(main)) main.webContents.send('desktop-session:tasks-started', tasks)
    }
  )

  function fromPreview(event: IpcMainInvokeEvent): boolean {
    return (
      isApplicationWindowSender(event, preview, { allowDevelopment: true }) &&
      new URL(event.senderFrame!.url).hash === '#/desktop-session'
    )
  }

  function promptOwner(event: IpcMainInvokeEvent): BrowserWindow | null {
    const main = getMainWindow()
    if (isApplicationWindowSender(event, main, { allowDevelopment: true })) return main
    return fromPreview(event) ? preview : null
  }

  function setRendererResponsive(window: BrowserWindow, responsive: boolean) {
    if (!responsive) {
      unresponsive.add(window)
      if (window === preview && autoConnect?.phase === 'waiting-preview') {
        finishAutoConnect('preview_unavailable')
      }
      return
    }
    unresponsive.delete(window)
    if (hasRenderer(window)) window.webContents.send('desktop-session:prompt')
  }

  function showPrompt(
    window: BrowserWindow | null,
    content: DesktopSessionPromptContent
  ): Promise<DesktopSessionPromptAction | null> {
    if (!hasRenderer(window) || unresponsive.has(window)) return Promise.resolve(null)
    if (prompts.has(window)) return Promise.resolve('cancel')

    return new Promise(resolve => {
      const contents = window.webContents
      const cancel = () => finish('cancel')
      const fallback = () => finish(null)
      const finish = (action: DesktopSessionPromptAction | null) => {
        prompts.delete(window)
        window.removeListener('closed', cancel)
        window.removeListener('unresponsive', fallback)
        contents.removeListener('render-process-gone', fallback)
        resolve(action)
        updateWindowState()
      }

      const prompt = { data: { ...content, id: ++promptId }, ready: false, finish }
      prompts.set(window, prompt)
      window.once('closed', cancel)
      window.once('unresponsive', fallback)
      contents.once('render-process-gone', fallback)
      const present = async () => {
        const parked = window !== preview || (await service.parkForPrompt(prompt.data.id))
        if (prompts.get(window) !== prompt) return
        if (!parked) {
          finish(null)
          return
        }
        try {
          prompt.ready = true
          contents.send('desktop-session:prompt')
        } catch {
          finish(null)
        }
      }
      void present()
    })
  }

  ipcMain.handle('desktop-session:prompt:get', event => {
    const owner = promptOwner(event)
    const prompt = owner && prompts.get(owner)
    return prompt?.ready ? prompt.data : null
  })
  ipcMain.handle('desktop-session:prompt:respond', (event, id: unknown, action: unknown) => {
    const owner = promptOwner(event)
    const prompt = owner && prompts.get(owner)
    if (!prompt?.ready || prompt.data.id !== id) return
    const allowed = promptActions[prompt.data.kind].find(candidate => candidate === action)
    if (allowed) prompt.finish(allowed)
  })

  function physicalBounds(): [number, number, number, number] {
    if (!preview || !viewport) throw new Error('preview_unavailable')
    const window = preview.getContentBounds()
    const display = screen.getDisplayMatching(window)
    return [
      Math.round(viewport.x * display.scaleFactor),
      Math.round(viewport.y * display.scaleFactor),
      Math.max(1, Math.round(viewport.width * display.scaleFactor)),
      Math.max(1, Math.round(viewport.height * display.scaleFactor)),
    ]
  }

  function updateBounds() {
    if (preview && viewport) service.position(physicalBounds())
  }

  function updateWindowState() {
    if (!preview || preview.isDestroyed()) return
    // ActiveX 画面在 Web 内容上方，弹窗期间始终移出预览区域。
    if (closeFlight || prompts.has(preview) || trayHidden) service.changeWindow('hidden')
    else service.changeWindow(preview.isMinimized() ? 'minimized' : 'visible')
  }

  function showNativePrompt(window: BrowserWindow | null, options: MessageBoxOptions) {
    return window && !window.isDestroyed()
      ? dialog.showMessageBox(window, options)
      : dialog.showMessageBox(options)
  }

  async function askToClose(
    owner: BrowserWindow | null,
    source: 'window' | 'app' | 'manual',
    risk: DesktopSessionCloseRisk
  ): Promise<DesktopSessionPromptAction> {
    const kind =
      source === 'app'
        ? 'quit'
        : source === 'window' && risk.activeTasks
          ? 'close-running'
          : source === 'window'
            ? 'close-idle'
            : risk.controlMode === 'manual'
              ? 'close-adopted'
              : 'close'
    const action = await showPrompt(owner, { kind, risk })
    if (action !== null) return action
    const text = labels()
    const adopted = kind === 'close-adopted'
    const quitting = kind === 'quit'
    const detail = [
      risk.unmanagedProcesses?.join(', '),
      risk.activeTasks ? text.closeActiveTasksHint : '',
      risk.unmanagedPrograms === null
        ? text.closeUnverifiedPrograms
        : risk.unmanagedPrograms
          ? text.closeUnmanagedProgramsHint
          : '',
    ]
      .filter(Boolean)
      .join('\n')
    const actions = promptActions[kind]
    const actionLabels = {
      disconnect: text.disconnectOnly,
      detach: text[desktopSessionDetachLabel(risk)],
      logoff: quitting
        ? risk.controlMode !== 'mas'
          ? text.quitAdoptedContinue
          : text.quitWithDesktopContinue
        : kind === 'close-running'
          ? text.stopTasksLogoff
          : text.closeLogoff,
      cancel: text.cancel,
    }
    const cancelId = actions.indexOf('cancel')
    const { response } = await showNativePrompt(owner, {
      type: 'warning',
      title: quitting ? text.quitWithDesktopTitle : text.closeTitle,
      message: quitting
        ? risk.controlMode !== 'mas'
          ? text.quitAdoptedQuestion
          : text.quitWithDesktopQuestion
        : adopted
          ? text.closeAdoptedQuestion
          : kind === 'close-running'
            ? text.closeRunningQuestion
            : text.closeQuestion,
      detail,
      buttons: actions.map(action => actionLabels[action as keyof typeof actionLabels]),
      defaultId: adopted || kind === 'close-running' ? 0 : cancelId,
      cancelId,
      noLink: true,
    })
    return actions[response] ?? 'cancel'
  }

  function confirmClose(
    source: 'window' | 'app' | 'task' | 'manual' = 'window'
  ): Promise<CloseOutcome> {
    if (closeFlight) return closeFlight
    const window = preview
    if (window) prompts.get(window)?.finish('cancel')
    closeFlight = (async (): Promise<CloseOutcome> => {
      const main = getMainWindow()
      const owner =
        source === 'app' && main && !main.isDestroyed()
          ? main
          : window && !window.isDestroyed()
            ? window
            : main
      try {
        if (source === 'window' && service.snapshot.state !== 'connected') {
          service.cancelPreviewStart()
          if (window && !window.isDestroyed()) window.destroy()
          return 'closed'
        }
        if (source === 'task') {
          const outcome = await service.close({ logoff: false, onlyIfIdle: true })
          if (outcome !== 'closed') return outcome
        } else {
          let risk: (DesktopSessionCloseRisk & { active: boolean }) | null = null
          if (supportsDesktopSession()) {
            try {
              risk = await service.closeRisk()
            } catch (error) {
              // 前端未持有活跃分身且后端不可达（初始化中或已退出）时，不阻塞应用退出。
              if (source === 'app' && !service.active) return 'closed'
              throw error
            }
          }
          if (risk && (risk.active || (source === 'app' && service.active))) {
            if (owner === preview && preview) {
              showPreview()
            } else if (owner && !owner.isDestroyed()) {
              if (owner.isMinimized()) owner.restore()
              if (!owner.isVisible()) owner.show()
              owner.focus()
            }
            const action = await askToClose(owner, source, risk)
            if (action === 'detach') {
              await service.detach()
            } else if (action === 'disconnect' || action === 'logoff') {
              await service.close({
                logoff: action === 'logoff' && (source !== 'app' || risk.controlMode === 'mas'),
                onlyIfIdle: false,
              })
            } else {
              return 'cancelled'
            }
          } else if (source === 'manual') {
            return 'idle'
          }
        }
      } catch {
        if (source === 'task') return 'unverified'
        finishAutoConnect('cancelled')
        if ((await showPrompt(owner, { kind: 'close-failed' })) === null) {
          const text = labels()
          await showNativePrompt(owner, {
            type: 'error',
            title: text.closeFailedTitle,
            message: text.closeFailed,
          })
        }
        return 'unverified'
      }
      if (window && !window.isDestroyed()) window.destroy()
      return 'closed'
    })().finally(() => {
      closeFlight = null
      updateWindowState()
      resumeAutoConnect()
    })
    updateWindowState()
    return closeFlight
  }

  function resumeAutoConnect() {
    if (!closeFlight && autoConnect?.phase === 'start-finished') {
      finishAutoConnect(service.snapshot.state === 'connected' ? 'connected' : 'failed')
    }
  }

  function finishAutoConnect(result: DesktopSessionConnectResult) {
    if (!autoConnect) return
    const index = pending.indexOf(autoConnect.request)
    if (index >= 0) pending.splice(index, 1)
    clearTimeout(autoConnect.acceptTimer)
    autoConnect.finish(result)
    autoConnect = null
  }

  function loadPreview(window: BrowserWindow) {
    previewLoadFailed = false
    const dev = getDevelopmentServerUrl()
    const load = dev
      ? window.loadURL(`${dev}#/desktop-session`)
      : window.loadFile(join(app.getAppPath(), 'dist', 'index.html'), { hash: '/desktop-session' })
    void load.catch(() => {
      if (preview !== window) return
      previewLoadFailed = true
      finishAutoConnect('failed')
    })
  }

  function showPreview() {
    if (preview && !preview.isDestroyed()) {
      trayHidden = false
      preview.setSkipTaskbar(false)
      if (preview.isMinimized()) preview.restore()
      preview.show()
      preview.focus()
      updateBounds()
      updateWindowState()
      tray.refresh()
      if (previewLoadFailed || !hasRenderer(preview)) loadPreview(preview)
      else if (pending.length) preview.webContents.send('desktop-session:pending')
      return
    }
    viewport = null
    trayHidden = false
    const window = new BrowserWindow({
      title: `${labels().title} - AUTO-MAS`,
      width: 1100,
      height: 735,
      minWidth: 720,
      minHeight: 470,
      icon,
      show: false,
      autoHideMenuBar: true,
      webPreferences: {
        preload: join(__dirname, '..', 'preload.js'),
        contextIsolation: true,
        nodeIntegration: false,
        additionalArguments: getRendererEnvironmentArguments(),
      },
    })
    preview = window
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    window.webContents.on('will-navigate', event => event.preventDefault())
    window.on('page-title-updated', event => event.preventDefault())
    window.on('ready-to-show', () => window.show())
    window.on('close', event => {
      event.preventDefault()
      void confirmClose()
    })
    window.webContents.on('render-process-gone', () => {
      if (preview === window) finishAutoConnect('failed')
    })
    window.on('closed', () => {
      if (preview === window) {
        preview = null
        trayHidden = false
        tray.refresh()
        pending.length = 0
        finishAutoConnect('cancelled')
      }
    })
    window.on('unresponsive', () => setRendererResponsive(window, false))
    window.on('responsive', () => setRendererResponsive(window, true))
    window.on('move', updateBounds)
    window.on('resize', updateBounds)
    window.on('minimize', minimizePreview)
    window.on('restore', () => {
      updateBounds()
      updateWindowState()
    })
    loadPreview(window)
  }

  function minimizePreview() {
    const window = preview
    if (!window || window.isDestroyed()) return
    updateWindowState()
    if (trayHidden || getConnectionPreferences().minimizeToTray !== true) return
    trayHidden = true
    try {
      if (tray.refresh(true)) {
        window.setSkipTaskbar(true)
        window.hide()
        return
      }
    } catch {
      window.setSkipTaskbar(false)
      if (!window.isMinimized()) {
        window.show()
        window.minimize()
      }
    }
    trayHidden = false
    tray.refresh()
  }

  ipcMain.handle('desktop-session:clear-credentials', event =>
    supportsDesktopSession() &&
    isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })
      ? service.clearCredentials()
      : { code: 'invalid_request' }
  )

  ipcMain.handle(
    'desktop-session:supported',
    event =>
      isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true }) &&
      supportsDesktopSession()
  )
  ipcMain.handle('desktop-session:rdp-status', async event => {
    if (
      !isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true }) ||
      !supportsDesktopSession()
    ) {
      throw new Error('entry_unavailable')
    }
    const response = await fetch(getLocalApiEndpoint() + '/internal/execution-session/rdp-status', {
      headers: { 'x-mas-desktop-session': desktopSessionControlToken },
      redirect: 'error',
      signal: AbortSignal.timeout(5000),
    })
    if (!response.ok) throw new Error('rdp_status_unavailable')
    const status = (await response.json()) as DesktopRdpStatus | null
    if (
      !status ||
      !['windows', 'external', 'unknown'].includes(status.ownership) ||
      !['running', 'stopped', 'unknown'].includes(status.service) ||
      !['listening', 'not-listening', 'unknown'].includes(status.listener)
    ) {
      throw new Error('rdp_status_unavailable')
    }
    const { ownership, service, listener } = status
    return { ownership, service, listener }
  })
  ipcMain.handle('desktop-session:logout', event =>
    fromPreview(event) ||
    isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })
      ? confirmClose('manual')
      : 'cancelled'
  )
  ipcMain.handle('desktop-session:open', (event, input: unknown) => {
    if (!isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })) {
      throw new Error('entry_unavailable')
    }
    if (!supportsDesktopSession()) {
      throw new Error('unsupported_environment')
    }
    const request = normalizeRequest(input)
    if (!request) throw new Error('invalid_selection')
    if (closeFlight) throw new Error('busy')
    if (!preview || service.snapshot.state !== 'connected' || request.queueIds.length) {
      pending.push(request)
    }
    showPreview()
  })
  ipcMain.handle(
    'desktop-session:connect-for-task',
    (event): Promise<DesktopSessionConnectResult> => {
      if (
        !isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true }) ||
        !supportsDesktopSession()
      ) {
        return Promise.resolve('failed')
      }
      const request = taskConnectRequest()
      if (closeFlight) return Promise.resolve('cancelled')
      if (autoConnect) return autoConnect.result
      if (preview && unresponsive.has(preview)) return Promise.resolve('preview_unavailable')
      let finish: (result: DesktopSessionConnectResult) => void = () => undefined
      const result = new Promise<DesktopSessionConnectResult>(resolve => {
        finish = resolve
      })
      autoConnect = {
        id: ++nextTaskConnectId,
        request,
        result,
        finish,
        phase: 'waiting-preview',
        acceptTimer: setTimeout(
          () => finishAutoConnect('preview_unavailable'),
          PREVIEW_ACCEPT_TIMEOUT_MS
        ),
      }
      pending.push(request)
      try {
        showPreview()
      } catch {
        finishAutoConnect('failed')
      }
      return result
    }
  )
  ipcMain.handle('desktop-session:cancel-task-connect', (event, id: unknown) => {
    if (fromPreview(event) && autoConnect && autoConnect.id === id) finishAutoConnect('cancelled')
  })
  ipcMain.handle('desktop-session:check', event => (fromPreview(event) ? service.check() : null))
  ipcMain.handle('desktop-session:repair', (event, approved: unknown) =>
    fromPreview(event) ? service.repair(approved) : 'invalid_request'
  )
  ipcMain.handle('desktop-session:pending', event => {
    if (!fromPreview(event)) return null
    const request = pending.shift()
    if (!request) return null
    return request === autoConnect?.request
      ? { ...request, forTask: true, taskConnectId: autoConnect.id }
      : { ...request, forTask: false }
  })
  ipcMain.handle('desktop-session:start', async (event, input: unknown) => {
    // 先确认来源，再做任何解析：fromPreview 之外的调用方拿不到校验细节。
    if (!fromPreview(event) || !preview) return { code: 'invalid_request', queues: [] }
    const id = (input as { taskConnectId?: unknown } | null)?.taskConnectId
    const taskConnect = id === undefined ? null : autoConnect
    if (id !== undefined && (!taskConnect || id !== taskConnect.id)) {
      return { code: 'preview_unavailable', queues: [] }
    }
    if (closeFlight) {
      if (taskConnect) {
        // 预览已取走请求，但本次启动没有进入服务，退出取消也无法恢复它。
        finishAutoConnect('cancelled')
        return { queues: [] }
      }
      return { code: 'busy', queues: [] }
    }
    const window = preview
    const request = normalizeRequest(input)
    if (!request) return { code: 'invalid_request', queues: [] }
    const start = service.start(
      request,
      window.getNativeWindowHandle().readBigUInt64LE(),
      physicalBounds(),
      {
        confirmTaskDispatch: async ({ desktop, main }) => {
          if (closeFlight) return 'cancel'
          const action = await showPrompt(window, {
            kind: 'dispatch',
            desktop: desktop.map(promptTarget),
            main: main.map(promptTarget),
          })
          if (action === null) return null
          return action === 'split' || action === 'desktop' ? action : 'cancel'
        },
      },
      Boolean(taskConnect) || request.queueIds.length > 0
    )
    if (taskConnect) {
      clearTimeout(taskConnect.acceptTimer)
      taskConnect.acceptTimer = undefined
      taskConnect.phase = 'connecting'
    }
    const result = await start
    if (!taskConnect || autoConnect !== taskConnect) return result

    if (!result.code) {
      taskConnect.phase = 'start-finished'
      resumeAutoConnect()
    } else if (result.code === 'takeover_cancelled' || result.code === 'login_cancelled') {
      finishAutoConnect('cancelled')
    } else {
      finishAutoConnect('failed')
    }
    return result
  })
  ipcMain.handle('desktop-session:control-mode', (event, mode: unknown) => {
    if (!fromPreview(event) || (mode !== 'mas' && mode !== 'manual')) {
      return { code: 'invalid_request' }
    }
    if (closeFlight) return { code: 'busy' }
    return service.setControlMode(mode)
  })
  ipcMain.on('desktop-session:bounds', (event, bounds: Rectangle) => {
    if (!fromPreview(event) || !bounds || !preview) return
    if (![bounds.x, bounds.y, bounds.width, bounds.height].every(Number.isSafeInteger)) return
    const { width, height } = preview.getContentBounds()
    if (
      bounds.x < 0 ||
      bounds.y < 0 ||
      bounds.width < 1 ||
      bounds.height < 1 ||
      bounds.x + bounds.width > width + 2 ||
      bounds.y + bounds.height > height + 2
    )
      return
    viewport = bounds
    updateBounds()
  })
  ipcMain.on('desktop-session:show-preview', event => {
    if (
      connectedId !== null &&
      preview &&
      isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })
    ) {
      showPreview()
    }
  })
  ipcMain.on('desktop-session:volume', (event, volume: unknown) => {
    if (
      fromPreview(event) &&
      Number.isInteger(volume) &&
      Number(volume) >= 0 &&
      Number(volume) <= 100
    ) {
      service.changeVolume(Number(volume))
    }
  })
  ipcMain.handle('desktop-session:logs', event =>
    fromPreview(event) && service.logFolder ? shell.openPath(service.logFolder) : ''
  )
  ipcMain.handle('desktop-session:export-logs', async event => {
    const window = preview
    const folder = service.logFolder
    if (!fromPreview(event) || !window || !folder) return false
    const operation = beginMainFeature('diagnostic_export_finished')
    let outcome: 'success' | 'failure' | 'cancelled' = 'failure'
    try {
      const { canceled, filePath } = await dialog.showSaveDialog(window, {
        title: labels().exportLogs,
        defaultPath: 'auto-mas-desktop-session-logs.zip',
        filters: [{ name: 'ZIP', extensions: ['zip'] }],
      })
      if (canceled || !filePath) {
        outcome = 'cancelled'
        return false
      }
      const zip = new AdmZip()
      const files = (await readdir(folder, { withFileTypes: true })).filter(
        file => file.isFile() && /^(host|control)\.log(\.[1-4])?$/.test(file.name)
      )
      for (const file of files) zip.addFile(file.name, await readFile(join(folder, file.name)))
      await zip.writeZipPromise(filePath)
      outcome = 'success'
      return true
    } finally {
      operation.finish({ outcome, bundle_kind: 'logs', script_type: 'none', incomplete: 'unknown' })
    }
  })

  return {
    get active() {
      return preview !== null || service.active
    },
    get hiddenToTray() {
      return trayHidden
    },
    get canShowPreview() {
      return !!preview && (trayHidden || connectedId !== null)
    },
    get showPreviewLabel() {
      return labels().showPreview
    },
    showPreview,
    refreshMinimizePreference() {
      if (!preview || preview.isDestroyed()) return
      if (trayHidden && getConnectionPreferences().minimizeToTray !== true) {
        preview.setSkipTaskbar(false)
        preview.show()
        preview.minimize()
        trayHidden = false
        tray.refresh()
        updateWindowState()
      } else if (preview.isMinimized()) {
        minimizePreview()
      }
    },
    closeForAppQuit: async () => (await confirmClose('app')) === 'closed',
    setRendererResponsive,
  }
}
