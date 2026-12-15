import { afterEach, expect, it, vi } from 'vite-plus/test'
import { DesktopSessionService } from './desktopSessionService'

vi.mock('../ipc/initializationHandlers', () => ({
  getLocalApiEndpoint: () => 'http://127.0.0.1:36164',
}))
vi.mock('./desktopSessionControl', () => ({ desktopSessionControlToken: 'test' }))
const { begin } = vi.hoisted(() => ({ begin: vi.fn(() => ({ finish: vi.fn() })) }))
vi.mock('./featureAnalytics', () => ({ beginMainFeature: begin }))
afterEach(() => {
  begin.mockClear()
  vi.unstubAllGlobals()
})

it.each(['split', 'desktop', 'cancel', null, 'abort'] as const)(
  '按托管确认混合队列，预览关闭只分离 %s',
  async choice => {
    const calls: { path: string; body: Record<string, unknown> }[] = []
    vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
      const path = new URL(url).pathname
      const body = JSON.parse(String(options.body))
      calls.push({ path, body })
      if (path.endsWith('/attach'))
        return Response.json({
          sessionId: 7,
          controlMode: 'manual',
          size: [1920, 1080],
        })
      if (path.endsWith('/view')) return Response.json({})
      const queue = { queueId: 'q', targetKind: 'queue', label: 'Queue', code: '', taskId: '' }
      return Response.json({
        results: [
          body.preview
            ? {
                ...queue,
                items: [
                  { itemId: 'one', scriptId: 's', label: 'supported' },
                  { itemId: 'two', scriptId: 'g', label: 'general', reason: 'unsupported_config' },
                  { itemId: 'three', scriptId: 's', label: 'supported' },
                ],
              }
            : { ...queue, taskId: 'accepted' },
        ],
      })
    })
    const accepted = vi.fn()
    const service = new DesktopSessionService(vi.fn(), accepted)
    const keepConnected = choice === 'cancel' || choice === 'abort'
    if (keepConnected) {
      service.snapshot = {
        ...service.snapshot,
        state: 'connected',
        sessionId: 7,
        controlMode: 'manual',
      }
    }
    let confirm!: (value: 'split' | 'desktop' | 'cancel' | null) => void
    const confirmTaskDispatch = vi.fn(
      () =>
        new Promise<'split' | 'desktop' | 'cancel' | null>(resolve => {
          confirm = resolve
        })
    )
    const started = service.start({ queueIds: ['q'], resolution: '1080p' }, 42n, [0, 0, 960, 540], {
      confirmTaskDispatch,
    })
    await vi.waitFor(() => expect(confirmTaskDispatch).toHaveBeenCalledOnce())
    expect(calls).toEqual([
      {
        path: '/internal/execution-session/temporary',
        body: { targets: ['q'], preview: true },
      },
    ])
    expect(begin).not.toHaveBeenCalled()
    expect(accepted).not.toHaveBeenCalled()
    expect(confirmTaskDispatch).toHaveBeenCalledWith({
      desktop: [
        expect.objectContaining({ label: 'supported' }),
        expect.objectContaining({ label: 'supported' }),
      ],
      main: [expect.objectContaining({ label: 'general' })],
    })
    if (choice === 'abort') service.cancelPreviewStart()
    confirm(choice === 'abort' ? 'split' : choice)
    const result = await started
    expect(service.snapshot.busy).toBe(false)
    if (!choice || choice === 'cancel' || choice === 'abort') {
      expect(result).toEqual({ queues: [] })
      expect(service.snapshot.sessionId).toBe(keepConnected ? 7 : undefined)
      expect(service.snapshot.controlMode).toBe(keepConnected ? 'manual' : undefined)
      expect(calls).toHaveLength(1)
      expect(begin).not.toHaveBeenCalled()
      expect(accepted).not.toHaveBeenCalled()
    } else {
      expect(calls.map(call => call.path.split('/').at(-1))).toEqual([
        'temporary',
        'attach',
        'temporary',
      ])
      expect(calls[1].body.owner).toBe('42')
      expect(calls[2].body).toEqual({
        targets: ['q'],
        confirmedMain: choice === 'split' ? [['two', 'g']] : [],
      })
      expect(result.queues[0].taskId).toBe('accepted')
      expect(accepted).toHaveBeenCalledOnce()
    }
    await service.detach()
    expect(calls.at(-1)?.body).toEqual({ action: 'detach' })
    expect(calls.some(call => call.path.includes('shutdown'))).toBe(false)
  }
)

it('同步宿主控制方式，并在宿主自动注销后清除预览状态', async () => {
  vi.useFakeTimers()
  const connected = { sessionId: 7, size: [1920, 1080], activeTasks: false }
  const changed = vi.fn()
  const calls: { route: string; body: Record<string, unknown> }[] = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const route = new URL(url).pathname.split('/').at(-1)!
    calls.push({ route, body: JSON.parse(String(options.body)) })
    if (route === 'attach') {
      return Response.json({ ...connected, controlMode: 'manual' })
    }
    if (route === 'control-mode') {
      return Response.json({ ...connected, controlMode: 'mas' })
    }
    if (route === 'status') {
      return Response.json({ sessionId: null, controlMode: null })
    }
    throw new Error(route)
  })
  try {
    const service = new DesktopSessionService(changed, vi.fn())
    await service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
    expect(service.snapshot.controlMode).toBe('manual')
    await expect(service.setControlMode('mas')).resolves.toMatchObject({ controlMode: 'mas' })
    expect(calls[1]).toEqual({ route: 'control-mode', body: { sessionId: 7, mode: 'mas' } })
    expect(service.snapshot.controlMode).toBe('mas')
    await vi.advanceTimersByTimeAsync(1500)
    expect(service.snapshot).toMatchObject({ state: 'idle', sessionId: undefined })
    expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ state: 'idle' }))
    await vi.advanceTimersByTimeAsync(3000)
    expect(calls.map(call => call.route)).toEqual(['attach', 'control-mode', 'status'])
  } finally {
    vi.useRealTimers()
  }
})

it.each(['split', 'desktop'] as const)(
  '没有适合分身的项目时 %s 不连接，也不记录连接结果',
  async choice => {
    const calls: Record<string, unknown>[] = []
    const accepted = {
      queueId: 'main',
      targetKind: 'script',
      taskId: 'accepted',
      executionSession: 'main',
      label: 'Main',
      code: '',
    }
    const missing = {
      queueId: 'removed',
      code: 'target_missing',
      taskId: '',
      targetKind: 'unknown',
    }
    vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
      expect(new URL(url).pathname).toMatch(/\/temporary$/)
      const body = JSON.parse(String(options.body))
      calls.push(body)
      return Response.json({
        results: body.preview
          ? [
              {
                ...accepted,
                taskId: '',
                items: [
                  {
                    itemId: 'item',
                    scriptId: 'script',
                    label: 'Unsupported',
                    reason: 'unsupported_config',
                  },
                ],
              },
              missing,
            ]
          : [accepted],
      })
    })
    const tasksStarted = vi.fn()
    const service = new DesktopSessionService(vi.fn(), tasksStarted)
    const result = await service.start(
      { queueIds: ['main', 'removed'], resolution: '1080p' },
      42n,
      [0, 0, 960, 540],
      { confirmTaskDispatch: async () => choice }
    )
    expect(service.snapshot).toMatchObject({ state: 'idle', busy: false })
    expect(calls[0]).toEqual({ targets: ['main', 'removed'], preview: true })
    if (choice === 'split') {
      expect(calls[1]).toEqual({
        targets: ['main'],
        confirmedMain: [['item', 'script']],
        mainOnly: true,
      })
      expect(result.queues).toEqual([accepted, missing])
      expect(tasksStarted).toHaveBeenCalledWith([accepted])
    } else {
      expect(calls).toHaveLength(1)
      expect(result.queues).toEqual([missing])
      expect(tasksStarted).not.toHaveBeenCalled()
    }
    expect(begin).not.toHaveBeenCalledWith('desktop_session_connection_finished')
  }
)

it('取消预览请求时，不弹出迟到的确认框', async () => {
  let complete!: (value: Response) => void
  const fetch = vi.fn(
    () =>
      new Promise<Response>(resolve => {
        complete = resolve
      })
  )
  vi.stubGlobal('fetch', fetch)
  const confirmTaskDispatch = vi.fn()
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  const started = service.start({ queueIds: ['q'], resolution: '1080p' }, 42n, [0, 0, 960, 540], {
    confirmTaskDispatch,
  })
  service.cancelPreviewStart()
  complete(
    Response.json({
      results: [
        { queueId: 'q', items: [{ itemId: 'one', scriptId: 's', reason: 'unsupported_config' }] },
      ],
    })
  )
  await expect(started).resolves.toEqual({ queues: [] })
  expect(fetch).toHaveBeenCalledOnce()
  expect(confirmTaskDispatch).not.toHaveBeenCalled()
  expect(begin).not.toHaveBeenCalled()
})

it('预览窗手动注销只提交展示的会话令牌，目标变更时保留本地状态', async () => {
  const fetch = vi.fn(async (url: string) => {
    const target = new URL(url)
    expect(target.pathname).toBe('/internal/execution-session/shutdown')
    expect(Object.fromEntries(target.searchParams)).toEqual({
      logoff: 'true',
      source: 'window',
      sessionToken: 'original/opaque+token',
    })
    return Response.json({ closed: false, reason: 'session_changed' })
  })
  vi.stubGlobal('fetch', fetch)
  const changed = vi.fn()
  const service = new DesktopSessionService(changed, vi.fn())
  service.snapshot = {
    ...service.snapshot,
    state: 'connected',
    sessionId: 7,
    controlMode: 'manual',
  }

  await expect(
    service.close({ logoff: true, source: 'window', sessionToken: 'original/opaque+token' })
  ).rejects.toThrow('close_failed')
  expect(fetch).toHaveBeenCalledOnce()
  expect(changed).not.toHaveBeenCalled()
  expect(service.snapshot).toMatchObject({
    state: 'connected',
    sessionId: 7,
    controlMode: 'manual',
  })
})
