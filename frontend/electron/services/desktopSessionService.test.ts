import { afterEach, expect, it, vi } from 'vite-plus/test'
import { DesktopSessionService } from './desktopSessionService'

vi.mock('../ipc/initializationHandlers', () => ({
  getLocalApiEndpoint: () => 'http://127.0.0.1:36164',
}))
vi.mock('./desktopSessionControl', () => ({ desktopSessionControlToken: 'test' }))
vi.mock('./featureAnalytics', () => ({ beginMainFeature: () => ({ finish: vi.fn() }) }))
afterEach(() => vi.unstubAllGlobals())

it.each(['split', 'desktop', 'cancel'] as const)(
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
          idleClosePolicy: 'keep',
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
    const confirmTaskDispatch = vi.fn(async () => choice)
    const result = await service.start(
      { queueIds: ['q'], resolution: '1080p' },
      42n,
      [0, 0, 960, 540],
      { confirmTaskDispatch }
    )
    expect(confirmTaskDispatch).toHaveBeenCalledWith({
      desktop: [
        expect.objectContaining({ label: 'supported' }),
        expect.objectContaining({ label: 'supported' }),
      ],
      main: [expect.objectContaining({ label: 'general' })],
    })
    expect(calls[0].body.owner).toBe('42')
    if (choice === 'cancel') {
      expect(calls).toHaveLength(2)
      expect(accepted).not.toHaveBeenCalled()
    } else {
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
      return Response.json({ ...connected, controlMode: 'manual', idleClosePolicy: 'keep' })
    }
    if (route === 'control-mode') {
      return Response.json({ ...connected, controlMode: 'mas', idleClosePolicy: 'logoff' })
    }
    if (route === 'status') {
      return Response.json({ sessionId: null, controlMode: null, idleClosePolicy: 'keep' })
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
