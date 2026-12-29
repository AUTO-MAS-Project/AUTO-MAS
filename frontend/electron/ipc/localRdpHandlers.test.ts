import { EventEmitter } from 'node:events'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { registerLocalRdp } from './localRdpHandlers'
import type { LocalRdpComponentStatus } from '../services/localRdpProtocol'
import { LocalRdpComponentError } from '../services/localRdpComponentService'

const { handle, authorize, windows, showMessageBox, electronApp } = vi.hoisted(() => ({
  electronApp: { on: vi.fn(), getLocale: () => 'zh-CN', isPackaged: false, getPath: vi.fn() },
  handle: vi.fn(),
  authorize: vi.fn(() => true),
  showMessageBox: vi.fn(async () => ({ response: 0 })),
  windows: [] as (EventEmitter & {
    show: ReturnType<typeof vi.fn>
    focus: ReturnType<typeof vi.fn>
    isDestroyed: () => boolean
  })[],
}))

vi.mock('../services/previewChild', () => ({
  loadPreviewChild: () => ({ create: () => 99n, layout: vi.fn() }),
}))

vi.mock('electron', () => ({
  app: electronApp,
  net: { request: vi.fn() },
  ipcMain: { handle },
  dialog: { showMessageBox },
  BrowserWindow: class extends EventEmitter {
    private destroyed = false
    show = vi.fn()
    hide = vi.fn()
    focus = vi.fn()
    setTitle = vi.fn()
    setMenu = vi.fn()
    webContents = Object.assign(new EventEmitter(), {
      send: vi.fn(),
      setWindowOpenHandler: vi.fn(),
      mainFrame: { url: '' },
      isDestroyed: () => false,
    })
    loadFile = vi.fn(async (file: string) => {
      this.webContents.mainFrame.url = (await import('node:url')).pathToFileURL(file).href
    })
    isVisible() {
      return true
    }
    isMinimized() {
      return false
    }
    constructor() {
      super()
      windows.push(this)
    }
    isDestroyed() {
      return this.destroyed
    }
    destroy() {
      this.destroyed = true
      this.emit('closed')
    }
    getContentBounds() {
      return { width: 800, height: 600 }
    }
    getNativeWindowHandle() {
      const buffer = Buffer.alloc(8)
      buffer.writeBigUInt64LE(42n)
      return buffer
    }
  },
}))
vi.mock('./analyticsHandlers', () => ({ isApplicationWindowSender: authorize }))
vi.mock('./initializationHandlers', () => ({ getLocalApiEndpoint: () => 'http://127.0.0.1:36164' }))
vi.mock('../services/desktopSessionControl', () => ({ desktopSessionControlToken: 'test' }))

afterEach(() => {
  electronApp.isPackaged = false
  vi.useRealTimers()
  vi.unstubAllGlobals()
  handle.mockClear()
  authorize.mockReset().mockReturnValue(true)
  windows.splice(0)
  showMessageBox.mockReset()
  showMessageBox.mockResolvedValue({ response: 0 })
})

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '恢复只接受主窗口发送的事务编号',
  async () => {
    const transactionId = 'c54d39bf-2442-4679-a841-a914599dd3b1'
    const fetch = vi.fn(async () => Response.json({ state: 'rolled_back' }))
    vi.stubGlobal('fetch', fetch)
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    authorize.mockReturnValue(false)
    await expect(invoke({}, 'recover', { transactionId })).rejects.toThrow(
      'local_preview_unavailable'
    )
    authorize.mockReturnValue(true)
    await expect(invoke({}, 'recover', { transactionId: '../arbitrary' })).rejects.toThrow(
      'local_preview_input_invalid'
    )
    expect(fetch).not.toHaveBeenCalled()
    await expect(invoke({}, 'recover', { transactionId, directory: 'unused' })).resolves.toEqual({
      state: 'rolled_back',
    })
    expect(fetch).toHaveBeenCalledWith(
      'http://127.0.0.1:36164/internal/execution-session/local-preview/recover',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ transactionId }) })
    )
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '解锁请求只允许主窗口发起',
  async () => {
    const fetch = vi.fn(async () =>
      Response.json({ state: 'completed', detection: { checks: [] } })
    )
    vi.stubGlobal('fetch', fetch)
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    authorize.mockReturnValue(false)
    await expect(invoke({}, 'unlock')).rejects.toThrow('local_preview_unavailable')
    authorize.mockReturnValue(true)
    await expect(invoke({}, 'unlock')).resolves.toEqual({
      state: 'completed',
      detection: { checks: [] },
    })
    expect(fetch).toHaveBeenCalledWith(
      'http://127.0.0.1:36164/internal/execution-session/local-preview/unlock',
      expect.objectContaining({ method: 'POST', body: '{}' })
    )
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '自定义 INI 提交只允许主窗口发起并转发到后端',
  async () => {
    const content = '[10.0.29639.1000]\nTest.X64=1\n'
    const detection = { checks: [], versionUncovered: false }
    const fetch = vi.fn(async () => Response.json(detection))
    vi.stubGlobal('fetch', fetch)
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    authorize.mockReturnValue(false)
    await expect(invoke({}, 'saveIni', { content })).rejects.toThrow('local_preview_unavailable')
    authorize.mockReturnValue(true)
    await expect(invoke({}, 'saveIni', { content })).resolves.toEqual(detection)
    expect(fetch).toHaveBeenCalledWith(
      'http://127.0.0.1:36164/internal/execution-session/local-preview/ini',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ content }) })
    )
    await expect(invoke({}, 'saveIni', { content: 1 })).rejects.toThrow(
      'local_preview_input_invalid'
    )
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '等待宿主许可再显示窗口，宿主确认断开后回收窗口',
  async () => {
    vi.useFakeTimers()
    const calls: { path: string; body?: Record<string, unknown> }[] = []
    const channel = { id: 'one', username: 'Test', sid: 'S-1-5-21' }
    const state = (phase: string) => ({
      supported: true,
      mode: 'local-rdp',
      channels: [{ ...channel, phase }],
    })
    let approve!: (response: Response) => void
    vi.stubGlobal('fetch', async (url: string, request: RequestInit) => {
      const path = new URL(url).pathname
      expect(request.headers).toMatchObject({ 'x-mas-desktop-session': 'test' })
      calls.push({ path, body: request.body ? JSON.parse(String(request.body)) : undefined })
      if (path.endsWith('/attach')) return new Promise<Response>(resolve => (approve = resolve))
      return Response.json({ ...state('idle'), detachedRequestId: calls.at(-1)?.body?.requestId })
    })
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    const connecting = invoke({}, 'connect', { id: 'one' })
    expect(windows[0].show).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(calls[0]?.body).toMatchObject({ id: 'one', hwnd: '99' }))
    approve(Response.json(state('connected')))
    await connecting
    expect(windows[0].show).toHaveBeenCalledOnce()
    await invoke({}, 'disconnect', { id: 'one' })
    expect(windows[0].isDestroyed()).toBe(true)
    expect(calls.filter(call => call.path.endsWith('/detach')).map(call => call.body)).toEqual([
      { id: 'one', requestId: calls[0].body?.requestId },
    ])
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '关闭画面窗口只隐藏不断开连接，画面可重新显示，断开连接才分离',
  async () => {
    const calls: { path: string; body?: Record<string, unknown> }[] = []
    let phase = 'idle'
    const channel = () => ({ id: 'one', username: 'Test', sid: 'S-1-5-21', phase })
    vi.stubGlobal('fetch', async (url: string, request: RequestInit) => {
      const path = new URL(url).pathname
      calls.push({ path, body: request.body ? JSON.parse(String(request.body)) : undefined })
      if (path.endsWith('/attach')) {
        expect(JSON.parse(String(request.body))).toMatchObject({
          id: 'one',
          hwnd: '99',
          resolution: '1440p',
        })
        phase = 'connected'
      } else if (path.endsWith('/detach')) {
        phase = 'idle'
      }
      return Response.json({
        supported: true,
        mode: 'local-rdp',
        channels: [channel()],
        detachedRequestId: calls.at(-1)?.body?.requestId,
      })
    })
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    await expect(invoke({}, 'connect', { id: 'one', resolution: '4k' })).rejects.toThrow(
      'local_preview_input_invalid'
    )
    await invoke({}, 'connect', { id: 'one', resolution: '1440p' })
    expect(calls[0].path).toContain('/local-preview/attach')
    expect(windows[0].show).toHaveBeenCalledOnce()

    const closeEvent = { defaultPrevented: false, preventDefault: vi.fn() }
    windows[0].emit('close', closeEvent)
    expect(closeEvent.preventDefault).toHaveBeenCalled()
    await vi.waitFor(() => expect(showMessageBox).toHaveBeenCalledOnce())
    await Promise.resolve()
    expect(windows[0].isDestroyed()).toBe(false)
    expect(calls.some(call => call.path.endsWith('/detach'))).toBe(false)

    await invoke({}, 'show', { id: 'one' })
    expect(windows[0].show).toHaveBeenCalledTimes(2)
    expect(windows[0].focus).toHaveBeenCalledOnce()
    expect(calls.some(call => call.path.endsWith('/attach'))).toBe(true)
    expect(calls.some(call => call.path.endsWith('/detach'))).toBe(false)

    await invoke({}, 'disconnect', { id: 'one' })
    expect(calls.filter(call => call.path.endsWith('/detach'))).toHaveLength(1)
    expect(windows[0].isDestroyed()).toBe(true)
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '卸载请求只允许主窗口发起并转发到后端',
  async () => {
    const response = { state: 'rolled_back', detection: { checks: [] } }
    const fetch = vi.fn(async () => Response.json(response))
    vi.stubGlobal('fetch', fetch)
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    authorize.mockReturnValue(false)
    await expect(invoke({}, 'uninstall')).rejects.toThrow('local_preview_unavailable')
    authorize.mockReturnValue(true)
    await expect(invoke({}, 'uninstall')).resolves.toEqual(response)
    expect(fetch).toHaveBeenCalledWith(
      'http://127.0.0.1:36164/internal/execution-session/local-preview/uninstall',
      expect.objectContaining({ method: 'POST', body: '{}' })
    )
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '关闭或重启前等待已受理系统操作结算，期间仍可查询等待状态',
  async () => {
    let resolveUnlock!: (response: Response) => void
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>(resolve => {
            resolveUnlock = resolve
          })
      )
    )
    const service = registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    const waitIdle = handle.mock.calls.find(call => call[0] === 'local-rdp:wait-idle')?.[1]
    expect(waitIdle).toBeDefined()
    const unlock = invoke({}, 'unlock')
    const waiting = service.waitForSystemOperations()
    let idleHandlerDone = false
    const idleHandler = Promise.resolve(waitIdle({})).then(() => {
      idleHandlerDone = true
    })
    let settled = false
    void waiting.then(() => {
      settled = true
    })
    await Promise.resolve()
    expect(service.pendingSystemOperations).toBe(true)
    expect(settled).toBe(false)
    expect(idleHandlerDone).toBe(false)
    resolveUnlock(Response.json({ state: 'completed' }))
    await expect(unlock).resolves.toEqual({ state: 'completed' })
    await waiting
    await idleHandler
    expect(settled).toBe(true)
    expect(idleHandlerDone).toBe(true)
    expect(service.pendingSystemOperations).toBe(false)
    await service.waitForSystemOperations()
  }
)

it.each(['cancel', 'app-quit', 'detach'] as const)(
  'repeated close stays intercepted until the preview owner settles (%s)',
  async outcome => {
    vi.stubGlobal(
      'process',
      Object.create(process, {
        platform: { value: 'win32' },
        arch: { value: 'x64' },
      })
    )
    const fetch = vi.fn(async (_url: string, opts: RequestInit) =>
      Response.json({
        detachedRequestId: opts.body && JSON.parse(String(opts.body)).requestId,
        channels: [{ id: 'one', username: 'Test', phase: 'connected' }],
      })
    )
    vi.stubGlobal('fetch', fetch)
    let quitting = false
    const service = registerLocalRdp(
      () => ({}) as Electron.BrowserWindow,
      () => quitting
    )
    try {
      await handle.mock.calls[0][1]({}, 'connect', { id: 'one' })
      let answer!: (result: { response: number }) => void
      showMessageBox.mockImplementationOnce(
        () =>
          new Promise(resolve => {
            answer = resolve
          })
      )
      for (let i = 0; i < 2; ++i) {
        const event = { preventDefault: vi.fn() }
        windows[0].emit('close', event)
        expect(event.preventDefault).toHaveBeenCalledOnce()
      }
      await vi.waitFor(() => expect(showMessageBox).toHaveBeenCalledOnce())
      expect(fetch).toHaveBeenCalledTimes(2)
      quitting = outcome === 'app-quit'
      answer({ response: outcome === 'cancel' ? 0 : quitting ? 2 : 1 })
      // Wait one event-loop turn for the native response and host ACK.
      await new Promise(resolve => setTimeout(resolve, 0))
      expect(windows[0].isDestroyed()).toBe(outcome === 'detach')
      expect(fetch).toHaveBeenCalledTimes(outcome === 'detach' ? 3 : 2)
      if (outcome === 'detach') {
        expect(fetch).toHaveBeenLastCalledWith(
          expect.stringContaining('/detach'),
          expect.anything()
        )
      }
    } finally {
      service.finalizePreviewForQuit()
    }
  }
)

it('区分已有会话、挂载于当前 Electron 的窗口和分离后的后台会话', async () => {
  // 此用例只运行本文件模拟的 BrowserWindow/fetch，不依赖 Windows 会话。
  const snapshot = {
    supported: true,
    mode: 'local-rdp',
    busy: true,
    channels: [
      {
        id: 'one',
        username: 'Test',
        phase: 'connected',
        controlMode: 'mas',
        previewState: 'attached',
      },
    ],
  }
  const fetch = vi.fn(async (_url: string, opts: RequestInit) =>
    Response.json({
      ...snapshot,
      detachedRequestId: opts.body && JSON.parse(String(opts.body)).requestId,
    })
  )
  vi.stubGlobal('fetch', fetch)
  const currentProcess = process
  const pretendWindows = Object.create(currentProcess)
  Object.defineProperties(pretendWindows, {
    platform: { value: 'win32' },
    arch: { value: 'x64' },
  })
  vi.stubGlobal('process', pretendWindows)
  const service = registerLocalRdp(() => ({}) as Electron.BrowserWindow)
  vi.stubGlobal('process', currentProcess)
  const invoke = handle.mock.calls[0][1]
  try {
    await expect(invoke({}, 'state')).resolves.toMatchObject({
      channels: [{ phase: 'connected', previewState: 'none' }],
    })
    await expect(invoke({}, 'show', { id: 'one' })).resolves.toMatchObject({
      channels: [{ phase: 'connected', previewState: 'attached' }],
    })
    await expect(invoke({}, 'control', { id: 'one', mode: 'manual' })).resolves.toMatchObject({
      channels: [{ phase: 'connected', previewState: 'attached' }],
    })
    await expect(invoke({}, 'disconnect', { id: 'one' })).resolves.toMatchObject({
      channels: [{ phase: 'connected', previewState: 'none' }],
    })
    expect(windows[0].isDestroyed()).toBe(true)
  } finally {
    service.finalizePreviewForQuit()
  }
})

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '切换只允许主窗口关闭 Windows 子会话，并要求后端确认关闭',
  async () => {
    let quitting = false
    const fetch = vi.fn(async () => Response.json({ disabled: true }))
    vi.stubGlobal('fetch', fetch)
    registerLocalRdp(
      () => ({}) as Electron.BrowserWindow,
      () => quitting
    )
    const invoke = handle.mock.calls[0][1]
    const disable = (expectedMode = 'desktop-session') =>
      invoke({}, 'disableChildForSwitch', { expectedMode })
    authorize.mockReturnValue(false)
    await expect(disable()).rejects.toThrow('local_preview_unavailable')
    authorize.mockReturnValue(true)
    await expect(disable('local-rdp')).rejects.toThrow('local_preview_input_invalid')
    quitting = true
    await expect(disable()).rejects.toThrow('session_app_transition')
    quitting = false
    expect(fetch).not.toHaveBeenCalled()
    await expect(disable()).resolves.toEqual({ disabled: true })
    expect(fetch).toHaveBeenCalledWith(
      'http://127.0.0.1:36164/internal/execution-session/local-mode/disable-child',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ expectedMode: 'desktop-session' }),
      })
    )
    fetch.mockResolvedValueOnce(Response.json({ disabled: false }))
    await expect(disable()).rejects.toThrow('child_session_disable_failed')
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '桌面分身开关只允许主窗口读写，保留未启用状态并验证启用结果',
  async () => {
    const fetch = vi.fn(async () => Response.json({ enabled: false, session: 'none' }))
    vi.stubGlobal('fetch', fetch)
    let quitting = false
    registerLocalRdp(
      () => ({}) as Electron.BrowserWindow,
      () => quitting
    )
    const invoke = handle.mock.calls[0][1]
    const enable = () => invoke({}, 'enableChild', { expectedMode: 'desktop-session' })
    authorize.mockReturnValue(false)
    await expect(invoke({}, 'childState')).rejects.toThrow('local_preview_unavailable')
    await expect(enable()).rejects.toThrow('local_preview_unavailable')
    authorize.mockReturnValue(true)
    quitting = true
    await expect(enable()).rejects.toThrow('session_app_transition')
    quitting = false
    expect(fetch).not.toHaveBeenCalled()
    await expect(invoke({}, 'childState')).resolves.toEqual({ enabled: false, session: 'none' })
    expect(fetch).toHaveBeenLastCalledWith(
      expect.stringMatching(/local-mode\/child$/),
      expect.objectContaining({ method: 'GET' })
    )
    fetch.mockResolvedValueOnce(Response.json({ enabled: true, session: 'unmanaged', id: 7 }))
    await expect(invoke({}, 'childState')).resolves.toEqual({ enabled: true, session: 'unmanaged' })
    fetch.mockResolvedValueOnce(Response.json({ enabled: true, session: 'invalid' }))
    await expect(invoke({}, 'childState')).rejects.toThrow('session_mode_unknown')
    await expect(enable()).rejects.toThrow('child_session_enable_failed')
    fetch.mockResolvedValueOnce(Response.json({ enabled: true }))
    await expect(enable()).resolves.toEqual({ enabled: true })
    expect(fetch).toHaveBeenLastCalledWith(
      expect.stringMatching(/local-mode\/enable-child$/),
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ expectedMode: 'desktop-session' }),
      })
    )
  }
)

it.each([false, true])(
  'binds toolbar to the correct top frame when packaged=%s; never logs off on detach',
  async isPackaged => {
    vi.stubGlobal(
      'process',
      Object.create(process, {
        platform: { value: 'win32' },
        arch: { value: 'x64' },
      })
    )
    electronApp.isPackaged = isPackaged
    const urls: { path: string; body?: Record<string, unknown> }[] = []
    const row = { id: 'A', username: 'Test', sid: 'S-a', phase: 'connected', controlMode: 'manual' }
    const snapshot = { mode: 'local-rdp', supported: true, busy: false, channels: [row] }
    vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
      const path = new URL(url).pathname
      const body = opts.body ? JSON.parse(String(opts.body)) : undefined
      urls.push({ path, body })
      if (path.endsWith('/detach'))
        return Response.json({ ...snapshot, detachedRequestId: body.requestId })
      if (path.endsWith('/task-options')) return Response.json({ targets: [] })
      return Response.json(snapshot)
    })
    const owner = {
      isDestroyed: () => false,
      webContents: { isDestroyed: () => false, send: vi.fn() },
    } as unknown as Electron.BrowserWindow
    let quitting = false
    const service = registerLocalRdp(
      () => owner,
      () => quitting
    )
    try {
      const invoke = handle.mock.calls.find(r => r[0] === 'local-rdp:invoke')![1]
      const toolbar = handle.mock.calls.find(r => r[0] === 'local-rdp:toolbar')![1]
      await invoke({}, 'connect', { id: 'A' })
      const win = windows[0] as unknown as Electron.BrowserWindow
      const sender = win.webContents
      const url = new URL(sender.mainFrame.url)
      expect(url.protocol).toBe('file:')
      expect(url.pathname.endsWith('/dist/local-rdp-preview.html')).toBe(true)
      const event = { sender, senderFrame: sender.mainFrame }
      await expect(
        toolbar({ sender: owner.webContents, senderFrame: sender.mainFrame }, 'detach')
      ).rejects.toThrow()
      await expect(
        toolbar({ sender, senderFrame: { url: sender.mainFrame.url } }, 'control', 'mas')
      ).rejects.toThrow()
      expect((await toolbar(event, 'state')).mode).toBe('manual')
      win.emit('close', { preventDefault: vi.fn() } as unknown as Electron.Event)
      await vi.waitFor(() =>
        expect(sender.send).toHaveBeenCalledWith(
          'local-rdp:prompt',
          expect.objectContaining({ kind: 'close' })
        )
      )
      const prompt = vi.mocked(sender.send).mock.calls.at(-1)?.[1]
      expect(prompt).toMatchObject({ kind: 'close' })
      expect(showMessageBox).not.toHaveBeenCalled()
      await expect(toolbar(event, 'answer', { id: 'old', choice: 'logoff' })).rejects.toThrow()
      await expect(
        toolbar(event, 'answer', { id: prompt.id, choice: 'takeover' })
      ).rejects.toThrow()
      await toolbar(event, 'answer', { id: prompt.id, choice: 'cancel' })
      await expect(toolbar(event, 'answer', { id: prompt.id, choice: 'logoff' })).rejects.toThrow()
      expect(win.isDestroyed()).toBe(false)
      const viewport = {
        x: 12,
        y: 52,
        width: 776,
        height: 536,
        clientWidth: 800,
        clientHeight: 600,
      }
      await expect(toolbar(event, 'bounds', { ...viewport, y: -1 })).rejects.toThrow(
        'local_preview_input_invalid'
      )
      await expect(
        toolbar({ sender, senderFrame: { url: sender.mainFrame.url } }, 'bounds', viewport)
      ).rejects.toThrow('local_preview_unavailable')
      await toolbar(event, 'bounds', viewport)
      await expect(toolbar(event, 'run', '00000000-0000-4000-8000-000000000000')).rejects.toThrow()
      await toolbar(event, 'tasks')
      await toolbar(event, 'cancel')
      await expect(toolbar(event, 'control', 'mas')).rejects.toThrow(
        'local_preview_control_unconfirmed'
      )
      row.controlMode = 'mas'
      await expect(toolbar(event, 'control', 'mas')).resolves.toBe('mas')
      expect(urls.find(r => r.path.endsWith('/control-mode'))?.body).toMatchObject({
        id: 'A',
        mode: 'mas',
      })
      quitting = true
      await expect(toolbar(event, 'detach')).rejects.toThrow()
      quitting = false
      await toolbar(event, 'detach', { id: 'B' })
      expect(urls.filter(r => r.path.endsWith('/detach')).map(r => r.body?.id)).toEqual(['A'])
      expect(urls.some(r => r.path.endsWith('/close'))).toBe(false)
      await expect(toolbar(event, 'state')).rejects.toThrow()
    } finally {
      service.finalizePreviewForQuit()
    }
  }
)

it.each([
  [0, false],
  [1, false],
  [0, true],
  [1, true],
] as const)('confirms detached logoff (response %i, fallback %s)', async (response, fallback) => {
  vi.stubGlobal(
    'process',
    Object.create(process, {
      platform: { value: 'win32' },
      arch: { value: 'x64' },
    })
  )
  const sessionToken = 'a'.repeat(32)
  const calls: { path: string; body: unknown }[] = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const path = new URL(url).pathname
    calls.push({ path, body: options.body && JSON.parse(String(options.body)) })
    if (path.endsWith('/logoff-target')) return Response.json({ username: 'Test', sessionToken })
    return Response.json({ channels: [] })
  })
  showMessageBox.mockResolvedValueOnce({ response })
  const owner = { isDestroyed: () => false } as Electron.BrowserWindow
  const confirm = vi.fn(async (_owner: Electron.BrowserWindow, _copy: unknown) =>
    fallback ? null : response === 1
  )
  registerLocalRdp(() => owner, undefined, undefined, undefined, confirm)
  const invoke = handle.mock.calls[0][1]
  const result = await invoke({}, 'logoff', { id: 'one', sessionToken: 'untrusted' })
  expect(confirm).toHaveBeenCalledWith(
    owner,
    expect.objectContaining({
      danger: true,
      message: expect.stringContaining('Test'),
      confirm: '注销通道',
    })
  )
  expect(confirm.mock.calls[0]?.[1]).not.toHaveProperty('sessionToken')
  expect(showMessageBox).toHaveBeenCalledTimes(fallback ? 1 : 0)
  if (fallback)
    expect(showMessageBox).toHaveBeenCalledWith(
      owner,
      expect.objectContaining({
        message: expect.stringContaining('Test'),
        defaultId: 0,
        cancelId: 0,
      })
    )
  expect(calls.filter(call => call.path.endsWith('/logoff')).map(call => call.body)).toEqual(
    response === 1 ? [{ id: 'one', sessionToken }] : []
  )
  expect(result).not.toHaveProperty('sessionToken')
  expect(windows).toHaveLength(0)
})

it('does not reveal a preview when its attach reply arrives during detach', async () => {
  vi.stubGlobal(
    'process',
    Object.create(process, {
      platform: { value: 'win32' },
      arch: { value: 'x64' },
    })
  )
  let attachReply!: (response: Response) => void
  let detachReply!: (response: Response) => void
  const connection = { id: 'one', username: 'Test', phase: 'connected', controlMode: 'manual' }
  const status = { channels: [connection] }
  let token: string | undefined
  const fetched = vi.fn(async (url: string, opts: RequestInit) => {
    if (opts.body) token = JSON.parse(String(opts.body)).requestId
    if (url.endsWith('/attach')) return new Promise<Response>(resolve => (attachReply = resolve))
    if (url.endsWith('/detach')) return new Promise<Response>(resolve => (detachReply = resolve))
    return Response.json(status)
  })
  vi.stubGlobal('fetch', fetched)
  const service = registerLocalRdp(() => ({}) as Electron.BrowserWindow)
  try {
    const invoke = handle.mock.calls[0][1]
    const attached = invoke({}, 'connect', { id: 'one' })
    await vi.waitFor(() => expect(attachReply).toBeTypeOf('function'))
    const detached = invoke({}, 'disconnect', { id: 'one' })
    await vi.waitFor(() => expect(detachReply).toBeTypeOf('function'))
    attachReply(Response.json(status))
    await attached
    expect(windows[0].show).not.toHaveBeenCalled()
    expect(windows[0].isDestroyed()).toBe(false)
    detachReply(Response.json({ channels: [], detachedRequestId: token }))
    await detached
    expect(windows[0].isDestroyed()).toBe(true)
  } finally {
    service.finalizePreviewForQuit()
  }
})

it('local-rdp:open-for-task respects silent mode and saved resolution', async () => {
  vi.stubGlobal(
    'process',
    Object.create(process, {
      platform: { value: 'win32' },
      arch: { value: 'x64' },
    })
  )
  const main = {
    isDestroyed: () => false,
    isVisible: () => true,
    isMinimized: () => false,
    minimize: vi.fn(),
  }
  const calls: { url: string; body?: unknown }[] = []
  const connection = { id: 'one', username: 'Test', phase: 'connected', controlMode: 'mas' }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
      return Response.json({ channels: [connection] })
    })
  )
  const service = registerLocalRdp(
    () => main as unknown as Electron.BrowserWindow,
    () => false,
    () => ({ resolution: '1440p' })
  )
  try {
    const openForTask = handle.mock.calls.find(call => call[0] === 'local-rdp:open-for-task')?.[1]
    expect(openForTask).toBeTypeOf('function')
    await openForTask({}, 'one', { silent: true })
    expect(main.minimize).toHaveBeenCalledOnce()
    expect(windows).toHaveLength(0)

    await openForTask({}, 'one', { silent: false })
    expect(windows).toHaveLength(1)
    expect(windows[0].show).toHaveBeenCalledOnce()
    expect(calls.find(c => c.url.endsWith('/attach'))?.body).toMatchObject({
      id: 'one',
      resolution: '1440p',
    })
  } finally {
    service.finalizePreviewForQuit()
  }
})

it.each(['force', 'confirmed-exit'] as const)(
  'backend lost with two previews: %s never logs off or closes the wrong owner',
  async choice => {
    vi.stubGlobal(
      'process',
      Object.create(process, { platform: { value: 'win32' }, arch: { value: 'x64' } })
    )
    vi.useFakeTimers()
    const calls: string[] = []
    const silent = Promise.withResolvers<Response>()
    const detached = Promise.withResolvers<Response>()
    const snapshot = {
      channels: ['A', 'B'].map(id => ({
        id,
        phase: 'connected',
        username: id,
        controlMode: 'mas',
        activeTasks: true,
      })),
    }
    let token: string | undefined
    vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
      calls.push(url)
      if (url.endsWith('/detach')) {
        token = JSON.parse(String(opts.body)).requestId
        return detached.promise
      }
      return url.endsWith('/state') ? silent.promise : Response.json(snapshot)
    })
    const service = registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    try {
      await invoke({}, 'connect', { id: 'A' })
      await invoke({}, 'connect', { id: 'B' })
      windows[0].emit('close', { preventDefault: vi.fn() })
      if (choice === 'confirmed-exit') service.backendExited()
      else {
        await vi.advanceTimersByTimeAsync(4999)
        expect(showMessageBox).not.toHaveBeenCalled()
        expect(windows.every(w => !w.isDestroyed())).toBe(true)
        showMessageBox.mockResolvedValueOnce({ response: 1 })
        await vi.advanceTimersByTimeAsync(1)
        expect((windows[0] as unknown as { hide: () => void }).hide).toHaveBeenCalledOnce()
        // The live transport is still parented to this HWND; do not destroy it
        // until the exact detach is acknowledged, even for a MAS-owned task.
        expect(windows[0].isDestroyed()).toBe(false)
        expect(calls.filter(url => url.endsWith('/detach'))).toHaveLength(1)
        detached.resolve(Response.json({ ...snapshot, detachedRequestId: token }))
        await vi.advanceTimersByTimeAsync(1)
      }
      expect(windows[0].isDestroyed()).toBe(true)
      expect(windows[1].isDestroyed()).toBe(choice === 'confirmed-exit')
      silent.resolve(Response.json(snapshot))
      await vi.advanceTimersByTimeAsync(1)
      expect(calls.some(url => /\/(close|logoff|shutdown)$/.test(url))).toBe(false)
    } finally {
      service.finalizePreviewForQuit()
    }
  }
)

it.each([true, false])(
  'checks live occupancy before window logout: active=%s, follow-up queued',
  async activeTasks => {
    vi.stubGlobal(
      'process',
      Object.create(process, { platform: { value: 'win32' }, arch: { value: 'x64' } })
    )
    const urls: string[] = []
    const service = registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const row = {
      id: 'one',
      phase: 'connected',
      username: 'A',
      activeTasks,
      pendingTasks: true,
      activeTaskNames: activeTasks ? ['A task'] : [],
    }
    vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
      urls.push(url)
      return Response.json({
        channels: [row],
        detachedRequestId: opts.body && JSON.parse(String(opts.body)).requestId,
      })
    })
    try {
      await handle.mock.calls[0][1]({}, 'connect', { id: 'one' })
      showMessageBox.mockResolvedValueOnce({ response: activeTasks ? 1 : 2 })
      windows[0].emit('close', { preventDefault: vi.fn() })
      await vi.waitFor(() => expect(windows[0].isDestroyed()).toBe(true))
      expect(showMessageBox).toHaveBeenCalledWith(
        windows[0],
        expect.objectContaining({
          buttons: activeTasks ? ['取消', '关闭预览'] : ['取消', '关闭预览', '注销通道'],
          detail: expect.stringContaining('待执行任务'),
        })
      )
      expect(urls.some(url => url.endsWith('/close'))).toBe(!activeTasks)
      expect(urls.some(url => url.endsWith('/detach'))).toBe(activeTasks)
    } finally {
      service.finalizePreviewForQuit()
    }
  }
)

it('settings can retry only the exact hidden preview after four failed detaches, without signing out', async () => {
  vi.stubGlobal(
    'process',
    Object.create(process, { platform: { value: 'win32' }, arch: { value: 'x64' } })
  )
  vi.useFakeTimers()
  const calls: string[] = []
  const ids: string[] = []
  const silent = Promise.withResolvers<Response>()
  const snapshot = {
    supported: true,
    mode: 'local-rdp',
    busy: true,
    channels: [
      { id: 'A', phase: 'connected', username: 'A', controlMode: 'mas', activeTasks: true },
    ],
  }
  let online = false
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    calls.push(url)
    if (url.endsWith('/detach')) {
      const { requestId } = JSON.parse(String(opts.body))
      ids.push(requestId)
      return Response.json(online ? { ...snapshot, detachedRequestId: requestId } : snapshot)
    }
    if (url.endsWith('/state') && !online) return silent.promise
    return Response.json(snapshot)
  })
  const service = registerLocalRdp(() => ({}) as Electron.BrowserWindow)
  const invoke = handle.mock.calls[0][1]
  try {
    await invoke({}, 'connect', { id: 'A' })
    showMessageBox.mockResolvedValueOnce({ response: 1 })
    windows[0].emit('close', { preventDefault: vi.fn() })
    await vi.advanceTimersByTimeAsync(24000)
    expect(ids).toHaveLength(4)
    expect(windows[0].isDestroyed()).toBe(false)
    online = true
    const waiting = (await invoke({}, 'state')).channels[0]
    expect(waiting).toMatchObject({
      previewState: 'unconfirmed',
      retryRequestId: ids[0],
      activeTasks: true,
    })
    await expect(invoke({}, 'logoff', { id: 'A' })).rejects.toThrow('session_preview_closing')
    await invoke({}, 'retryDetach', { id: 'A', requestId: 'wrong' })
    expect(ids).toHaveLength(4)
    await invoke({}, 'retryDetach', { id: 'A', requestId: waiting.retryRequestId })
    await vi.advanceTimersByTimeAsync(1)
    expect(ids).toEqual(Array(5).fill(waiting.retryRequestId))
    expect(windows[0].isDestroyed()).toBe(true)
    expect((await invoke({}, 'state')).channels[0]).toMatchObject({
      previewState: 'none',
      activeTasks: true,
    })
    expect(calls.filter(url => url.endsWith('/attach'))).toHaveLength(1)
    expect(calls.some(url => /\/(close|logoff|shutdown)$/.test(url))).toBe(false)
  } finally {
    // The original read started before force-close; a late state reply is not permission to log off.
    silent.resolve(Response.json(snapshot))
    service.finalizePreviewForQuit()
  }
})

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '组件状态、按需下载进度转发与取消仅允许主窗口调用',
  async () => {
    const send = vi.fn()
    const owner = {
      isDestroyed: () => false,
      webContents: { isDestroyed: () => false, send },
    } as unknown as Electron.BrowserWindow
    const missing = {
      status: 'missing' as const,
      requiredVersion: 'v0.1.0',
      installedVersion: null,
      devLocked: false,
      filesReady: false,
      localRdpReady: false,
      rdpWrapperReady: false,
      downloading: false,
    }
    const ready = {
      ...missing,
      status: 'ready' as const,
      installedVersion: 'v0.1.0',
      filesReady: true,
      localRdpReady: true,
      rdpWrapperReady: true,
    }
    const componentService = {
      getStatus: vi.fn((): LocalRdpComponentStatus => missing),
      downloadComponent: vi.fn(async (onProgress?: (p: unknown) => void) => {
        onProgress?.({
          phase: 'downloading',
          version: 'v0.1.0',
          loadedBytes: 50,
          totalBytes: 100,
          percent: 50,
        })
        return ready
      }),
      cancelDownload: vi.fn(() => missing),
    }
    registerLocalRdp(
      () => owner,
      undefined,
      undefined,
      undefined,
      undefined,
      componentService as never
    )
    const invoke = handle.mock.calls[0][1]

    authorize.mockReturnValue(false)
    await expect(invoke({}, 'componentStatus')).rejects.toThrow('local_preview_unavailable')
    authorize.mockReturnValue(true)

    await expect(invoke({}, 'componentStatus')).resolves.toEqual(missing)
    await expect(invoke({}, 'downloadComponent')).resolves.toEqual(ready)
    expect(send).toHaveBeenCalledWith('local-rdp:component-progress', {
      phase: 'downloading',
      version: 'v0.1.0',
      loadedBytes: 50,
      totalBytes: 100,
      percent: 50,
    })
    expect(send).toHaveBeenCalledWith('local-rdp:component-status', {
      ...ready,
      outcome: 'installed',
    })

    componentService.downloadComponent.mockRejectedValueOnce(
      new Error('local_rdp_component_network_error')
    )
    const failedStatus = { ...missing, error: 'local_rdp_component_network_error' }
    componentService.getStatus.mockReturnValueOnce(failedStatus)
    await expect(invoke({}, 'downloadComponent')).rejects.toThrow(
      'local_rdp_component_network_error'
    )
    expect(send).toHaveBeenCalledWith('local-rdp:component-status', {
      ...failedStatus,
      outcome: 'failed',
    })

    componentService.downloadComponent.mockRejectedValueOnce(
      new LocalRdpComponentError('local_rdp_component_cancelled')
    )
    componentService.getStatus.mockReturnValueOnce(ready)
    await expect(invoke({}, 'downloadComponent')).rejects.toThrow('local_rdp_component_cancelled')
    expect(send).toHaveBeenCalledWith('local-rdp:component-status', {
      ...ready,
      outcome: 'cancelled',
    })

    await expect(invoke({}, 'cancelComponentDownload')).resolves.toEqual(missing)
    expect(componentService.cancelDownload).toHaveBeenCalledTimes(1)
  }
)

it.skipIf(process.platform !== 'win32' || process.arch !== 'x64')(
  '实际 IPC 创建组件服务时使用当前 Electron 用户目录缓存而非共享组件目录',
  async () => {
    const { join } = await import('node:path')
    const componentModule = await import('../services/localRdpComponentService')
    const userData = join('C:', 'Users', 'Example', 'AppData', 'Roaming', 'AUTO-MAS')
    electronApp.getPath.mockReturnValue(userData)
    const componentService = {
      getStatus: vi.fn((): LocalRdpComponentStatus => ({
        status: 'missing',
        requiredVersion: 'v0.1.0',
        installedVersion: null,
        filesReady: false,
        downloading: false,
        devLocked: false,
        localRdpReady: false,
        rdpWrapperReady: false,
      })),
      downloadComponent: vi.fn(),
      cancelDownload: vi.fn(),
    }
    const factory = vi
      .spyOn(componentModule, 'createLocalRdpComponentService')
      .mockReturnValue(componentService)
    try {
      registerLocalRdp(() => ({}) as Electron.BrowserWindow)
      const invoke = handle.mock.calls[0][1]
      await invoke({}, 'componentStatus')
      expect(factory).toHaveBeenCalledTimes(1)
      const options = factory.mock.calls[0][0]
      expect(options.downloadCacheDir?.()).toBe(join(userData, '.local-rdp-download'))
      expect(electronApp.getPath).toHaveBeenCalledWith('userData')
    } finally {
      factory.mockRestore()
      electronApp.getPath.mockReset()
    }
  }
)
