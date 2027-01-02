import { GetService, TaskStatusOut } from '@/api'
import { WS_TASK_COMPLETED, WS_TASK_NOTICE } from '@/core/websocket/types'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { useNativeGuiSession } from './useNativeGuiSession'

const mocks = vi.hoisted(() => ({
  info: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  start: vi.fn(),
  stop: vi.fn(),
  listeners: new Map<string, (frame: unknown) => void>(),
}))
vi.mock('ant-design-vue', () => ({ message: mocks }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/core/tasks/useTaskApi', () => ({
  requestTaskStart: mocks.start,
  stopNativeConfig: mocks.stop,
}))
vi.mock('@/core/websocket/useWebSocket', () => ({
  useWebSocket: () => ({
    subscribe: (request: { type: string }, listener: (frame: unknown) => void) => {
      mocks.listeners.set(request.type, listener)
      return request.type
    },
    unsubscribe: (type: string) => mocks.listeners.delete(type),
  }),
}))
vi.mock('@/core/config/configSessionDiscard', () => ({ showConfigDiscardWarning: vi.fn() }))

const keys = {
  stopFailed: 'stopFailed',
  startFailed: 'startFailed',
  setupFailed: 'setupFailed',
  opening: 'opening',
  viewOpening: 'viewOpening',
  timeoutWarn: 'timeoutWarn',
  saved: 'saved',
  saveFailed: 'saveFailed',
}

describe('native configuration session during scheduler migration', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('window', {
      setTimeout,
      clearTimeout,
      electronAPI: { getLogger: () => ({ error: vi.fn() }) },
    })
    vi.spyOn(GetService, 'getTaskStatusApiDispatchTaskTaskIdGet').mockResolvedValue({
      code: 200,
      taskId: 'task',
      status: TaskStatusOut.status.RUNNING,
    })
    mocks.start.mockResolvedValue({ code: 200, taskId: 'task' })
    mocks.stop.mockResolvedValue({ code: 200 })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    vi.clearAllMocks()
    mocks.listeners.clear()
  })

  it('does not claim a save when the only failure signal is the final task result', async () => {
    const session = useNativeGuiSession({ loggerName: 'test', keys })
    await session.startConfig('script', 'default', 'config')
    mocks.stop.mockImplementationOnce(async () => {
      mocks.listeners.get(WS_TASK_COMPLETED)?.({
        data: { outcome: 'error', error: 'configuration write failed' },
      })
      return { code: 200 }
    })

    const save = session.saveSession()
    await vi.advanceTimersByTimeAsync(300)
    await save

    expect(session.showConfigMask.value).toBe(false)
    expect(mocks.success).not.toHaveBeenCalledWith('saved')
  })

  it('keeps a failed save from reporting success and resets for the next session', async () => {
    const session = useNativeGuiSession({ loggerName: 'test', keys })
    await session.startConfig('script', 'default', 'config')
    mocks.success.mockClear()
    mocks.stop.mockImplementationOnce(async () => {
      mocks.listeners.get(WS_TASK_NOTICE)?.({
        data: { level: 'error', message: 'configuration write failed' },
      })
      return { code: 200 }
    })
    const failedSave = session.saveSession()
    await vi.advanceTimersByTimeAsync(300)
    await failedSave
    expect(mocks.error).toHaveBeenCalledWith('setupFailed')
    expect(mocks.success).not.toHaveBeenCalledWith('saved')

    await session.startConfig('script', 'default', 'config')
    const successfulSave = session.saveSession()
    await vi.advanceTimersByTimeAsync(300)
    await successfulSave
    expect(mocks.success).toHaveBeenCalledWith('saved')
  })
})
