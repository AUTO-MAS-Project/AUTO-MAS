import { GetService, TaskStatusOut } from '@/api'
import { WS_TASK_NOTICE } from '@/services/websocket/types'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { useNativeGuiSession } from './useNativeGuiSession'
import { configEditorTaskIds } from './configEditorTaskOwnership'
import { effectScope, onScopeDispose } from 'vue'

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

  it('keeps a failed save from reporting success and resets for the next session', async () => {
    const session = useNativeGuiSession({ loggerName: 'test', keys })
    await session.startConfig('script', 'default', 'config')
    expect(configEditorTaskIds.has('task')).toBe(true)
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
    expect(configEditorTaskIds.has('task')).toBe(false)

    await session.startConfig('script', 'default', 'config')
    const successfulSave = session.saveSession()
    await vi.advanceTimersByTimeAsync(300)
    await successfulSave
    expect(mocks.success).toHaveBeenCalledWith('saved')
    expect(configEditorTaskIds.has('task')).toBe(false)
  })

  it('页面仍在时保存失败保留实际会话，卸载合并等待者失败后也释放归属', async () => {
    const scope = effectScope()
    let disposal: Promise<void> | undefined
    const session = scope.run(() => {
      const session = useNativeGuiSession({ loggerName: 'test', keys })
      // Declarative editor's actual scope disposal uses precisely this operation.
      onScopeDispose(() => {
        disposal = session.dispose()
      })
      return session
    })!
    await session.startConfig('script', 'default', 'config')
    expect(configEditorTaskIds.has('task')).toBe(true)
    mocks.stop.mockRejectedValueOnce(new Error('stop rejected'))
    expect(await session.stopSession(true)).toBe(false)
    expect(configEditorTaskIds.has('task')).toBe(true)
    let rejectStop: ((reason: Error) => void) | undefined
    mocks.stop.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectStop = reject
        })
    )
    const saving = session.stopSession(true)
    await Promise.resolve()
    scope.stop()
    expect(configEditorTaskIds.has('task')).toBe(true)
    rejectStop!(new Error('unmount failed'))
    expect(await saving).toBe(false)
    await disposal
    expect(session.taskId.value).toBeNull()
    expect(configEditorTaskIds.has('task')).toBe(false)
  })
})
