import { beforeEach, afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { effectScope } from 'vue'

const boundary = vi.hoisted(() => ({
  start: vi.fn(),
  get: vi.fn(),
  installation: vi.fn(),
  prepare: vi.fn(),
  resume: vi.fn(),
  restart: vi.fn(),
  reconnect: vi.fn(),
  manages: vi.fn(),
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
    getPluginInstallationApiPluginInstallationGetPost: boundary.installation,
    preparePluginInstallationRestartApiPluginInstallationRestartPost: boundary.prepare,
    resumeAfterPluginInstallationRestartApiPluginInstallationResumePost: boundary.resume,
  },
}))
vi.mock('@/i18n', () => ({
  translate: (key: string) => key,
  i18n: { global: { locale: { value: 'en-US' } } },
}))
vi.mock('@/utils/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: boundary.finish }),
}))
vi.mock('@/utils/environment', () => ({ managesBackendProcess: boundary.manages }))
vi.mock('@/composables/useAppLifecycle', () => ({
  beginIntentionalBackendRestart: vi.fn(),
  endIntentionalBackendRestart: vi.fn(),
}))
vi.mock('@/services/websocket/connection', () => ({ reconnectNow: boundary.reconnect }))

import { usePluginApi } from './usePluginApi'

const metaId = 'market-entry'
const progress = (state: string) => ({
  code: 200,
  data: { installationId: 'installation', metaId, state },
})

describe('插件安装的热加载与重启交接', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    boundary.start.mockResolvedValue({
      code: 200,
      triggerTasks: { 'info.install': 'task' },
    })
    boundary.get.mockResolvedValue({ code: 200, data: { state: 'succeeded' } })
    boundary.installation.mockResolvedValue(progress('succeeded'))
    boundary.prepare.mockResolvedValue({ code: 200, ready: true })
    boundary.resume.mockResolvedValue({ code: 200 })
    boundary.restart.mockResolvedValue({ success: true })
    boundary.reconnect.mockResolvedValue(true)
    boundary.manages.mockReturnValue(true)
    vi.stubGlobal('window', {
      setTimeout,
      electronAPI: { backendRestart: boundary.restart, getLogger: () => ({ warn: vi.fn() }) },
    })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('无需换版已加载依赖时，安装完成直接返回成功', async () => {
    const scope = effectScope()
    try {
      const api = scope.run(usePluginApi)!
      await api.runCommand('install', metaId)
      expect(boundary.restart).not.toHaveBeenCalled()
      expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'success' })
    } finally {
      scope.stop()
    }
  })

  it('状态查询期间取消安装：查询返回后不再提交安装命令', async () => {
    let resolvePending: (value: unknown) => void = () => {}
    const pendingInstallation = new Promise(resolve => (resolvePending = resolve))
    boundary.installation.mockImplementationOnce(() => pendingInstallation)
    const scope = effectScope()
    try {
      const api = scope.run(usePluginApi)!
      let cancelRequested = false
      const settled = api
        .runCommand('install', metaId, undefined, {
          cancelRequested: () => cancelRequested,
        })
        .then(
          () => 'success',
          error => error
        )
      await vi.advanceTimersByTimeAsync(0)
      expect(boundary.installation).toHaveBeenCalledTimes(1)
      cancelRequested = true
      resolvePending(progress('succeeded'))
      expect(await settled).toMatchObject({ outcome: 'cancelled' })
      expect(boundary.start).not.toHaveBeenCalled()
      expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'cancelled' })
    } finally {
      scope.stop()
    }
  })

  it('安装请求已发出但回执未到时取消：收到任务句柄后立即写入取消', async () => {
    let resolveSubmit: (value: unknown) => void = () => {}
    const pendingSubmit = new Promise(resolve => (resolveSubmit = resolve))
    boundary.start.mockImplementationOnce(() => pendingSubmit)
    boundary.get.mockResolvedValue({ code: 200, data: { state: 'cancelled' } })
    const scope = effectScope()
    try {
      const api = scope.run(usePluginApi)!
      let cancelRequested = false
      const settled = api
        .runCommand('install', metaId, undefined, {
          cancelRequested: () => cancelRequested,
        })
        .then(
          () => 'success',
          error => error
        )
      await vi.advanceTimersByTimeAsync(0)
      expect(boundary.start).toHaveBeenCalledTimes(1)
      cancelRequested = true
      resolveSubmit({ code: 200, triggerTasks: { 'info.install': 'task' } })
      expect(await settled).toMatchObject({ outcome: 'cancelled' })
      expect(boundary.start).toHaveBeenCalledTimes(2)
      expect(boundary.start).toHaveBeenNthCalledWith(
        2,
        { metaId, data: { info: { install: false } } },
        'en-US'
      )
      expect(boundary.finish).toHaveBeenCalledExactlyOnceWith({
        action: 'install',
        outcome: 'cancelled',
      })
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
        expect(boundary.restart).not.toHaveBeenCalled()
        expect(boundary.finish).toHaveBeenCalledExactlyOnceWith({
          action: 'install',
          outcome: 'failure',
        })
      } finally {
        scope.stop()
      }
    }
  )

  it('当前业务结束前不重启，加载确认后才报告安装成功', async () => {
    boundary.installation
      .mockResolvedValueOnce({ code: 200, data: null })
      .mockResolvedValueOnce(progress('waiting_restart'))
      .mockResolvedValue(progress('succeeded'))
    boundary.prepare
      .mockResolvedValueOnce({ code: 200, ready: false })
      .mockResolvedValue({ code: 200, ready: true })
    const scope = effectScope()
    try {
      const api = scope.run(usePluginApi)!
      const execution = api.runCommand('install', metaId)
      await vi.advanceTimersByTimeAsync(0)
      expect(boundary.restart).not.toHaveBeenCalled()
      expect(boundary.finish).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(500)
      await execution
      expect(boundary.restart).toHaveBeenCalledTimes(1)
      expect(boundary.start).toHaveBeenCalledTimes(1)
      expect(boundary.reconnect).toHaveBeenCalled()
      expect(boundary.resume).toHaveBeenCalledWith({ installationId: 'installation' })
      expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'success' })
    } finally {
      scope.stop()
    }
  })

  it.each(['failed', 'disconnected'])(
    '新环境启动失败后恢复原环境，状态为 %s 时安装仍报告失败',
    async state => {
      boundary.installation
        .mockResolvedValueOnce({ code: 200, data: null })
        .mockResolvedValueOnce(progress('waiting_restart'))
        .mockResolvedValue(progress('failed'))
      if (state === 'disconnected')
        boundary.installation.mockRejectedValue(new Error('disconnected'))
      boundary.restart
        .mockResolvedValueOnce({ success: false })
        .mockResolvedValue({ success: true })
      const scope = effectScope()
      try {
        const api = scope.run(usePluginApi)!
        await expect(api.runCommand('install', metaId)).rejects.toThrow()
        expect(boundary.restart).toHaveBeenCalledTimes(2)
        expect(boundary.resume).toHaveBeenCalled()
        expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'failure' })
      } finally {
        scope.stop()
      }
    }
  )

  it('外部后端保留待重启结果，不误报安装成功', async () => {
    boundary.installation.mockResolvedValue(progress('waiting_restart'))
    boundary.manages.mockReturnValue(false)
    const scope = effectScope()
    try {
      const api = scope.run(usePluginApi)!
      await expect(api.runCommand('install', metaId)).rejects.toThrow()
      expect(boundary.restart).not.toHaveBeenCalled()
      expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'unknown' })
    } finally {
      scope.stop()
    }
  })

  it('页面恢复继续原候选，避免重复提交安装', async () => {
    boundary.installation
      .mockResolvedValueOnce(progress('waiting_restart'))
      .mockResolvedValue(progress('succeeded'))
    const scope = effectScope()
    try {
      await scope.run(usePluginApi)!.runCommand('install', metaId)
      expect(boundary.start).not.toHaveBeenCalled()
      expect(boundary.restart).toHaveBeenCalledTimes(1)
    } finally {
      scope.stop()
    }
  })

  it('重启资格响应中断后仍尝试归还，不停止后端', async () => {
    boundary.installation.mockResolvedValue(progress('waiting_restart'))
    boundary.prepare.mockRejectedValue(new Error('disconnected'))
    const scope = effectScope()
    try {
      await expect(scope.run(usePluginApi)!.runCommand('install', metaId)).rejects.toThrow(
        'disconnected'
      )
      expect(boundary.resume).toHaveBeenCalledWith({ installationId: 'installation' })
      expect(boundary.restart).not.toHaveBeenCalled()
      expect(boundary.finish).toHaveBeenCalledWith({ action: 'install', outcome: 'unknown' })
    } finally {
      scope.stop()
    }
  })
})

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
