import { desktopSessionBlock } from '../services/desktopSessionBlock'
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
import {
  DesktopSessionService,
  type DesktopSessionCloseOutcome,
} from '../services/desktopSessionService'
import {
  MAX_DESKTOP_SESSION_TARGETS,
  desktopSessionDetachLabel,
  type DesktopRdpStatus,
  type DesktopSessionCloseRisk,
  type DesktopSessionConnectResult,
  type DesktopQueueResult,
  type AppConfirmation,
  type DesktopSessionPrompt,
  type DesktopSessionPromptAction,
  type DesktopSessionPromptContent,
  type DesktopSessionQuitConsent,
  type DesktopSessionRequest,
  type DesktopSessionSnapshot,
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
import { createSessionPreviewWindow } from '../services/sessionPreviewWindow'
import {
  guardSessionPreviewClose,
  previewHostRequest,
  retirePreviewWindow,
  PreviewReleased,
} from '../services/sessionPreviewClose'
import { normalizeLocale } from '../utils/appLocale'
import desktopSessionMessages from '../services/desktopSessionMessages.json'

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

const PREVIEW_ACCEPT_TIMEOUT_MS = 300_000

const RESOLUTIONS: readonly DesktopSessionRequest['resolution'][] = ['1080p', '1440p', 'primary']

function promptTarget({ label, targetKind, reason }: DesktopQueueResult) {
  return { label, targetKind, reason }
}

const promptActions: Record<DesktopSessionPrompt['kind'], readonly DesktopSessionPromptAction[]> = {
  confirmation: ['confirm', 'cancel'],
  dispatch: ['split', 'desktop', 'cancel'],
  takeover: ['takeover', 'cancel'],
  close: ['logoff', 'cancel'],
  'close-running': ['detach', 'cancel'],
  'close-idle': ['logoff', 'detach', 'cancel'],
  'close-adopted': ['detach', 'logoff', 'cancel'],
  quit: ['exit-only', 'logoff', 'cancel'],
  'close-failed': ['acknowledge'],
}

type CloseOutcome = DesktopSessionCloseOutcome | 'cancelled' | 'idle'

interface PendingPrompt {
  data: DesktopSessionPrompt
  ready: boolean
  deliveryTimer?: ReturnType<typeof setTimeout>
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
  let temporaryRequestOffered = false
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
  let silentHidden = false
  let closeFlight: Promise<CloseOutcome> | null = null
  let signingOut: BrowserWindow | null = null
  let quitConsent: Promise<DesktopSessionQuitConsent> | null = null
  let retiring: BrowserWindow | null = null
  let retryRetiring: (() => void) | undefined
  let retiringNotice: Promise<unknown> | undefined
  let previewFinalized = false
  const nativePromptAbort = new AbortController()
  let promptId = 0
  const prompts = new Map<BrowserWindow, PendingPrompt>()
  let nativePromptCount = 0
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
  function publishPreviewState(snapshot: DesktopSessionSnapshot) {
    if (!hasRenderer(preview)) return
    // 注销期间的状态轮询不能提前撤掉进度提示，也不能影响下一扇预览窗。
    preview.webContents.send(
      'desktop-session:state',
      signingOut === preview ? { ...snapshot, closing: true } : snapshot
    )
  }
  const service = new DesktopSessionService(
    snapshot => {
      if (snapshot.pendingReboot && autoConnect?.phase === 'waiting-preview')
        finishAutoConnect('failed')
      const sid = snapshot.state === 'connected' ? (snapshot.sessionId ?? null) : null
      if (connectedId !== sid) {
        connectedId = sid
        const main = getMainWindow()
        if (hasRenderer(main)) main.webContents.send('desktop-session:connection-changed', sid)
        tray.refresh()
      }
      publishPreviewState(snapshot)
      // An in-flight attach can finish after a confirmation was opened.
      if (sid !== null && snapshot.windowState === 'visible' && shouldParkPreview())
        updateWindowState()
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

  function getPreviewOwner(event: IpcMainInvokeEvent): BrowserWindow | null {
    return !retiring && fromPreview(event) ? preview : null
  }

  function promptOwner(event: IpcMainInvokeEvent): BrowserWindow | null {
    const main = getMainWindow()
    if (isApplicationWindowSender(event, main, { allowDevelopment: true })) return main
    return getPreviewOwner(event)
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
    if (previewFinalized) return Promise.resolve('cancel')
    if (!hasRenderer(window) || unresponsive.has(window)) return Promise.resolve(null)
    if (prompts.has(window)) return Promise.resolve('cancel')

    return new Promise(resolve => {
      const contents = window.webContents
      const cancel = () => finish('cancel')
      const fallback = () => finish(null)
      const finish = (action: DesktopSessionPromptAction | null) => {
        if (prompts.get(window) !== prompt) return
        clearTimeout(prompt.deliveryTimer)
        prompts.delete(window)
        window.removeListener('closed', cancel)
        window.removeListener('unresponsive', fallback)
        contents.removeListener('render-process-gone', fallback)
        resolve(action)
        updateWindowState()
      }

      const prompt: PendingPrompt = { data: { ...content, id: ++promptId }, ready: false, finish }
      prompts.set(window, prompt)
      window.once('closed', cancel)
      window.once('unresponsive', fallback)
      contents.once('render-process-gone', fallback)
      const present = async () => {
        const parked =
          !preview ||
          (await (window === preview && ['close-idle', 'close-running'].includes(content.kind)
            ? previewHostRequest(
                window,
                service.parkForPrompt('confirmation'),
                labels().previewClose,
                () => retireWindow(window)
              ).catch(() => false)
            : service.parkForPrompt(content.kind === 'dispatch' ? 'dispatch' : 'confirmation')))
        if (prompts.get(window) !== prompt) {
          // A late acknowledgement must not strand a cancelled prompt's preview off-screen.
          updateWindowState()
          return
        }
        if (!parked) {
          finish(null)
          return
        }
        try {
          prompt.ready = true
          // Early startup can finish loading HTML before the Vue shell is usable.
          // Limit delivery time only. Once read, the user can take as long as needed.
          if (['confirmation', 'close-running', 'close-idle'].includes(content.kind))
            prompt.deliveryTimer = setTimeout(fallback, 5000)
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
    if (!prompt?.ready) return null
    clearTimeout(prompt.deliveryTimer)
    return prompt.data
  })
  ipcMain.handle('desktop-session:prompt:respond', (event, id: unknown, action: unknown) => {
    const owner = promptOwner(event)
    const prompt = owner && prompts.get(owner)
    if (!prompt?.ready || prompt.data.id !== id) return
    const allowed = promptActions[prompt.data.kind].find(candidate => candidate === action)
    if (allowed) prompt.finish(allowed)
  })

  // null means the renderer was unavailable. A dismissal must never trigger a second dialog.
  async function confirmInApp(owner: BrowserWindow | null, copy: AppConfirmation) {
    const result = await showPrompt(owner, { kind: 'confirmation', ...copy })
    return result === null ? null : result === 'confirm'
  }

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

  function shouldParkPreview() {
    return !!(closeFlight || quitConsent || prompts.size || nativePromptCount || trayHidden)
  }

  function updateWindowState() {
    if (retiring) return
    if (previewFinalized || !preview || preview.isDestroyed()) return
    // ActiveX 画面在 Web 内容上方，弹窗期间始终移出预览区域。
    if (shouldParkPreview()) service.changeWindow('hidden')
    else service.changeWindow(preview.isMinimized() ? 'minimized' : 'visible')
  }

  async function showNativePrompt(window: BrowserWindow | null, options: MessageBoxOptions) {
    const cancellable = { ...options, signal: nativePromptAbort.signal }
    ++nativePromptCount
    try {
      // The owned OS dialog remains usable even when the preview cannot acknowledge parking.
      updateWindowState()
      return await (window && !window.isDestroyed()
        ? dialog.showMessageBox(window, cancellable)
        : dialog.showMessageBox(cancellable))
    } finally {
      --nativePromptCount
      updateWindowState()
    }
  }

  async function askToClose(
    owner: BrowserWindow | null,
    source: 'window' | 'app' | 'manual',
    risk: DesktopSessionCloseRisk
  ): Promise<DesktopSessionPromptAction> {
    const kind =
      source === 'app'
        ? 'quit'
        : risk.activeTasks
          ? 'close-running'
          : source === 'window'
            ? 'close-idle'
            : risk.controlMode === 'manual'
              ? 'close-adopted'
              : 'close'
    // 会话令牌只留在主进程，不让渲染窗口替换已展示的注销目标。
    const {
      activeTasks,
      pendingTasks,
      activeTaskNames,
      adopted,
      localSessionsActive,
      controlMode,
      unmanagedPrograms,
      unmanagedProcesses,
    } = risk
    const action = await showPrompt(owner, {
      kind,
      risk: {
        activeTasks,
        pendingTasks,
        activeTaskNames,
        adopted,
        localSessionsActive,
        controlMode,
        unmanagedPrograms,
        unmanagedProcesses,
      },
    })
    if (previewFinalized || (owner && owner.isDestroyed())) return 'cancel'
    if (action !== null) return action
    const text = labels()
    const adoptedPrompt = kind === 'close-adopted'
    const quitting = kind === 'quit'
    const detail = [
      risk.unmanagedProcesses?.join(', '),
      risk.activeTasks ? (quitting ? text.closeActiveTasksHint : text.previewClose.active) : '',
      !quitting ? risk.activeTaskNames?.join(', ') : '',
      !quitting && risk.pendingTasks ? text.previewClose.pending : '',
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
      detach: adoptedPrompt ? text.disconnectOnly : text[desktopSessionDetachLabel(risk)],
      'exit-only': text.quitOnlyContinue,
      logoff: quitting
        ? text.quitWithDesktopContinue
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
        ? risk.localSessionsActive
          ? text.quitWithLocalSessionsQuestion
          : risk.controlMode !== 'mas'
            ? text.quitAdoptedQuestion
            : text.quitWithDesktopQuestion
        : adoptedPrompt
          ? text.closeAdoptedQuestion
          : kind === 'close-running'
            ? text.closeRunningQuestion
            : text.closeQuestion,
      detail,
      buttons: actions.map(action => actionLabels[action as keyof typeof actionLabels]),
      defaultId: adoptedPrompt || kind === 'close-running' ? 0 : cancelId,
      cancelId,
      noLink: true,
    })
    return actions[response] ?? 'cancel'
  }

  async function showCloseFailure(owner: BrowserWindow | null) {
    if (previewFinalized) return
    if ((await showPrompt(owner, { kind: 'close-failed' })) === null && !previewFinalized) {
      const text = labels()
      await showNativePrompt(owner, {
        type: 'error',
        title: text.closeFailedTitle,
        message: text.closeFailed,
      })
    }
  }

  function revealPromptOwner(owner: BrowserWindow | null) {
    if (owner === preview && preview) {
      showPreview()
    } else if (owner && !owner.isDestroyed()) {
      if (owner.isMinimized()) owner.restore()
      if (!owner.isVisible()) owner.show()
      owner.focus()
    }
  }

  // 应用退出只询问同意，不关闭预览，也不用风险快照决定哪个 Windows 会话注销。
  function confirmAppQuit(): Promise<DesktopSessionQuitConsent> {
    const defaultProceed: DesktopSessionQuitConsent = { proceed: true, sessionPolicy: 'default' }
    const cancelled: DesktopSessionQuitConsent = { proceed: false, sessionPolicy: 'default' }
    if (previewFinalized || !supportsDesktopSession()) return Promise.resolve(defaultProceed)
    if (quitConsent) return quitConsent
    const main = getMainWindow()
    const owner = main && !main.isDestroyed() ? main : preview
    if (preview) prompts.get(preview)?.finish('cancel')
    quitConsent = (async (): Promise<DesktopSessionQuitConsent> => {
      try {
        const risk = await service.closeRisk('app')
        if (previewFinalized || (!risk.active && !service.active)) return defaultProceed
        revealPromptOwner(owner)
        const action = await askToClose(owner, 'app', risk)
        if (action === 'logoff') return { proceed: true, sessionPolicy: 'logoff' }
        if (action === 'exit-only') return { proceed: true, sessionPolicy: 'keep' }
        return cancelled
      } catch {
        // 无活跃预览且后端正在启动时，交给权威退出预检判定，且不得当作同意注销。
        if (!service.active) return defaultProceed
        await showCloseFailure(owner)
        return cancelled
      }
    })().finally(() => {
      quitConsent = null
      updateWindowState()
      resumeAutoConnect()
    })
    return quitConsent
  }

  async function confirmLocalWindowExit(): Promise<boolean> {
    const main = getMainWindow()
    const text = labels()
    const { response } = await showNativePrompt(
      main && !main.isDestroyed() && main.isVisible() ? main : null,
      {
        type: 'warning',
        title: 'AUTO-MAS',
        message: text.localQuitQuestion,
        buttons: [text.cancel, text.localQuitButton],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      }
    )
    return response === 1
  }

  function releasePreviewOnly(window: BrowserWindow | null) {
    if (!window || preview !== window) return
    // This is a local window release, not an instruction to end a Windows session.
    service.forgetPreview()
    finishAutoConnect('cancelled')
    if (!window.isDestroyed()) window.destroy()
  }

  function retireWindow(window: BrowserWindow) {
    if (retiring === window || preview !== window) return
    retiring = window
    const cancelledTemporary =
      temporaryRequestOffered || pending.some(request => request.queueIds.length)
    temporaryRequestOffered = false
    finishAutoConnect('preview_unavailable')
    pending.length = 0
    prompts.get(window)?.finish('cancel')
    if (cancelledTemporary) {
      // The original main-window open already returned; report the unsubmitted request there.
      void showNativePrompt(getMainWindow(), {
        type: 'info',
        message: labels().previewClose.temporaryCancelled,
      }).catch(() => undefined)
    }
    retryRetiring = retirePreviewWindow(
      window,
      () => service.detachRetiringPreview(),
      () => releasePreviewOnly(window)
    )
  }

  function confirmClose(source: 'window' | 'manual' = 'window'): Promise<CloseOutcome> {
    if (previewFinalized) return Promise.resolve('closed')
    if (retiring) {
      retryRetiring?.()
      return Promise.resolve('unverified')
    }
    if (quitConsent) return Promise.resolve('cancelled')
    if (closeFlight) return closeFlight
    const window = preview
    const waitOnHost = <T>(work: Promise<T>, operation: 'preview' | 'logoff' = 'preview') =>
      window
        ? previewHostRequest(
            window,
            work,
            labels().previewClose,
            () => retireWindow(window),
            source === 'manual' ? (getMainWindow() ?? window) : window,
            operation
          )
        : work
    if (window) prompts.get(window)?.finish('cancel')
    closeFlight = (async (): Promise<CloseOutcome> => {
      const owner = window && !window.isDestroyed() ? window : getMainWindow()
      try {
        if (source === 'window' && service.snapshot.state !== 'connected') {
          service.cancelPreviewStart()
          // Keep this window's close flight until its outstanding start has unwound.
          // Otherwise the next preview receives the previous preview's busy flag.
          await waitOnHost(service.waitForStart())
          await waitOnHost(service.detach())
          releasePreviewOnly(window)
          return 'closed'
        }
        const risk = supportsDesktopSession() ? await waitOnHost(service.closeRisk()) : null
        if (previewFinalized) return 'closed'
        if (risk?.active) {
          revealPromptOwner(owner)
          const action = await askToClose(owner, source, risk)
          if (previewFinalized) return 'closed'
          if (quitConsent || (window && preview !== window)) return 'cancelled'
          if (action === 'detach') {
            await waitOnHost(service.detach())
          } else if (action === 'logoff' && !risk.activeTasks) {
            const { sessionToken } = risk
            if (typeof sessionToken !== 'string' || !sessionToken)
              throw new Error('session_changed')
            signingOut = window
            try {
              if (window) publishPreviewState(service.snapshot)
              await waitOnHost(service.close({ logoff: true, source, sessionToken }), 'logoff')
            } finally {
              signingOut = null
            }
          } else {
            return 'cancelled'
          }
        } else if (source === 'manual') {
          return 'idle'
        } else if (window) {
          await waitOnHost(service.detach())
        }
      } catch (error) {
        if (previewFinalized || error instanceof PreviewReleased || (window && window !== preview))
          return 'closed'
        if (window) publishPreviewState(service.snapshot)
        finishAutoConnect('cancelled')
        await showCloseFailure(owner)
        return 'unverified'
      }
      releasePreviewOnly(window)
      return 'closed'
    })().finally(() => {
      closeFlight = null
      updateWindowState()
      resumeAutoConnect()
    })
    updateWindowState()
    return closeFlight
  }

  function finalizePreviewForQuit() {
    if (previewFinalized) return
    previewFinalized = true
    service.finalizeForApplicationExit()
    nativePromptAbort.abort()
    for (const prompt of prompts.values()) prompt.finish('cancel')
    finishAutoConnect('cancelled')
    pending.length = 0
    const window = preview
    if (window && !window.isDestroyed()) window.destroy()
  }

  function resumeAutoConnect() {
    if (!closeFlight && !quitConsent && autoConnect?.phase === 'start-finished') {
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

  function hidePreviewToTray(window: BrowserWindow, { fromSilent = false } = {}) {
    if (window.isDestroyed()) return
    if (fromSilent) silentHidden = true
    trayHidden = true
    try {
      if (tray.refresh(true)) {
        window.setSkipTaskbar(true)
        window.hide()
        updateWindowState()
        return
      }
    } catch {
      // 托盘暂不可用时：静默模式仍不留在任务栏，普通最小化沿用系统最小化。
    }
    if (fromSilent) {
      window.setSkipTaskbar(true)
      window.hide()
      updateWindowState()
      return
    }
    window.setSkipTaskbar(false)
    if (!window.isMinimized()) {
      window.show()
      window.minimize()
    }
    trayHidden = false
    silentHidden = false
    tray.refresh()
  }

  function openPreview(options?: { silent?: boolean }) {
    const silent = options?.silent === true
    const main = getMainWindow()
    // A tray request must not raise the preview in front of another window's pending dialog.
    if (!silent && (previewFinalized || nativePromptCount || (main && prompts.has(main)))) return
    if (retiring) {
      retryRetiring?.()
      return
    }
    if (previewFinalized) return
    if (preview && !preview.isDestroyed()) {
      if (silent) {
        hidePreviewToTray(preview, { fromSilent: true })
        if (previewLoadFailed || !hasRenderer(preview)) loadPreview(preview)
        else if (pending.length) preview.webContents.send('desktop-session:pending')
        return
      }
      trayHidden = false
      silentHidden = false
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
    trayHidden = silent
    silentHidden = silent
    const window = createSessionPreviewWindow(`${labels().title} - AUTO-MAS`, icon, {
      preload: join(__dirname, '..', 'preload.js'),
      additionalArguments: getRendererEnvironmentArguments(),
    })
    preview = window
    if (silent) {
      window.setSkipTaskbar(true)
      try {
        tray.refresh(true)
      } catch {
        // 托盘刷新失败不阻断静默隐藏。
      }
    }
    window.on('ready-to-show', () => {
      if (retiring === window || trayHidden) return
      const pendingQuit = quitConsent
      const main = getMainWindow()
      if (!pendingQuit || !main || main.isDestroyed()) {
        window.show()
        return
      }
      // Do not raise a newly ready preview over quit consent owned by the main window.
      void pendingQuit.then(
        consent => {
          if (
            !consent.proceed &&
            !quitConsent &&
            !previewFinalized &&
            preview === window &&
            !trayHidden
          )
            window.show()
        },
        () => {}
      )
    })
    guardSessionPreviewClose(
      window,
      () => previewFinalized,
      () => confirmClose()
    )
    window.webContents.on('render-process-gone', () => {
      if (preview === window) finishAutoConnect('failed')
    })
    window.on('closed', () => {
      if (retiring === window) {
        retiring = null
        retryRetiring = undefined
      }
      if (preview === window) {
        preview = null
        trayHidden = false
        silentHidden = false
        tray.refresh()
        temporaryRequestOffered = false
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

  function showPreview() {
    if (retiring) {
      retryRetiring?.()
      // The tray has no renderer to display an IPC error. Explain the same
      // busy state there without reopening the carrier or queuing a task.
      retiringNotice ??= showNativePrompt(getMainWindow(), {
        type: 'info',
        message: labels().errors.session_preview_closing,
      })
        .catch(() => undefined)
        .finally(() => {
          retiringNotice = undefined
        })
      return
    }
    openPreview()
  }

  function minimizePreview() {
    const window = preview
    if (!window || window.isDestroyed()) return
    updateWindowState()
    if (trayHidden || getConnectionPreferences().minimizeToTray !== true) return
    hidePreviewToTray(window)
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
    (!retiring && fromPreview(event)) ||
    isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })
      ? confirmClose('manual')
      : 'cancelled'
  )
  function attachForTask(options?: { silent?: boolean }) {
    const silent = options?.silent === true
    if (retiring) {
      retryRetiring?.()
      throw new Error('session_preview_closing')
    }
    if (closeFlight || quitConsent || previewFinalized) return
    if (silent) {
      const main = getMainWindow()
      if (main && !main.isDestroyed() && main.isVisible() && !main.isMinimized()) {
        main.minimize()
      }
    }
    if ((!preview || service.snapshot.state !== 'connected') && !autoConnect) {
      pending.push(taskConnectRequest())
    }
    openPreview({ silent })
  }

  ipcMain.handle('desktop-session:attach-for-task', (event, options: unknown) => {
    if (
      !isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true }) ||
      !supportsDesktopSession()
    ) {
      return
    }
    const silent = Boolean(
      options && typeof options === 'object' && (options as { silent?: unknown }).silent === true
    )
    attachForTask({ silent })
  })

  ipcMain.handle('desktop-session:open', (event, input: unknown) => {
    if (!isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })) {
      throw new Error('entry_unavailable')
    }
    if (!supportsDesktopSession()) {
      throw new Error('unsupported_environment')
    }
    const request = normalizeRequest(input)
    if (!request) throw new Error('invalid_selection')
    if (retiring) {
      retryRetiring?.()
      throw new Error('session_preview_closing')
    }
    if (closeFlight || quitConsent || previewFinalized) throw new Error('busy')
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
      if (retiring) {
        retryRetiring?.()
        return Promise.resolve('preview_unavailable')
      }
      const request = taskConnectRequest()
      if (closeFlight || quitConsent || previewFinalized) return Promise.resolve('cancelled')
      if (autoConnect) return autoConnect.result
      if (service.snapshot.pendingReboot) return Promise.resolve('failed')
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
    if (!retiring && fromPreview(event) && autoConnect && autoConnect.id === id)
      finishAutoConnect('cancelled')
  })
  ipcMain.handle('desktop-session:check', event =>
    !retiring && fromPreview(event) ? service.check() : null
  )
  ipcMain.handle(
    'desktop-session:repair',
    (event, approved: unknown, allowPreservePendingReboot: unknown) => {
      if (!fromPreview(event)) return 'invalid_request'
      if (retiring || closeFlight || quitConsent || previewFinalized) return 'busy'
      return service.repair(approved, allowPreservePendingReboot)
    }
  )
  ipcMain.handle('desktop-session:undo-repair', (event, recordId: unknown) => {
    if (!fromPreview(event)) return 'invalid_request'
    if (retiring || closeFlight || quitConsent || previewFinalized) return 'busy'
    return service.undoRepair(recordId)
  })
  ipcMain.handle('desktop-session:pending', event => {
    if (retiring || !fromPreview(event)) return null
    const request = pending.shift()
    if (!request) return null
    temporaryRequestOffered = !!request.queueIds.length
    return request === autoConnect?.request
      ? { ...request, forTask: true, taskConnectId: autoConnect.id }
      : { ...request, forTask: false }
  })
  ipcMain.handle('desktop-session:start', async (event, input: unknown) => {
    // 先确认来源，再做任何解析：fromPreview 之外的调用方拿不到校验细节。
    if (!fromPreview(event) || !preview) return { code: 'invalid_request', queues: [] }
    if (retiring) return { code: 'preview_unavailable', queues: [] }
    const id = (input as { taskConnectId?: unknown } | null)?.taskConnectId
    const taskConnect = id === undefined ? null : autoConnect
    if (id !== undefined && (!taskConnect || id !== taskConnect.id)) {
      return { code: 'preview_unavailable', queues: [] }
    }
    if (closeFlight || quitConsent || previewFinalized) {
      if (taskConnect) {
        // 预览已取走请求，但本次启动没有进入服务，退出取消也无法恢复它。
        finishAutoConnect('cancelled')
        return { queues: [] }
      }
      return {
        code: desktopSessionBlock('preview', quitConsent || previewFinalized ? 'quit' : 'close'),
        queues: [],
      }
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
          if (retiring || closeFlight || quitConsent || previewFinalized) return 'cancel'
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
    if (!result.code && preview === window) temporaryRequestOffered = false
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
    if (retiring || closeFlight || quitConsent || previewFinalized) return { code: 'busy' }
    return service.setControlMode(mode)
  })
  ipcMain.on('desktop-session:bounds', (event, bounds: Rectangle) => {
    if (retiring || !fromPreview(event) || !bounds || !preview) return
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
      !retiring &&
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
    attachForTask,
    getPreviewOwner,
    refreshMinimizePreference() {
      if (!preview || preview.isDestroyed()) return
      if (trayHidden && !silentHidden && getConnectionPreferences().minimizeToTray !== true) {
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
    confirmInApp,
    confirmAppQuit,
    confirmLocalWindowExit,
    backendExited: () => releasePreviewOnly(preview),
    finalizePreviewForQuit,
    setRendererResponsive,
  }
}
