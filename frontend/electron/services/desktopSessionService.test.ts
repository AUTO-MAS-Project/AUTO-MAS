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
        return Response.json({ sessionId: 7, adopted: false, size: [1920, 1080] })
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
    await service.detach(choice === 'cancel')
    expect(calls.at(-1)?.body).toEqual({ action: 'detach', keep: choice === 'cancel' })
    expect(calls.some(call => call.path.includes('shutdown'))).toBe(false)
  }
)
