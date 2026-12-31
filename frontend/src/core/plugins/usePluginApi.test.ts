import { beforeEach, afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope } from 'vue'

const boundary = vi.hoisted(() => ({
  get: vi.fn(),
  finish: vi.fn(),
}))
vi.mock('@/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/api')>()),
  Service: {
    updatePluginConfigApiPluginConfigUpdatePost: vi.fn(),
    refreshPluginCatalogApiPluginCatalogRefreshPost: vi.fn(),
    updatePluginRegistryApiPluginRegistryUpdatePost: vi.fn(),
    getBackgroundTaskApiBackgroundTasksGetPost: boundary.get,
  },
}))
vi.mock('@/core/i18n', () => ({
  translate: (key: string) => key,
  i18n: { global: { locale: { value: 'en-US' } } },
}))
vi.mock('@/core/telemetry/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: boundary.finish }),
}))
import { usePluginApi } from './usePluginApi'

import { BackgroundTaskState, Service } from '@/api'
const finish = boundary.finish

describe('plugin commands and settings', () => {
  const scopes: ReturnType<typeof effectScope>[] = []
  const recordId = 'config'
  const createApi = () => {
    // 在真实 Vue 作用域内创建业务封装，确保轮询释放使用正式生命周期。
    const scope = effectScope()
    scopes.push(scope)
    return scope.run(usePluginApi)!
  }

  beforeEach(() => {
    // 仅隔离生成客户端和遥测边界，保留业务封装、错误转换和结果等待。
    vi.clearAllMocks()
    vi.useFakeTimers()
    vi.stubGlobal('window', { setTimeout })
    finish.mockClear()
  })
  afterEach(() => {
    // 释放作用域、计时器和边界替身，避免跨场景遗留轮询。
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
      // 后台受理与完成分开；不同终态必须保留独立结果且只观测一次。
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
    // 轮询网络故障不能变成操作成功，也不能重复提交产生副作用的命令。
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
