import { EventEmitter } from 'node:events'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import type { BrowserWindow, IpcMainInvokeEvent } from 'electron'
import { beforeEach, expect, it, vi } from 'vite-plus/test'
import type {
  DesktopSessionControlMode,
  DesktopSessionSnapshot,
} from '../services/desktopSessionProtocol'
import { promptLowPageZoom } from '../services/pageZoomPrompt'
import { registerDesktopSession } from './desktopSessionHandlers'

vi.mock('../services/logger', () => ({ getLogger: () => ({ info: vi.fn() }) }))
vi.mock('./initializationHandlers', () => ({ getLocalApiEndpoint: () => 'http://127.0.0.1:1' }))

const mocks = vi.hoisted(() => ({
  handle: vi.fn(),
  on: vi.fn(),
  start: vi.fn(),
  waitForStart: vi.fn(async () => {}),
  cancelStart: vi.fn(),
  repair: vi.fn(),
  undoRepair: vi.fn(),
  close: vi.fn(async () => {}),
  closeRisk: vi.fn(async () => ({
    adopted: false,
    controlMode: 'mas' as DesktopSessionControlMode | null,
    sessionToken: null as string | null,
    unmanagedProcesses: [] as string[],
    active: false,
    ...({} as { localSessionsActive?: boolean; pendingTasks?: boolean }),
    activeTasks: false,
    unmanagedPrograms: false,
  })),
  detach: vi.fn(async () => {}),
  exactDetach: vi.fn(async () => {}),
  finalize: vi.fn(),
  changeWindow: vi.fn(),
  park: vi.fn(async () => true),
  messageBox: vi.fn(),
}))

class TestWindow extends EventEmitter {
  crashed = false
  destroyed = false
  minimized = false
  visible = true
  skipTaskbar = false
  showInactive = vi.fn(() => {
    this.visible = true
  })
  webContents = Object.assign(new EventEmitter(), {
    mainFrame: { url: pathToFileURL(resolve('test-app/dist/index.html')).href },
    isDestroyed: () => this.destroyed,
    isCrashed: () => this.crashed,
    setWindowOpenHandler: vi.fn(),
    send: vi.fn(),
  })

  isDestroyed = () => this.destroyed
  isMinimized = () => this.minimized
  isVisible = () => this.visible
  show = vi.fn(() => {
    this.visible = true
  })
  hide = vi.fn(() => {
    this.visible = false
  })
  setSkipTaskbar = vi.fn((value: boolean) => {
    this.skipTaskbar = value
  })
  minimize = () => {
    this.minimized = true
    this.emit('minimize')
  }
  focus = vi.fn()
  destroy = () => {
    this.destroyed = true
    this.emit('closed')
  }
  restore = () => {
    this.minimized = false
    this.emit('restore')
  }
  getContentBounds = () => ({ x: 0, y: 0, width: 600, height: 400 })
  getNativeWindowHandle = () => Buffer.alloc(8)
  loadFile = async () => {
    this.crashed = false
    this.webContents.mainFrame.url =
      pathToFileURL(resolve('test-app/dist/index.html')).href + '#/desktop-session'
  }
}

let actualService:
  | typeof import('../services/desktopSessionService').DesktopSessionService
  | undefined
let preview: TestWindow | undefined
let emitState: ((snapshot: DesktopSessionSnapshot) => void) | undefined
const snapshot = { state: 'connecting' }
const serviceState = { active: true, adopted: true }

vi.mock('electron', () => ({
  app: { getAppPath: () => resolve('test-app') },
  BrowserWindow: function () {
    const window = new TestWindow()
    preview = window
    return window
  },
  dialog: { showMessageBox: mocks.messageBox },
  screen: { getDisplayMatching: () => ({ scaleFactor: 1 }) },
  ipcMain: { handle: mocks.handle, on: mocks.on },
}))
vi.mock('../services/analyticsService', () => ({ analyticsService: {} }))
vi.mock('../services/startupHardware/monitor', () => ({}))
vi.mock('../services/featureAnalytics', () => ({ beginMainFeature: () => ({ finish() {} }) }))
vi.mock('../services/desktopSessionService', () => ({
  DesktopSessionService: class {
    constructor(changed: (snapshot: DesktopSessionSnapshot) => void) {
      if (actualService) return new actualService(changed) as unknown as this
      emitState = changed
    }
    get active() {
      return serviceState.active
    }
    get adopted() {
      return serviceState.adopted
    }
    snapshot = snapshot
    forgetPreview = vi.fn()
    closeRisk = mocks.closeRisk
    position = vi.fn()
    start = mocks.start
    repair = mocks.repair
    undoRepair = mocks.undoRepair
    waitForStart = mocks.waitForStart
    cancelPreviewStart = mocks.cancelStart
    close = mocks.close
    detach = mocks.detach
    detachRetiringPreview = mocks.exactDetach
    finalizeForApplicationExit = mocks.finalize
    changeWindow = mocks.changeWindow
    parkForPrompt = mocks.park
  },
}))

beforeEach(() => {
  vi.clearAllMocks()
  preview = undefined
  actualService = undefined
  emitState = undefined
  snapshot.state = 'connecting'
  serviceState.active = true
  serviceState.adopted = true
  mocks.closeRisk.mockResolvedValue({
    localSessionsActive: false,
    adopted: false,
    controlMode: 'mas',
    sessionToken: null,
    unmanagedProcesses: [],
    active: false,
    activeTasks: false,
    unmanagedPrograms: false,
  })
})

function invoke(window: TestWindow, channel: string, ...args: unknown[]) {
  const [, handler] = mocks.handle.mock.calls.find(
    ([name]) => name === `desktop-session:${channel}`
  )!
  return handler({ sender: window.webContents, senderFrame: window.webContents.mainFrame }, ...args)
}

function openPreview(preferences = { minimizeToTray: false }, refresh = vi.fn(() => false)) {
  const main = new TestWindow()
  const bridge = registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'en-US',
    () => preferences,
    { refresh }
  )
  invoke(main, 'open', { queueIds: [], resolution: 'primary' })
  return { bridge, main, window: preview! }
}

it('只允许已登记分身预览的当前顶层诊断页作为日志保存对话框的父窗口', () => {
  const bridge = registerDesktopSession(
    () => null,
    '',
    () => 'en-US'
  )
  bridge.showPreview()
  const current = preview!
  const eventFor = (win: TestWindow, frame = win.webContents.mainFrame) =>
    ({ sender: win.webContents, senderFrame: frame }) as unknown as IpcMainInvokeEvent
  const frame = current.webContents.mainFrame

  expect(bridge.getPreviewOwner(eventFor(current))).toBe(current)
  expect(bridge.getPreviewOwner(eventFor(new TestWindow()))).toBeNull()
  expect(bridge.getPreviewOwner(eventFor(current, { url: frame.url }))).toBeNull()
  frame.url = pathToFileURL(resolve('test-app/dist/index.html')).href + '#/settings'
  expect(bridge.getPreviewOwner(eventFor(current))).toBeNull()
  current.destroy()
  expect(bridge.getPreviewOwner(eventFor(current))).toBeNull()
})

it.runIf(process.platform === 'win32' && process.arch === 'x64').each([false, true])(
  '未连接的预览直接关闭 (crashed=%s)',
  async crashed => {
    const { window } = openPreview()
    window.crashed = crashed
    window.emit('close', { preventDefault() {} })
    await vi.waitFor(() => expect(window.destroyed).toBe(true))
    expect(mocks.detach).toHaveBeenCalledOnce()
    expect(mocks.exactDetach).not.toHaveBeenCalled()
    expect(mocks.closeRisk).not.toHaveBeenCalled()
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.messageBox).not.toHaveBeenCalled()
  }
)

it
  .runIf(process.platform === 'win32' && process.arch === 'x64')
  .each(['slow', 'stalled', 'refused', 'unverified'] as const)(
  '分身注销等待区分慢响应、未确认和网络失败 (%s)',
  async scenario => {
    vi.useFakeTimers()
    const pending = Promise.withResolvers<void>()
    const answer = Promise.withResolvers<{ response: number }>()
    try {
      const { window } = openPreview()
      snapshot.state = 'connected'
      mocks.closeRisk.mockResolvedValueOnce({
        active: true,
        activeTasks: false,
        adopted: false,
        controlMode: 'mas',
        sessionToken: 'confirmed-slot',
        unmanagedPrograms: false,
        unmanagedProcesses: [],
      })
      mocks.close.mockReturnValueOnce(pending.promise)
      if (scenario !== 'slow') mocks.messageBox.mockReturnValueOnce(answer.promise)
      window.emit('close', { preventDefault() {} })
      await vi.advanceTimersByTimeAsync(0)
      invoke(window, 'prompt:respond', invoke(window, 'prompt:get').id, 'logoff')
      await vi.advanceTimersByTimeAsync(0)
      expect(mocks.close).toHaveBeenCalledOnce()
      expect(window.webContents.send).toHaveBeenCalledWith(
        'desktop-session:state',
        expect.objectContaining({ closing: true })
      )
      window.emit('close', { preventDefault() {} })
      if (scenario === 'refused') pending.reject(new TypeError('fetch failed'))
      if (scenario === 'unverified') pending.reject(new Error('session_unverified'))
      await vi.advanceTimersByTimeAsync(5000)
      if (scenario === 'refused' || scenario === 'unverified') {
        expect(mocks.messageBox.mock.calls[0][1].message).toBe(
          scenario === 'refused'
            ? 'Cannot reach the MAS backend'
            : 'Desktop session sign-out is not yet confirmed'
        )
        answer.resolve({ response: 1 })
        await vi.advanceTimersByTimeAsync(0)
        expect(mocks.exactDetach).toHaveBeenCalledOnce()
      } else {
        expect(mocks.messageBox).not.toHaveBeenCalled()
        emitState?.({ ...snapshot, executing: false })
        expect(window.webContents.send).toHaveBeenLastCalledWith(
          'desktop-session:state',
          expect.objectContaining({ closing: true })
        )
        await vi.advanceTimersByTimeAsync(4656)
        expect(mocks.messageBox).not.toHaveBeenCalled()
        if (scenario === 'stalled') {
          await vi.advanceTimersByTimeAsync(30000 - 9656)
          expect(mocks.messageBox.mock.calls[0][1].message).toContain('sign-out')
        }
        pending.resolve()
        await vi.advanceTimersByTimeAsync(0)
        expect(window.destroyed).toBe(true)
        if (scenario === 'stalled')
          expect(mocks.messageBox.mock.calls[0][1].signal.aborted).toBe(true)
      }
      expect(mocks.close).toHaveBeenCalledOnce()
    } finally {
      pending.resolve()
      answer.resolve({ response: 0 })
      vi.useRealTimers()
    }
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each([
  { activeTasks: true, controlMode: 'mas', kind: 'close-running', action: 'detach' },
  { activeTasks: true, controlMode: 'manual', kind: 'close-running', action: 'detach' },
  { activeTasks: false, controlMode: 'mas', kind: 'close-idle', action: 'logoff' },
  { activeTasks: false, controlMode: 'manual', kind: 'close-idle', action: 'detach' },
] as const)(
  '点击预览窗 × 时按任务运行状态确认 $kind / $controlMode / $action',
  async ({ activeTasks, controlMode, kind, action }) => {
    const { window } = openPreview()
    snapshot.state = 'connected'
    mocks.closeRisk.mockResolvedValue({
      active: true,
      activeTasks,
      adopted: false,
      controlMode,
      sessionToken: 'original-slot',
      unmanagedPrograms: true,
      unmanagedProcesses: ['app.exe'],
    })
    const close = () => window.emit('close', { preventDefault() {} })
    const respond = async (choice: string) => {
      await vi.waitFor(() =>
        expect(invoke(window, 'prompt:get')).toMatchObject({
          kind,
          risk: { unmanagedProcesses: ['app.exe'] },
        })
      )
      expect(invoke(window, 'prompt:get').risk).not.toHaveProperty('sessionToken')
      invoke(window, 'prompt:respond', invoke(window, 'prompt:get').id, choice)
    }
    close()
    await respond('cancel')
    await vi.waitFor(() => expect(mocks.changeWindow).toHaveBeenLastCalledWith('visible'))
    expect(window.destroyed).toBe(false)
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.detach).not.toHaveBeenCalled()
    close()
    if (activeTasks) {
      await respond('logoff') // renderer cannot bypass the disabled button
      expect(mocks.close).not.toHaveBeenCalled()
    }
    await respond(action)
    await vi.waitFor(() => expect(window.destroyed).toBe(true))
    expect(mocks.park).toHaveBeenCalled()
    if (action === 'detach') {
      expect(mocks.detach).toHaveBeenCalledWith()
      expect(mocks.close).not.toHaveBeenCalled()
    } else {
      expect(mocks.detach).not.toHaveBeenCalled()
      expect(mocks.close).toHaveBeenCalledWith({
        logoff: true,
        source: 'window',
        sessionToken: 'original-slot',
      })
    }
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  'MAS 管理的分身在确认期间被替换，旧窗口决定不能注销新分身',
  async () => {
    const { window } = openPreview()
    snapshot.state = 'connected'
    mocks.closeRisk.mockResolvedValueOnce({
      adopted: false,
      active: true,
      activeTasks: false,
      controlMode: 'mas',
      unmanagedPrograms: false,
      unmanagedProcesses: [],
      sessionToken: 'old-slot',
    })
    mocks.close.mockRejectedValueOnce(new Error('session_changed'))
    window.emit('close', { preventDefault() {} })
    await vi.waitFor(() =>
      expect(invoke(window, 'prompt:get')).toMatchObject({ kind: 'close-idle' })
    )
    invoke(window, 'prompt:respond', invoke(window, 'prompt:get').id, 'logoff')
    await vi.waitFor(() =>
      expect(invoke(window, 'prompt:get')).toMatchObject({
        kind: 'close-failed',
        reason: 'session_changed',
      })
    )
    expect(
      window.webContents.send.mock.calls
        .filter(([name]) => name === 'desktop-session:state')
        .at(-1)?.[1].closing
    ).not.toBe(true)
    expect(mocks.close).toHaveBeenCalledExactlyOnceWith({
      logoff: true,
      source: 'window',
      sessionToken: 'old-slot',
    })
    expect(window.destroyed).toBe(false)
    invoke(window, 'prompt:respond', invoke(window, 'prompt:get').id, 'acknowledge')
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '预览最小化保留任务栏，恢复后继续显示画面',
  () => {
    const { bridge, main, window } = openPreview()
    window.minimize()
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('minimized')
    expect(window.hide).not.toHaveBeenCalled()
    expect(bridge.hiddenToTray).toBe(false)
    expect(window.skipTaskbar).toBe(false)
    window.restore()
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('visible')
    window.minimize()
    invoke(main, 'open', { resolution: 'primary' })
    expect(bridge.hiddenToTray).toBe(false)
    expect(window.focus).toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each([
  ['connected', 'connected'],
  ['disconnected', 'failed'],
])('settles the pending task after cancelling app quit (%s)', async (state, outcome) => {
  const main = new TestWindow()
  const bridge = registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'en-US'
  )
  const pending = invoke(main, 'connect-for-task') as Promise<string>
  const window = preview!
  const [, bounds] = mocks.on.mock.calls.find(([name]) => name === 'desktop-session:bounds')!
  bounds(
    { sender: window.webContents, senderFrame: window.webContents.mainFrame },
    { x: 0, y: 0, width: 500, height: 300 }
  )
  const start = Promise.withResolvers<object>()
  mocks.start.mockReturnValue(start.promise)
  const connecting = invoke(window, 'start', invoke(window, 'pending'))
  const quitting = bridge.confirmAppQuit()
  await vi.waitFor(() => expect(invoke(main, 'prompt:get')).toMatchObject({ kind: 'quit' }))
  snapshot.state = 'connected'
  start.resolve({})
  await connecting
  snapshot.state = state
  invoke(main, 'prompt:respond', invoke(main, 'prompt:get').id, 'cancel')
  await expect(quitting).resolves.toEqual({ proceed: false, sessionPolicy: 'default' })
  await expect(pending).resolves.toBe(outcome)
  expect(mocks.close).not.toHaveBeenCalled()
})

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '主窗口已经无响应时，从托盘退出改用原生确认',
  async () => {
    const main = new TestWindow() as unknown as BrowserWindow
    const bridge = registerDesktopSession(
      () => main,
      '',
      () => 'en-US'
    )
    bridge.setRendererResponsive(main, false)
    mocks.messageBox.mockResolvedValueOnce({ response: 2 })

    await expect(bridge.confirmAppQuit()).resolves.toEqual({
      proceed: false,
      sessionPolicy: 'default',
    })
    expect(mocks.messageBox).toHaveBeenCalledWith(
      main,
      expect.objectContaining({ defaultId: 2, cancelId: 2 })
    )
    expect(mocks.close).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '退出确认拦截尚未派发的连接时，结清托管请求以便重试',
  async () => {
    const main = new TestWindow()
    const bridge = registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    const first = invoke(main, 'connect-for-task')
    const window = preview!
    const request = invoke(window, 'pending')
    const quitting = bridge.confirmAppQuit()
    await vi.waitFor(() => expect(invoke(main, 'prompt:get')).toMatchObject({ kind: 'quit' }))

    await invoke(window, 'start', request)
    invoke(main, 'prompt:respond', invoke(main, 'prompt:get').id, 'cancel')

    await expect(quitting).resolves.toEqual({ proceed: false, sessionPolicy: 'default' })
    await expect(first).resolves.toBe('cancelled')
    expect(mocks.start).not.toHaveBeenCalled()
    const retry = invoke(main, 'connect-for-task')
    expect(retry).not.toBe(first)
    const nextRequest = invoke(window, 'pending')
    expect(nextRequest).toMatchObject({ forTask: true })
    invoke(window, 'cancel-task-connect', nextRequest.taskConnectId)
    await expect(retry).resolves.toBe('cancelled')
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each([
  [{ resolution: 'primary' }, { resolution: 'primary' }],
  [{ resolution: 42 }, { resolution: '1080p' }],
  [{}, { resolution: '1080p' }],
])('单独启动托管时自动连接沿用保存的连接参数（%o）', async (preferences, expected) => {
  const main = new TestWindow()
  registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'en-US',

    () => preferences
  )
  const pending = invoke(main, 'connect-for-task')
  const request = invoke(preview!, 'pending')
  expect(request).toMatchObject({ ...expected, forTask: true })
  invoke(preview!, 'cancel-task-connect', request.taskConnectId)
  await expect(pending).resolves.toBe('cancelled')
})

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '预览崩溃后再次启动托管会重新加载页面并处理新的连接请求',
  async () => {
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    const first = invoke(main, 'connect-for-task')
    const window = preview!
    window.crashed = true
    window.webContents.emit('render-process-gone')
    await expect(first).resolves.toBe('failed')

    const retry = invoke(main, 'connect-for-task')
    expect(window.webContents.isCrashed()).toBe(false)
    const nextRequest = invoke(window, 'pending')
    expect(nextRequest).toMatchObject({ forTask: true })
    invoke(window, 'cancel-task-connect', nextRequest.taskConnectId)
    await expect(retry).resolves.toBe('cancelled')
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each(['unresponsive', 'timeout'])(
  '预览未接单时结束启动等待，拒绝迟到的请求 (%s)',
  async failure => {
    vi.useFakeTimers()
    try {
      const main = new TestWindow()
      registerDesktopSession(
        () => main as unknown as BrowserWindow,
        '',
        () => 'en-US'
      )
      const first = invoke(main, 'connect-for-task')
      const window = preview!
      const expired = invoke(window, 'pending')
      if (failure === 'unresponsive') {
        window.emit('unresponsive')
        await expect(invoke(main, 'connect-for-task')).resolves.toBe('preview_unavailable')
        window.emit('responsive')
      } else {
        await vi.advanceTimersByTimeAsync(300_000)
      }
      await expect(first).resolves.toBe('preview_unavailable')

      const retry = invoke(main, 'connect-for-task')
      const current = invoke(window, 'pending')
      expect(current.taskConnectId).not.toBe(expired.taskConnectId)
      await expect(invoke(window, 'start', expired)).resolves.toMatchObject({
        code: 'preview_unavailable',
      })
      expect(mocks.start).not.toHaveBeenCalled()
      invoke(window, 'cancel-task-connect', current.taskConnectId)
      await expect(retry).resolves.toBe('cancelled')
    } finally {
      vi.useRealTimers()
    }
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each(['while connecting'])(
  '预览失去响应后结束密码等待，并允许重新连接 (%s)',
  async failure => {
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    const first = invoke(main, 'connect-for-task')
    const window = preview!
    const expired = invoke(window, 'pending')
    const [, bounds] = mocks.on.mock.calls.find(([name]) => name === 'desktop-session:bounds')!
    bounds(
      { sender: window.webContents, senderFrame: window.webContents.mainFrame },
      { x: 0, y: 0, width: 500, height: 300 }
    )
    const start = Promise.withResolvers<{ code: string }>()
    mocks.start.mockReturnValueOnce(start.promise)
    const connecting = invoke(window, 'start', expired)
    if (failure === 'while connecting') {
      window.emit('unresponsive')
      expect(invoke(main, 'connect-for-task')).toBe(first)
    }
    start.resolve({ code: 'password_required' })
    await expect(connecting).resolves.toMatchObject({ code: 'password_required' })
    await expect(first).resolves.toBe('failed')

    window.emit('responsive')
    const retry = invoke(main, 'connect-for-task')
    const current = invoke(window, 'pending')
    expect(current.taskConnectId).not.toBe(expired.taskConnectId)
    await expect(
      invoke(window, 'start', { ...expired, password: 'late-password' })
    ).resolves.toMatchObject({
      code: 'preview_unavailable',
    })
    expect(mocks.start).toHaveBeenCalledTimes(1)
    mocks.start.mockResolvedValueOnce({})
    snapshot.state = 'connected'
    await invoke(window, 'start', current)
    await expect(retry).resolves.toBe('connected')
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '首次连接由后端请求登录，Electron 不保存密码或登录标记',
  async () => {
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    const pending = invoke(main, 'connect-for-task')
    const request = invoke(preview!, 'pending')
    expect(request).not.toHaveProperty('password')
    expect(request.forTask).toBe(true)
    invoke(preview!, 'cancel-task-connect', request.taskConnectId)
    await expect(pending).resolves.toBe('cancelled')
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '无活跃分身且后端不可达时，应用退出不会被错误弹窗卡住',
  async () => {
    serviceState.active = false
    mocks.closeRisk.mockRejectedValueOnce(new Error('host_unavailable'))
    const main = new TestWindow()
    const bridge = registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    await expect(bridge.confirmAppQuit()).resolves.toEqual({
      proceed: true,
      sessionPolicy: 'default',
    })
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.messageBox).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each([
  { controlMode: 'manual', kind: 'close-adopted', action: 'detach', logoff: false },
  { controlMode: 'manual', kind: 'close-adopted', action: 'logoff', logoff: true },
  { controlMode: 'mas', kind: 'close', action: 'logoff', logoff: true },
] as const)(
  '手动关闭分身时按控制模式确认 $kind / $action',
  async ({ controlMode, kind, action, logoff }) => {
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    mocks.closeRisk.mockResolvedValueOnce({
      adopted: false,
      controlMode,
      sessionToken: 'existing-slot',
      active: true,
      activeTasks: false,
      unmanagedPrograms: true,
      unmanagedProcesses: ['notepad.exe'],
    })
    const closing = invoke(main, 'logout')
    await vi.waitFor(() =>
      expect(invoke(main, 'prompt:get')).toMatchObject({
        kind,
        risk: { controlMode, unmanagedProcesses: ['notepad.exe'] },
      })
    )
    invoke(main, 'prompt:respond', invoke(main, 'prompt:get').id, action)
    await expect(closing).resolves.toBe('closed')
    if (logoff)
      expect(mocks.close).toHaveBeenCalledWith({
        logoff,
        source: 'manual',
        sessionToken: 'existing-slot',
      })
    else {
      expect(mocks.close).not.toHaveBeenCalled()
      expect(mocks.detach).toHaveBeenCalledOnce()
    }
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '手动注销无活跃分身时返回 idle，不弹确认',
  async () => {
    serviceState.active = false
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    await expect(invoke(main, 'logout')).resolves.toBe('idle')
    expect(invoke(main, 'prompt:get')).toBeNull()
    expect(mocks.close).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '后端确认退出后，只清理本地预览，不查询风险、不重复关闭会话',
  async () => {
    snapshot.state = 'connected'
    const { bridge, main, window } = openPreview()
    const destroy = vi.spyOn(window, 'destroy')
    bridge.finalizePreviewForQuit()
    bridge.finalizePreviewForQuit()

    expect(mocks.finalize).toHaveBeenCalledOnce()
    expect(destroy).toHaveBeenCalledOnce()
    expect(mocks.closeRisk).not.toHaveBeenCalled()
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.detach).not.toHaveBeenCalled()
    await expect(invoke(main, 'connect-for-task')).resolves.toBe('cancelled')
    expect(preview).toBe(window)
  }
)

it('只关本地窗口的原生确认默认取消，不查询预览或结束远端会话', async () => {
  const main = new TestWindow()
  const bridge = registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'en-US'
  )
  mocks.messageBox.mockResolvedValueOnce({ response: 0 }).mockResolvedValueOnce({ response: 1 })
  await expect(bridge.confirmLocalWindowExit()).resolves.toBe(false)
  expect(mocks.messageBox).toHaveBeenCalledWith(
    main,
    expect.objectContaining({
      defaultId: 0,
      cancelId: 0,
      buttons: ['Cancel', 'Close local windows only'],
      message: expect.stringContaining('backend may still be running'),
    })
  )
  await expect(bridge.confirmLocalWindowExit()).resolves.toBe(true)
  expect(mocks.closeRisk).not.toHaveBeenCalled()
  expect(mocks.close).not.toHaveBeenCalled()
  expect(mocks.detach).not.toHaveBeenCalled()
})

it('拒绝非预览窗口调用环境修复和撤销', () => {
  const main = new TestWindow()
  registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'en-US'
  )
  expect(invoke(main, 'repair', ['rdp_local_disabled'], true)).toBe('invalid_request')
  expect(invoke(main, 'undo-repair', 'repair-record')).toBe('invalid_request')
  expect(mocks.repair).not.toHaveBeenCalled()
  expect(mocks.undoRepair).not.toHaveBeenCalled()
})

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '只在验证后的预览窗口内透传本次同意和当前撤销编号',
  () => {
    const { window } = openPreview()
    invoke(window, 'repair', ['rdp_local_disabled'], true)
    invoke(window, 'undo-repair', 'repair-record')
    expect(mocks.repair).toHaveBeenCalledExactlyOnceWith(['rdp_local_disabled'], true)
    expect(mocks.undoRepair).toHaveBeenCalledExactlyOnceWith('repair-record')
  }
)

it('应用退出正在确认时拒绝环境修复与撤销，取消后恢复准入', async () => {
  // Only the platform predicate changes; the preview, service and dialogs are test doubles.
  vi.stubGlobal(
    'process',
    Object.create(process, { platform: { value: 'win32' }, arch: { value: 'x64' } })
  )
  const risk = {
    adopted: false,
    controlMode: 'mas' as const,
    sessionToken: null,
    unmanagedProcesses: [],
    active: true,
    activeTasks: false,
    unmanagedPrograms: false,
  }
  const pendingRisk = Promise.withResolvers<typeof risk>()
  let quitting: Promise<unknown> | undefined
  try {
    const { bridge, main, window } = openPreview()
    bridge.setRendererResponsive(main as unknown as BrowserWindow, false)
    mocks.messageBox.mockResolvedValueOnce({ response: 2 })
    mocks.closeRisk.mockReturnValueOnce(pendingRisk.promise)
    quitting = bridge.confirmAppQuit()
    expect(mocks.closeRisk).toHaveBeenCalledOnce()

    expect(invoke(window, 'repair', ['rdp_local_disabled'], true)).toBe('busy')
    expect(invoke(window, 'undo-repair', 'repair-record')).toBe('busy')
    expect(mocks.repair).not.toHaveBeenCalled()
    expect(mocks.undoRepair).not.toHaveBeenCalled()

    pendingRisk.resolve(risk)
    await expect(quitting).resolves.toEqual({ proceed: false, sessionPolicy: 'default' })
    invoke(window, 'repair', ['rdp_local_disabled'], true)
    invoke(window, 'undo-repair', 'repair-record')
    expect(mocks.repair).toHaveBeenCalledExactlyOnceWith(['rdp_local_disabled'], true)
    expect(mocks.undoRepair).toHaveBeenCalledExactlyOnceWith('repair-record')
  } finally {
    pendingRisk.resolve(risk)
    await quitting
    vi.unstubAllGlobals()
  }
})

it.each(['cancel', 'exit-only', 'logoff', 'fallback-exit-only', 'fallback-logoff'])(
  'requires quit consent for local sessions (%s)',
  async decision => {
    vi.stubGlobal(
      'process',
      Object.create(process, { platform: { value: 'win32' }, arch: { value: 'x64' } })
    )
    try {
      const main = new TestWindow()
      const bridge = registerDesktopSession(
        () => main as unknown as BrowserWindow,
        '',
        () => 'en-US'
      )
      serviceState.active = false
      mocks.closeRisk.mockResolvedValueOnce({
        active: true,
        activeTasks: false,
        adopted: false,
        controlMode: 'mas',
        sessionToken: null,
        unmanagedProcesses: [],
        unmanagedPrograms: false,
        localSessionsActive: true,
      })
      const fallback = decision.startsWith('fallback-')
      if (fallback) {
        main.crashed = true
        mocks.messageBox.mockResolvedValueOnce({
          response: decision === 'fallback-exit-only' ? 0 : 1,
        })
      }
      const result = bridge.confirmAppQuit()
      if (!fallback) {
        await vi.waitFor(() =>
          expect(invoke(main, 'prompt:get')).toMatchObject({
            kind: 'quit',
            risk: { localSessionsActive: true },
          })
        )
        const { id } = invoke(main, 'prompt:get')
        invoke(main, 'prompt:respond', id, decision)
        expect(mocks.messageBox).not.toHaveBeenCalled()
      }
      const expected =
        decision === 'logoff' || decision === 'fallback-logoff'
          ? { proceed: true, sessionPolicy: 'logoff' }
          : decision === 'exit-only' || decision === 'fallback-exit-only'
            ? { proceed: true, sessionPolicy: 'keep' }
            : { proceed: false, sessionPolicy: 'default' }
      await expect(result).resolves.toEqual(expected)
      expect(mocks.closeRisk).toHaveBeenCalledWith('app')
      if (fallback)
        expect(mocks.messageBox).toHaveBeenCalledWith(
          main,
          expect.objectContaining({
            cancelId: 2,
            defaultId: 2,
            buttons: ['Exit MAS only', 'Sign out and exit MAS', 'Cancel'],
          })
        )
      expect(mocks.close).not.toHaveBeenCalled()
    } finally {
      vi.unstubAllGlobals()
    }
  }
)

it('风险查询失败且无活跃预览时允许退出但不得当作同意注销', async () => {
  vi.stubGlobal(
    'process',
    Object.create(process, { platform: { value: 'win32' }, arch: { value: 'x64' } })
  )
  try {
    const main = new TestWindow()
    const bridge = registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    serviceState.active = false
    mocks.closeRisk.mockRejectedValueOnce(new Error('timeout'))
    await expect(bridge.confirmAppQuit()).resolves.toEqual({
      proceed: true,
      sessionPolicy: 'default',
    })
    expect(mocks.messageBox).not.toHaveBeenCalled()
  } finally {
    vi.unstubAllGlobals()
  }
})

it('只在旧预览取消启动并完成收尾后允许新预览启动', async () => {
  const main = new TestWindow()
  const bridge = registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'en-US'
  )
  // Open only a mocked renderer. No native session, platform override or network.
  bridge.showPreview()
  const before = preview!
  const settle = Promise.withResolvers<void>()
  mocks.waitForStart.mockReturnValueOnce(settle.promise)
  before.emit('close', { preventDefault() {} })
  const request = { resolution: 'primary' }
  expect(mocks.cancelStart).toHaveBeenCalledOnce()
  expect(before.destroyed).toBe(false)
  await expect(invoke(before, 'start', request)).resolves.toMatchObject({
    code: 'session_preview_closing',
  })
  expect(mocks.start).not.toHaveBeenCalled()

  settle.resolve()
  await vi.waitFor(() => expect(before.destroyed).toBe(true))
  bridge.showPreview()
  const after = preview!
  const [, bounds] = mocks.on.mock.calls.find(([name]) => name === 'desktop-session:bounds')!
  bounds(
    { sender: after.webContents, senderFrame: after.webContents.mainFrame },
    { x: 0, y: 0, width: 500, height: 300 }
  )
  mocks.start.mockResolvedValueOnce({})
  await expect(invoke(after, 'start', request)).resolves.toEqual({})
  expect(mocks.start).toHaveBeenCalledOnce()
  expect(mocks.close).not.toHaveBeenCalled()
})

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  'keeps the native preview parked while main-window quit consent is waiting or visible',
  async () => {
    const { bridge, main, window } = openPreview()
    const parked = Promise.withResolvers<boolean>()
    mocks.park.mockReturnValueOnce(parked.promise)
    const quitting = bridge.confirmAppQuit()
    await vi.waitFor(() => expect(mocks.park).toHaveBeenCalledOnce())
    expect(invoke(main, 'prompt:get')).toBeNull()
    window.emit('restore')
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('hidden')
    bridge.showPreview()
    expect(window.focus).not.toHaveBeenCalled()
    parked.resolve(true)
    await vi.waitFor(() => expect(invoke(main, 'prompt:get')).toMatchObject({ kind: 'quit' }))
    window.emit('restore')
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('hidden')
    invoke(main, 'prompt:respond', invoke(main, 'prompt:get').id, 'cancel')
    await expect(quitting).resolves.toEqual({ proceed: false, sessionPolicy: 'default' })
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('visible')
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.detach).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  'falls back to an owned native dialog on park failure and never resumes over that dialog',
  async () => {
    const { bridge, main, window } = openPreview()
    mocks.park.mockResolvedValueOnce(false)
    const answer = Promise.withResolvers<{ response: number }>()
    mocks.messageBox.mockReturnValueOnce(answer.promise)
    const quitting = bridge.confirmAppQuit()
    await vi.waitFor(() =>
      expect(mocks.messageBox).toHaveBeenCalledWith(main, expect.objectContaining({ cancelId: 2 }))
    )
    expect(invoke(main, 'prompt:get')).toBeNull()
    window.emit('restore')
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('hidden')
    answer.resolve({ response: 2 })
    await expect(quitting).resolves.toEqual({ proceed: false, sessionPolicy: 'default' })
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('visible')
    expect(mocks.close).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  'parks an in-flight preview that attaches during native quit consent',
  async () => {
    const { bridge, main, window } = openPreview()
    const [, bounds] = mocks.on.mock.calls.find(([name]) => name === 'desktop-session:bounds')!
    bounds(
      { sender: window.webContents, senderFrame: window.webContents.mainFrame },
      { x: 0, y: 0, width: 500, height: 300 }
    )
    const attach = Promise.withResolvers<object>()
    mocks.start.mockReturnValueOnce(attach.promise)
    const connecting = invoke(window, 'start', invoke(window, 'pending'))
    expect(mocks.start).toHaveBeenCalledOnce()

    mocks.park.mockResolvedValueOnce(false)
    const answer = Promise.withResolvers<{ response: number }>()
    mocks.messageBox.mockReturnValueOnce(answer.promise)
    const quitting = bridge.confirmAppQuit()
    await vi.waitFor(() =>
      expect(mocks.messageBox).toHaveBeenCalledWith(main, expect.objectContaining({ cancelId: 2 }))
    )
    expect(mocks.park).toHaveBeenCalledWith()
    expect(invoke(main, 'prompt:get')).toBeNull()
    window.emit('ready-to-show')
    expect(window.show).not.toHaveBeenCalled()
    mocks.changeWindow.mockClear()
    snapshot.state = 'connected'
    const state: DesktopSessionSnapshot = {
      state: 'connected',
      windowState: 'visible',
      sessionId: 7,
      checks: [],
      busy: false,
      executing: false,
    }
    emitState?.(state)
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('hidden')
    // Re-embedding the same native session also needs to park again.
    emitState?.(state)
    expect(mocks.changeWindow).toHaveBeenCalledTimes(2)
    attach.resolve({})
    await connecting

    answer.resolve({ response: 2 })
    await expect(quitting).resolves.toEqual({ proceed: false, sessionPolicy: 'default' })
    expect(window.show).toHaveBeenCalledOnce()
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('visible')
    expect(mocks.close).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  'keeps the preview parked for a native-only local-window exit and respects minimization',
  async () => {
    const { bridge, window } = openPreview()
    const answer = Promise.withResolvers<{ response: number }>()
    mocks.messageBox.mockReturnValueOnce(answer.promise)
    const confirming = bridge.confirmLocalWindowExit()
    window.emit('restore')
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('hidden')
    window.minimize()
    answer.resolve({ response: 0 })
    await expect(confirming).resolves.toBe(false)
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('minimized')
    expect(mocks.close).not.toHaveBeenCalled()
  }
)

it.each(['confirm', 'cancel', 'threshold', 'unresponsive', 'undelivered'])(
  '低缩放提示只在确认后恢复默认比例 (%s)',
  async scenario => {
    const main = new TestWindow()
    const owner = main as unknown as BrowserWindow
    const setZoomFactor = vi.fn()
    Object.assign(main.webContents, {
      getZoomFactor: () => (scenario === 'threshold' ? 0.75 : 0.65),
      setZoomFactor,
    })
    const bridge = registerDesktopSession(
      () => owner,
      '',
      () => 'zh-CN'
    )
    const fallback = scenario === 'unresponsive' || scenario === 'undelivered'
    if (fallback) mocks.messageBox.mockResolvedValueOnce({ response: 0 })
    vi.useFakeTimers()
    try {
      const result = promptLowPageZoom(owner, 'zh-CN', bridge.confirmInApp)
      if (scenario === 'unresponsive') main.emit('unresponsive')
      else if (scenario === 'undelivered') await vi.advanceTimersByTimeAsync(6000)
      else if (scenario !== 'threshold') {
        const prompt = invoke(main, 'prompt:get')
        expect(prompt).toMatchObject({
          kind: 'confirmation',
          confirm: '恢复到 100%',
          cancel: '保持当前缩放',
          danger: false,
        })
        await vi.advanceTimersByTimeAsync(6000)
        invoke(main, 'prompt:respond', prompt.id, scenario)
      }
      await result
      expect(invoke(main, 'prompt:get')).toBeNull()
      expect(mocks.messageBox).toHaveBeenCalledTimes(fallback ? 1 : 0)
      if (scenario === 'confirm' || fallback) expect(setZoomFactor).toHaveBeenCalledWith(1)
      else expect(setZoomFactor).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  }
)

it('静默模式启动桌面分身任务时最小化主窗口并隐藏至托盘不占任务栏', async () => {
  const main = new TestWindow()
  const refresh = vi.fn(() => true)
  const bridge = registerDesktopSession(
    () => main as unknown as BrowserWindow,
    '',
    () => 'zh-CN',
    () => ({ resolution: '1080p' }),
    { refresh }
  )
  bridge.attachForTask({ silent: true })
  expect(main.isMinimized()).toBe(true)
  expect(preview).toBeDefined()
  expect(preview!.setSkipTaskbar).toHaveBeenCalledWith(true)
  expect(refresh).toHaveBeenCalledWith(true)
  preview!.emit('ready-to-show')
  expect(preview!.show).not.toHaveBeenCalled()
  expect(bridge.hiddenToTray).toBe(true)
  expect(bridge.canShowPreview).toBe(true)

  // 非静默模式再次触发时恢复显示预览窗口并取消隐藏任务栏。
  bridge.attachForTask({ silent: false })
  expect(preview!.setSkipTaskbar).toHaveBeenCalledWith(false)
  expect(preview!.show).toHaveBeenCalled()
  expect(bridge.hiddenToTray).toBe(false)
})

it('retiring preview refuses manual and automatic connections until released', async () => {
  vi.useFakeTimers()
  const processRef = process
  vi.stubGlobal(
    'process',
    Object.create(processRef, { platform: { value: 'win32' }, arch: { value: 'x64' } })
  )
  const never = Promise.withResolvers<void>()
  try {
    const { main, window } = openPreview()
    const accepted = { resolution: 'primary' }
    invoke(main, 'open', accepted)
    mocks.waitForStart.mockReturnValueOnce(never.promise)
    mocks.exactDetach.mockReturnValueOnce(never.promise)
    mocks.messageBox.mockResolvedValueOnce({ response: 1 })
    window.emit('close', { preventDefault: vi.fn() })
    await vi.advanceTimersByTimeAsync(5000)
    expect(window.visible).toBe(false)
    expect(window.destroyed).toBe(false)
    expect(invoke(window, 'pending')).toBeNull()
    await expect(invoke(window, 'start', accepted)).resolves.toEqual({
      code: 'preview_unavailable',
    })
    expect(mocks.start).not.toHaveBeenCalled()
    expect(invoke(window, 'control-mode', 'manual')).toEqual({ code: 'busy' })
    expect(() => invoke(main, 'open', { resolution: 'primary' })).toThrow('session_preview_closing')
    expect(() => invoke(main, 'attach-for-task', { silent: true })).toThrow(
      'session_preview_closing'
    )
    await expect(invoke(main, 'connect-for-task')).resolves.toBe('preview_unavailable')
    expect(main.minimized).toBe(false)
    never.resolve()
    await vi.advanceTimersByTimeAsync(1)
    expect(window.destroyed).toBe(true)
    expect(mocks.close).not.toHaveBeenCalled()
  } finally {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})

it.each([false, true])(
  'normal close permits an actual subsequent attach (first carrier connected=%s)',
  async connected => {
    const original = process
    vi.stubGlobal(
      'process',
      Object.create(original, { platform: { value: 'win32' }, arch: { value: 'x64' } })
    )
    const calls: { path: string; action?: string; attachmentId?: string }[] = []
    const actual = await vi.importActual<typeof import('../services/desktopSessionService')>(
      '../services/desktopSessionService'
    )
    actualService = actual.DesktopSessionService
    const request = { resolution: 'primary' }
    const firstDetach = Promise.withResolvers<void>()
    const ack = Promise.withResolvers<void>()
    vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
      const path = new URL(url).pathname.split('/').at(-1)!
      const { action, attachmentId } = JSON.parse(String(opts.body))
      calls.push({ path, action, attachmentId })
      if (path === 'risk') return Response.json({ active: false, activeTasks: false })
      if (path === 'attach')
        return Response.json({
          sessionId: 11,
          size: [600, 400],
          controlMode: 'manual',
          attachmentId,
        })
      if (path === 'view') {
        if (action === 'detach') {
          firstDetach.resolve()
          await ack.promise
        }
        return Response.json({ outcome: 'applied', attachmentId })
      }
      throw Error('unexpected request: ' + path)
    })
    function setBounds(win: TestWindow) {
      const fn = mocks.on.mock.calls.find(([name]) => name === 'desktop-session:bounds')![1]
      fn(
        { sender: win.webContents, senderFrame: win.webContents.mainFrame },
        { x: 0, y: 0, width: 600, height: 400 }
      )
    }
    try {
      const { main, window, bridge } = openPreview()
      setBounds(window)
      if (connected) await expect(invoke(window, 'start', request)).resolves.toEqual({})
      window.emit('close', { preventDefault() {} })
      if (connected) {
        await firstDetach.promise
        expect(window.destroyed).toBe(false)
        expect(() => invoke(main, 'open', request)).toThrow('busy')
        ack.resolve()
      }
      await vi.waitFor(() => expect(window.destroyed).toBe(true))
      invoke(main, 'open', request)
      const next = preview!
      expect(next).not.toBe(window)
      setBounds(next)
      await expect(invoke(next, 'start', request)).resolves.toEqual({})
      const tokens = calls.filter(row => row.path === 'attach').map(row => row.attachmentId)
      expect(new Set(tokens).size).toBe(connected ? 2 : 1)
      expect(calls.filter(row => row.action === 'detach').map(row => row.attachmentId)).toEqual(
        connected ? [tokens[0]] : []
      )
      expect(calls.some(row => row.path === 'shutdown')).toBe(false)
      bridge.finalizePreviewForQuit()
    } finally {
      ack.resolve()
      actualService = undefined
      vi.unstubAllGlobals()
    }
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '连接中先最小化，收到可见的挂载结果后再次停放',
  () => {
    const { window } = openPreview()
    window.minimize()
    mocks.changeWindow.mockClear()
    emitState?.({ ...snapshot, state: 'connected', sessionId: 7, windowState: 'visible' })
    expect(mocks.changeWindow).toHaveBeenCalledWith('minimized')
  }
)

it
  .runIf(process.platform === 'win32' && process.arch === 'x64')
  .each(['cancel', 'logoff'] as const)(
  '设置页禁用未接管分身必须确认且不暴露令牌 %s',
  async action => {
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    mocks.closeRisk.mockResolvedValueOnce({
      adopted: false,
      controlMode: null,
      sessionToken: 'private-token',
      active: true,
      activeTasks: false,
      unmanagedPrograms: true,
      unmanagedProcesses: ['editor.exe'],
    })
    const closing = invoke(main, 'logout', 'disable')
    await vi.waitFor(() =>
      expect(invoke(main, 'prompt:get')).toMatchObject({
        kind: 'disable',
        risk: { unmanagedProcesses: ['editor.exe'] },
      })
    )
    const prompt = invoke(main, 'prompt:get')
    expect(mocks.closeRisk).toHaveBeenCalledWith('manual')
    expect(prompt.risk).not.toHaveProperty('sessionToken')
    expect(mocks.close).not.toHaveBeenCalled()
    invoke(main, 'prompt:respond', prompt.id, action)
    await expect(closing).resolves.toBe(action === 'logoff' ? 'logged-off' : 'cancelled')
    if (action === 'logoff')
      expect(mocks.close).toHaveBeenCalledWith({
        logoff: true,
        source: 'disable',
        sessionToken: 'private-token',
      })
    else expect(mocks.close).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64').each([true, false])(
  '有运行或待执行任务时不允许一键禁用，运行中=%s',
  async activeTasks => {
    const main = new TestWindow()
    registerDesktopSession(
      () => main as unknown as BrowserWindow,
      '',
      () => 'en-US'
    )
    mocks.closeRisk.mockResolvedValueOnce({
      active: true,
      activeTasks,
      pendingTasks: !activeTasks,
      controlMode: 'mas',
      adopted: false,
      unmanagedPrograms: false,
      unmanagedProcesses: [],
      sessionToken: 'managed',
    })
    await expect(invoke(main, 'logout', 'disable')).resolves.toBe('in-use')
    expect(invoke(main, 'prompt:get')).toBeNull()
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.detach).not.toHaveBeenCalled()
  }
)

it
  .runIf(process.platform === 'win32' && process.arch === 'x64')
  .each(['manual', 'disable'] as const)(
  '打开预览时从设置页发起 %s，确认和失败提示都属于主窗口',
  async source => {
    const { main, window } = openPreview()
    snapshot.state = 'connected'
    mocks.closeRisk.mockResolvedValueOnce({
      active: true,
      activeTasks: false,
      controlMode: 'mas',
      adopted: false,
      unmanagedPrograms: false,
      unmanagedProcesses: [],
      sessionToken: 'confirmed',
    })
    mocks.close.mockRejectedValueOnce(new Error('session_in_use'))
    const closing = invoke(main, 'logout', source)
    await vi.waitFor(() => expect(invoke(main, 'prompt:get')?.risk).toBeDefined())
    expect(invoke(window, 'prompt:get')).toBeNull()
    invoke(main, 'prompt:respond', invoke(main, 'prompt:get').id, 'logoff')
    await vi.waitFor(() =>
      expect(invoke(main, 'prompt:get')).toMatchObject({
        kind: 'close-failed',
        reason: 'session_in_use',
      })
    )
    invoke(main, 'prompt:respond', invoke(main, 'prompt:get').id, 'acknowledge')
    await expect(closing).resolves.toBe('unverified')
    expect(window.destroyed).toBe(false)
    expect(mocks.detach).not.toHaveBeenCalled()
  }
)

it.runIf(process.platform === 'win32' && process.arch === 'x64')(
  '托盘偏好实时生效，入口创建失败时保留任务栏，创建成功后可恢复预览',
  () => {
    const preferences = { minimizeToTray: false }
    const refresh = vi.fn(() => false)
    const { bridge, main, window } = openPreview(preferences, refresh)
    window.minimize()
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('minimized')
    expect(window.hide).not.toHaveBeenCalled()
    preferences.minimizeToTray = true
    bridge.refreshMinimizePreference()
    expect(bridge.hiddenToTray).toBe(false)
    expect(window.skipTaskbar).toBe(false)
    refresh.mockReturnValue(true)
    bridge.refreshMinimizePreference()
    expect(bridge.hiddenToTray).toBe(true)
    expect(window.skipTaskbar).toBe(true)
    expect(window.isVisible()).toBe(false)
    expect(bridge.canShowPreview).toBe(true)
    preferences.minimizeToTray = false
    bridge.refreshMinimizePreference()
    expect(window.showInactive).toHaveBeenCalledOnce()
    expect(window.isMinimized()).toBe(true)
    preferences.minimizeToTray = true
    bridge.refreshMinimizePreference()
    bridge.showPreview()
    expect(window.skipTaskbar).toBe(false)
    expect(window.isVisible()).toBe(true)
    expect(mocks.changeWindow).toHaveBeenLastCalledWith('visible')
    window.minimize()
    invoke(main, 'open', { queueIds: [], resolution: 'primary' })
    expect(bridge.hiddenToTray).toBe(false)
    expect(window.focus).toHaveBeenCalled()
  }
)
