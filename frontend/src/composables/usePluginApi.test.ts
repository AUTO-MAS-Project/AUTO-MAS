import { beforeEach, afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope } from 'vue'

const boundary = vi.hoisted(() => ({
  start: vi.fn(),
  get: vi.fn(),
  finish: vi.fn(),
}))
vi.mock('@/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/api')>()),
  Service: {
    updatePluginConfigApiPluginConfigUpdatePost: vi.fn(),
    refreshPluginCatalogApiPluginCatalogRefreshPost: vi.fn(),
    updatePluginCatalogApiPluginCatalogUpdatePost: boundary.start,
    updatePluginRegistryApiPluginRegistryUpdatePost: vi.fn(),
    getBackgroundTaskApiBackgroundTasksGetPost: boundary.get,
  },
}))
vi.mock('@/i18n', () => ({
  translate: (key: string) => key,
  i18n: { global: { locale: { value: 'en-US' } } },
}))
vi.mock('@/utils/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: boundary.finish }),
}))

import { BackgroundTaskState, Service } from '@/api'
import { usePluginApi } from './usePluginApi'

const metaId = 'market-entry'
const finish = boundary.finish

describe('插件安装命令结果分类', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    boundary.start.mockResolvedValue({
      code: 200,
      triggerTasks: { 'info.install': 'task' },
    })
    boundary.get.mockResolvedValue({ code: 200, data: { state: 'succeeded' } })
    vi.stubGlobal('window', { setTimeout })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('安装命令完成直接返回成功', async () => {
    const scope = effectScope()
    try {
      const api = scope.run(usePluginApi)!
      await api.runCommand('install', metaId)
      expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'success' })
    } finally {
      scope.stop()
    }
  })

  it.each(['unsolvable', 'query_incomplete'] as const)(
    '安装预检失败时保留 %s 的结构化结果',
    async outcome => {
      boundary.get.mockResolvedValue({
        code: 200,
        data: {
          state: 'failed',
          message: '预检失败',
          detail: { outcome, conflicts: ['auto-mas-core'], detail: '原始求解日志' },
        },
      })
      const scope = effectScope()
      try {
        const api = scope.run(usePluginApi)!
        await expect(api.runCommand('install', metaId)).rejects.toMatchObject({
          conflictReport: {
            operationId: 'task',
            outcome,
            message: '预检失败',
            retryable: outcome === 'query_incomplete',
            conflicts:
              outcome === 'unsolvable'
                ? [{ packageName: 'auto-mas-core', requirements: [], dependents: [] }]
                : [],
          },
        })
        expect(boundary.finish).toHaveBeenCalledExactlyOnceWith({
          action: 'install',
          outcome: 'failure',
        })
      } finally {
        scope.stop()
      }
    }
  )
})

describe('plugin commands and settings', () => {
  const scopes: ReturnType<typeof effectScope>[] = []
  const recordId = 'config'
  const createApi = () => {
    const scope = effectScope()
    scopes.push(scope)
    return scope.run(usePluginApi)!
  }

  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    vi.stubGlobal('window', { setTimeout })
    finish.mockClear()
  })
  afterEach(() => {
    for (const scope of scopes.splice(0)) scope.stop()
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it.each([
    [BackgroundTaskState.SUCCEEDED, 'success'],
    [BackgroundTaskState.FAILED, 'failure'],
    [BackgroundTaskState.TIMED_OUT, 'failure'],
    [BackgroundTaskState.CANCELLED, 'cancelled'],
  ] as const)(
    'records %s only after the command reaches its terminal state',
    async (state, outcome) => {
      const start = vi
        .spyOn(Service, 'updatePluginRegistryApiPluginRegistryUpdatePost')
        .mockResolvedValue({ code: 200, triggerTasks: { 'info.enable': 'task' } })
      const query = vi
        .spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost')
        .mockResolvedValue({ code: 200, data: { state } })
      const settled = createApi()
        .runCommand('enable', recordId)
        .then(
          () => 'success',
          () => 'error'
        )
      await Promise.resolve()
      expect(finish).not.toHaveBeenCalled()
      await vi.runAllTimersAsync()
      expect(await settled).toBe(state === 'succeeded' ? 'success' : 'error')
      expect(start).toHaveBeenCalledWith({ recordId, data: { info: { enable: true } } }, 'en-US')
      expect(query).toHaveBeenCalledWith({ taskId: 'task' })
      expect(finish).toHaveBeenCalledExactlyOnceWith({ action: 'enable', outcome })
    }
  )

  it('reports unknown after repeated query failures without resubmitting the command', async () => {
    const start = vi
      .spyOn(Service, 'updatePluginRegistryApiPluginRegistryUpdatePost')
      .mockResolvedValue({ code: 200, triggerTasks: { 'info.enable': 'task' } })
    const query = vi
      .spyOn(Service, 'getBackgroundTaskApiBackgroundTasksGetPost')
      .mockRejectedValue(new Error('disconnected'))
    const settled = createApi()
      .runCommand('enable', recordId)
      .catch(error => error)
    await vi.runAllTimersAsync()
    expect(await settled).toMatchObject({ message: 'core.plugins.outcomeUnknown' })
    expect(start).toHaveBeenCalledTimes(1)
    expect(query).toHaveBeenCalledTimes(3)
    expect(finish).toHaveBeenCalledExactlyOnceWith({ action: 'enable', outcome: 'unknown' })
  })

  it('shares catalog refreshes and observes only newly started manual batches', async () => {
    const refresh = vi
      .spyOn(Service, 'refreshPluginCatalogApiPluginCatalogRefreshPost')
      .mockResolvedValue({ code: 200 })

    await Promise.all([createApi().refreshCatalog('automatic'), createApi().refreshCatalog()])
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(finish).not.toHaveBeenCalled()

    await Promise.all([createApi().refreshCatalog(), createApi().refreshCatalog()])
    expect(refresh).toHaveBeenCalledTimes(2)
    expect(finish).toHaveBeenCalledExactlyOnceWith({ action: 'refresh', outcome: 'success' })
  })
})
