import { EventEmitter } from 'node:events'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { registerLocalRdp } from './localRdpHandlers'

const { handle, authorize, windows, showMessageBox } = vi.hoisted(() => ({
  handle: vi.fn(),
  authorize: vi.fn(() => true),
  showMessageBox: vi.fn(async () => ({ response: 0 })),
  windows: [] as (EventEmitter & {
    show: ReturnType<typeof vi.fn>
    focus: ReturnType<typeof vi.fn>
    isDestroyed: () => boolean
  })[],
}))

vi.mock('electron', () => ({
  app: { on: vi.fn() },
  ipcMain: { handle },
  dialog: { showMessageBox },
  BrowserWindow: class extends EventEmitter {
    private destroyed = false
    show = vi.fn()
    hide = vi.fn()
    focus = vi.fn()
    setTitle = vi.fn()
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
      return Response.json(state('idle'))
    })
    registerLocalRdp(() => ({}) as Electron.BrowserWindow)
    const invoke = handle.mock.calls[0][1]
    const connecting = invoke({}, 'connect', { id: 'one' })
    expect(windows[0].show).not.toHaveBeenCalled()
    expect(calls[0].body).toMatchObject({ id: 'one', hwnd: '42' })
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
          hwnd: '42',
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
    expect(showMessageBox).toHaveBeenCalledOnce()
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
    const fetch = vi.fn(async () =>
      Response.json({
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
      expect(showMessageBox).toHaveBeenCalledOnce()
      expect(fetch).toHaveBeenCalledTimes(1)
      quitting = outcome === 'app-quit'
      answer({ response: outcome === 'cancel' ? 0 : quitting ? 2 : 1 })
      // Wait one event-loop turn for the native response and host ACK.
      await new Promise(resolve => setTimeout(resolve, 0))
      expect(windows[0].isDestroyed()).toBe(outcome === 'detach')
      expect(fetch).toHaveBeenCalledTimes(outcome === 'detach' ? 2 : 1)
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
  const fetch = vi.fn(async () => Response.json(snapshot))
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
