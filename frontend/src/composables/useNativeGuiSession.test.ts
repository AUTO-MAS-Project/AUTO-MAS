import { GetService, TaskStatusOut } from '@/api'
import { WS_TASK_COMPLETED, WS_TASK_NOTICE } from '@/services/websocket/types'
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
vi.mock('@/composables/useTaskApi', () => ({
  requestTaskStart: mocks.start,
  stopNativeConfig: mocks.stop,
}))
vi.mock('@/composables/useWebSocket', () => ({
  useWebSocket: () => ({
    subscribe: (request: { type: string }, listener: (frame: unknown) => void) => {
      mocks.listeners.set(request.type, listener)
      return request.type
    },
    unsubscribe: (type: string) => mocks.listeners.delete(type),
  }),
}))
vi.mock('@/utils/configSessionDiscard', () => ({ showConfigDiscardWarning: vi.fn() }))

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
      electronAPI: { getLogger: () => ({ error: vi.fn(), warn: vi.fn() }) },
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

  it.each(['config', 'view'] as const)(
    'reports the accepted %s request as opening, not a ready GUI',
    async operation => {
      const session = useNativeGuiSession({ loggerName: 'test', keys })
      expect(await session.startConfig('script', 'default', operation)).toBe(true)
      expect(session.taskId.value).toBe('task')
      expect(session.showConfigMask.value).toBe(operation === 'config')
      expect(session.showViewMask.value).toBe(operation === 'view')
      expect(mocks.success).not.toHaveBeenCalled()
      expect(mocks.info).toHaveBeenCalledOnce()
      expect(mocks.info).toHaveBeenCalledWith(operation === 'view' ? 'viewOpening' : 'opening')

      mocks.listeners.get(WS_TASK_NOTICE)?.({
        data: { level: 'error', message: 'configuration window failed to start' },
      })
      await session.stopSession()
      expect(session.taskId.value).toBeNull()
      expect(mocks.error).toHaveBeenCalledWith('setupFailed')
      expect(mocks.success).not.toHaveBeenCalled()
    }
  )

  it.each([
    TaskStatusOut.status.ERROR,
    TaskStatusOut.status.SUCCESS,
    TaskStatusOut.status.CANCELLED,
  ])('never reports an opened GUI when the accepted task has already ended (%s)', async status => {
    vi.spyOn(GetService, 'getTaskStatusApiDispatchTaskTaskIdGet').mockResolvedValueOnce({
      code: 200,
      taskId: 'task',
      status,
      error: status === TaskStatusOut.status.ERROR ? 'native process exited' : null,
    })
    const session = useNativeGuiSession({ loggerName: 'test', keys })
    expect(await session.startConfig('script', 'default', 'config')).toBe(true)
    await vi.advanceTimersByTimeAsync(0)
    expect(session.taskId.value).toBeNull()
    expect(session.showConfigMask.value).toBe(false)
    expect(mocks.success).not.toHaveBeenCalled()
    expect(mocks.info).toHaveBeenCalledOnce()
    expect(mocks.error).toHaveBeenCalledTimes(status === TaskStatusOut.status.ERROR ? 1 : 0)
  })

  it('clears a session closed before its opened state can be known', async () => {
    const session = useNativeGuiSession({ loggerName: 'test', keys })
    await session.startConfig('script', 'default', 'view')
    mocks.listeners.get(WS_TASK_COMPLETED)?.({})
    expect(session.taskId.value).toBeNull()
    expect(session.showViewMask.value).toBe(false)
    expect(mocks.success).not.toHaveBeenCalled()
    expect(mocks.info).toHaveBeenCalledOnce()
  })

  it('reports rejection as an error without an opening or success notice', async () => {
    mocks.start.mockResolvedValueOnce({ code: 500, message: 'rejected' })
    const session = useNativeGuiSession({ loggerName: 'test', keys })
    expect(await session.startConfig('script', 'default', 'config')).toBe(false)
    expect(session.taskId.value).toBeNull()
    expect(mocks.error).toHaveBeenCalledWith('rejected')
    expect(mocks.info).not.toHaveBeenCalled()
    expect(mocks.success).not.toHaveBeenCalled()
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
