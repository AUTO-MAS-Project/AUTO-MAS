import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { type WSDisconnectEvent, type WSJsonObject } from '@/core/websocket/types'

// ==================== 全局桩 ====================

const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }

const closePost = vi.fn()
const backendStatus = vi.fn()
const stopBackend = vi.fn()
const prepareAndStop = vi.fn()
const appRestartOnQuit = vi.fn()
const appCancelQuit = vi.fn()
const hideClosingOverlay = vi.fn()
const showClosingOverlay = vi.fn()
const appRestart = vi.fn()
const restartFailureDialog = vi.hoisted(() => vi.fn<(options: { onOk: () => void }) => void>())
const notices = vi.hoisted(() => ({ warning: vi.fn(), info: vi.fn(), close: vi.fn() }))
const killAllProcesses = vi.fn()
const appQuit = vi.fn()
const observeBackendClose = vi.fn()
const backendRestart = vi.fn()
const systemResume = vi.fn((_handler: () => void) => () => undefined)
const wsMeta = vi.fn(async () => ({ devMode: false }))

const connectionMocks = vi.hoisted(() => ({
  connect: vi.fn(async () => true),
  connectionState: vi.fn(() => ({ value: 'open' })),
  onConnected: vi.fn(() => () => undefined),
  onDisconnected: vi.fn((_handler: (event: WSDisconnectEvent) => void) => () => undefined),
  onReconnectCycleFailed: vi.fn((_handler: () => void) => () => undefined),
  reconnectNow: vi.fn(async () => true),
  scheduleReconnect: vi.fn(),
  shutdown: vi.fn(),
  stopReconnect: vi.fn(),
}))

// 常驻订阅按消息类型记下处理函数，测试里据此模拟后端推送。
type Handler = (message: { id: string; type: string; data: WSJsonObject }) => void
const subscriptionHandlers = vi.hoisted(() => new Map<string, Handler>())
const subscriptionMocks = vi.hoisted(() => ({
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
}))

vi.mock('@/core/i18n', () => ({ translate: (key: string) => key }))
vi.mock('ant-design-vue', () => ({
  Modal: { error: restartFailureDialog, warning: vi.fn(() => ({ destroy: vi.fn() })) },
  notification: notices,
}))
vi.mock('@/api', () => ({
  Service: {
    closeApiCoreClosePost: closePost,
    getWsMetaApiCoreWsMetaGet: wsMeta,
  },
}))
vi.mock('@/core/lifecycle/useAppClosing', () => ({
  useAppClosing: () => ({ showClosingOverlay, hideClosingOverlay }),
}))
vi.mock('@/core/services/realtimeSnapshotApi', () => ({
  realtimeSnapshotApi: { getPowerCountdown: vi.fn(async () => ({ active: false })) },
}))
vi.mock('@/core/websocket/residentResources', () => ({
  bootstrapResidentResources: vi.fn(),
  disposeResidentResources: vi.fn(),
}))
vi.mock('@/core/websocket/connection', () => connectionMocks)
vi.mock('@/core/websocket/subscriptions', () => subscriptionMocks)

const loadLifecycle = async () => {
  vi.resetModules()
  const module = await import('./useAppLifecycle')
  module.initializeAppLifecycle()
  return module
}

const callOrder = (fn: { mock: { invocationCallOrder: number[] } }): number =>
  fn.mock.invocationCallOrder[0]

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(finish => {
    resolve = finish
  })
  return { promise, resolve }
}

describe('useAppLifecycle 关闭流程', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    subscriptionHandlers.clear()
    subscriptionMocks.subscribe.mockImplementation(
      (filter: { id: string; type: string }, handler: Handler) => {
        subscriptionHandlers.set(filter.type, handler)
        return `sub_${filter.type}`
      }
    )
    connectionMocks.connectionState.mockReturnValue({ value: 'open' })
    closePost.mockResolvedValue(undefined)
    prepareAndStop.mockResolvedValue({ success: true })
    killAllProcesses.mockResolvedValue({ success: true })
    appQuit.mockResolvedValue(undefined)
    vi.stubGlobal('window', {
      electronAPI: {
        getLogger: () => logger,
        backendStatus,
        stopBackend,
        appStopBackendForQuit: prepareAndStop,
        appRestart,
        appRestartOnQuit,
        appCancelQuit,
        killAllProcesses,
        appQuit,
        appObserveBackendClose: observeBackendClose,
        backendRestart,
        onSystemResume: systemResume,
        onAppCloseRequested: vi.fn(() => () => undefined),
      },
      setTimeout: (fn: () => void, ms?: number) => setTimeout(fn, ms),
      clearTimeout: (id: number) => clearTimeout(id),
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('只由同号修复终态结束计划内断线，迟到快照不会掩盖之后的真实断线', async () => {
    type BatchState = { phase: string; operationId: string }
    const onPluginBatch = vi.fn((_observe: (state: BatchState) => void) => () => undefined)
    let respond!: (result: { snapshot: BatchState }) => void
    const initial = new Promise<{ snapshot: BatchState }>(resolve => {
      respond = resolve
    })
    Object.assign(window.electronAPI, { onPluginBatch, pluginBatchStatus: () => initial })
    backendStatus.mockResolvedValue({ isRunning: true })
    await loadLifecycle()
    const observe = onPluginBatch.mock.calls[0][0]
    const disconnect = connectionMocks.onDisconnected.mock.calls[0][0]
    const operationId = 'batch-this-window'
    observe({ phase: 'repair', operationId })
    observe({ phase: 'done', operationId: 'another-batch' })
    disconnect({ code: 1006, reason: '' })
    expect(backendStatus).not.toHaveBeenCalled()

    connectionMocks.connectionState.mockReturnValue({ value: 'closed' })
    observe({ phase: 'rolled_back', operationId })
    expect(connectionMocks.reconnectNow).toHaveBeenCalledOnce()
    expect(backendRestart).not.toHaveBeenCalled()
    respond({ snapshot: { phase: 'repair', operationId } })
    await initial

    disconnect({ code: 1006, reason: '' })
    await vi.waitFor(() => expect(backendStatus).toHaveBeenCalledOnce())
    expect(backendRestart).not.toHaveBeenCalled()
  })

  it('does not restart the backend when its current health recovers after a resume transport error', async () => {
    wsMeta.mockRejectedValueOnce(new Error('Network Error'))
    backendStatus.mockImplementation(async (refreshHealth?: boolean) => ({
      isRunning: true,
      ...(refreshHealth ? { healthy: true } : {}),
    }))
    backendRestart.mockResolvedValue({ success: false })
    await loadLifecycle()
    systemResume.mock.lastCall![0]()
    await vi.waitFor(() => expect(connectionMocks.reconnectNow).toHaveBeenCalledOnce())
    expect(backendStatus).toHaveBeenCalledWith(true)
    expect(backendRestart).not.toHaveBeenCalled()
  })

  it.each([false, true])(
    'permits recovery for a genuinely unhealthy owned backend (process=%s)',
    async running => {
      wsMeta.mockRejectedValueOnce(new Error('Network Error'))
      backendStatus.mockImplementation(async (checkHealth?: boolean) => ({
        isRunning: running,
        ...(checkHealth ? { healthy: false } : {}),
      }))
      backendRestart.mockResolvedValue({ success: false })
      await loadLifecycle()
      systemResume.mock.lastCall![0]()
      await vi.waitFor(() => expect(backendRestart).toHaveBeenCalledExactlyOnceWith('recovery'))
      expect(backendStatus).toHaveBeenCalledWith(true)
      expect(connectionMocks.reconnectNow).not.toHaveBeenCalled()
    }
  )

  it('does not supersede an intentional restart that began while resume health was being checked', async () => {
    wsMeta.mockRejectedValueOnce(new Error('Network Error'))
    const check = deferred<{ isRunning: boolean; healthy: boolean }>()
    backendStatus.mockImplementation(async (checkHealth?: boolean) =>
      checkHealth ? check.promise : { isRunning: true }
    )
    const lifecycle = await loadLifecycle()
    systemResume.mock.lastCall![0]()
    await vi.waitFor(() => expect(backendStatus).toHaveBeenCalledWith(true))
    lifecycle.beginIntentionalBackendRestart('plugin update')
    check.resolve({ isRunning: false, healthy: false })
    await check.promise
    await Promise.resolve()
    expect(backendRestart).not.toHaveBeenCalled()
    lifecycle.endIntentionalBackendRestart('test completed')
  })

  it('stops automatic recovery after declined managed recovery while preserving manual reconnect', async () => {
    backendStatus.mockResolvedValue({ isRunning: false })
    const pending = deferred<{ success: boolean; code: string }>()
    backendRestart.mockReturnValueOnce(pending.promise)
    backendRestart.mockResolvedValue({ success: false })
    connectionMocks.connectionState.mockReturnValue({ value: 'closed' })
    const lifecycle = await loadLifecycle()
    const cycleFailed = connectionMocks.onReconnectCycleFailed.mock.lastCall![0]
    const disconnect = connectionMocks.onDisconnected.mock.lastCall![0]
    disconnect({ code: 1012, reason: '' })
    await vi.waitFor(() => expect(backendRestart).toHaveBeenCalledOnce())
    const automaticNotice = notices.warning.mock.lastCall![0]
    // 渲染进程可先收到拒绝确认的回执，稍后才收到后台重启的最终结果。
    lifecycle.offerInitializationRetry(async () => true)
    const manualNotice = notices.warning.mock.lastCall![0]
    pending.resolve({ success: false, code: 'OPERATION_CANCELLED' })
    await vi.waitFor(() => expect(connectionMocks.stopReconnect).toHaveBeenCalledOnce())
    expect(notices.close).toHaveBeenCalledWith(automaticNotice.key)
    expect(notices.close).not.toHaveBeenCalledWith(manualNotice.key)
    expect(backendRestart).toHaveBeenCalledOnce()
    expect(connectionMocks.scheduleReconnect).not.toHaveBeenCalled()
    expect(restartFailureDialog).not.toHaveBeenCalled()
    // A late reconnect-cycle event must not revive the rejected plan.
    disconnect({ code: 1012, reason: '' })
    cycleFailed()
    await Promise.resolve()
    expect(backendRestart).toHaveBeenCalledOnce()
    expect(notices.warning).toHaveBeenCalledTimes(2)

    expect(await lifecycle.manualReconnect()).toBe(true)
    cycleFailed()
    await vi.waitFor(() => expect(backendRestart).toHaveBeenCalledTimes(2))
  })

  it('retains the existing recovery reconnect after a successful managed restart', async () => {
    backendStatus.mockResolvedValue({ isRunning: false })
    backendRestart.mockResolvedValue({ success: true })
    await loadLifecycle()
    vi.useFakeTimers()
    try {
      connectionMocks.onReconnectCycleFailed.mock.lastCall![0]()
      await vi.advanceTimersByTimeAsync(2000)
      expect(backendRestart).toHaveBeenCalledExactlyOnceWith('recovery')
      expect(connectionMocks.reconnectNow).toHaveBeenCalledOnce()
      expect(connectionMocks.stopReconnect).not.toHaveBeenCalled()
      expect(restartFailureDialog).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  describe('Runtime 监督链路', () => {
    const publish = (type: string, data: WSJsonObject = {}) =>
      subscriptionHandlers.get(type)?.({ id: 'Main', type, data })

    it('先由 Electron 预检和停止 Runtime，再关主连接和前端', async () => {
      const { closeApp } = await loadLifecycle()
      const stop = deferred<{ success: boolean }>()
      prepareAndStop.mockReturnValueOnce(stop.promise)

      const closing = closeApp()
      await vi.waitFor(() => expect(prepareAndStop).toHaveBeenCalledOnce())
      expect(connectionMocks.shutdown).not.toHaveBeenCalled()
      expect(appQuit).not.toHaveBeenCalled()

      stop.resolve({ success: true })
      await closing

      expect(closePost).not.toHaveBeenCalled()
      expect(stopBackend).not.toHaveBeenCalled()
      expect(killAllProcesses).not.toHaveBeenCalled()
      expect(backendStatus).not.toHaveBeenCalled()
      expect(connectionMocks.stopReconnect).toHaveBeenCalled()
      expect(connectionMocks.shutdown).toHaveBeenCalledWith('应用关闭')
      expect(appQuit).toHaveBeenCalledOnce()
      expect(callOrder(prepareAndStop)).toBeLessThan(callOrder(connectionMocks.shutdown))
      expect(callOrder(connectionMocks.shutdown)).toBeLessThan(callOrder(appQuit))
    })

    it('自有后端的退出或重启 WS 通知不能让渲染进程发起关闭', async () => {
      await loadLifecycle()
      publish('frontend.close.requested', { automatic: true })
      publish('frontend.restart.requested', { automatic: true })
      publish('frontend.restart.requested', { automatic: true })
      expect(observeBackendClose).not.toHaveBeenCalled()
      expect(appRestartOnQuit).not.toHaveBeenCalled()
      expect(prepareAndStop).not.toHaveBeenCalled()
      expect(connectionMocks.shutdown).not.toHaveBeenCalled()
      expect(appQuit).not.toHaveBeenCalled()
    })

    it('独立后端的重启通知仍可关闭当前界面，但不停止外部进程', async () => {
      Object.assign(window, { backendOwnership: 'external' })
      await loadLifecycle()
      const request = { automatic: true, nextWakeAt: '2026-11-02T08:01:00+08:00' }
      publish('frontend.restart.requested', request)
      publish('frontend.restart.requested', request)
      await vi.waitFor(() => expect(appQuit).toHaveBeenCalledOnce())
      expect(observeBackendClose).toHaveBeenCalledExactlyOnceWith(request)
      expect(appRestartOnQuit).toHaveBeenCalledOnce()
      expect(prepareAndStop).not.toHaveBeenCalled()
      expect(connectionMocks.shutdown).toHaveBeenCalledExactlyOnceWith('后端请求重启')
    })

    it('恢复失败点重启不会在主进程确认退出前盖住弹窗', async () => {
      backendStatus.mockResolvedValue({ isRunning: false })
      backendRestart.mockResolvedValue({ success: false })
      await loadLifecycle()
      const onCycleFailed = connectionMocks.onReconnectCycleFailed.mock.lastCall![0]
      for (const attempt of [1, 2, 3]) {
        onCycleFailed()
        await vi.waitFor(() => expect(backendRestart).toHaveBeenCalledTimes(attempt))
      }
      await vi.waitFor(() => expect(restartFailureDialog).toHaveBeenCalledOnce())
      restartFailureDialog.mock.lastCall![0].onOk()
      expect(appRestart).toHaveBeenCalledOnce()
      expect(showClosingOverlay).not.toHaveBeenCalled()
      expect(prepareAndStop).not.toHaveBeenCalled()
    })

    it.each(['cancelled', 'timeout'])(
      '等待备份结束时 %s 保持连接，允许重新退出',
      async stoppedWaiting => {
        const { closeApp } = await loadLifecycle()
        prepareAndStop.mockResolvedValueOnce({ success: false, stoppedWaiting })
        await closeApp()
        expect(appQuit).not.toHaveBeenCalled()
        expect(connectionMocks.shutdown).not.toHaveBeenCalled()
        expect(hideClosingOverlay).toHaveBeenCalled()
        await closeApp()
        expect(appQuit).toHaveBeenCalledOnce()
      }
    )

    it('预检失败保留主连接和订阅，恢复界面并可重试', async () => {
      const { closeApp } = await loadLifecycle()
      prepareAndStop.mockResolvedValueOnce({ success: false, error: '无法核验分身' })

      await closeApp()

      expect(connectionMocks.shutdown).not.toHaveBeenCalled()
      expect(subscriptionMocks.unsubscribe).not.toHaveBeenCalled()
      expect(appQuit).not.toHaveBeenCalled()
      expect(hideClosingOverlay).toHaveBeenCalled()
      expect(appCancelQuit).toHaveBeenCalledOnce()

      await closeApp()
      expect(prepareAndStop).toHaveBeenCalledTimes(2)
      expect(appQuit).toHaveBeenCalledOnce()
    })

    it.each([
      { __AUTO_MAS_BROWSER_DEV_MODE__: true },
      { __AUTO_MAS_BROWSER_DEV_MODE__: false, backendOwnership: 'external' },
    ])('外部后端从不接受退出预检或停止请求（%o）', async ownership => {
      Object.assign(window, ownership)
      const { closeApp } = await loadLifecycle()
      await closeApp()
      expect(prepareAndStop).not.toHaveBeenCalled()
      expect(stopBackend).not.toHaveBeenCalled()
      expect(closePost).not.toHaveBeenCalled()
      expect(appQuit).toHaveBeenCalledOnce()
      expect(connectionMocks.shutdown).toHaveBeenCalledWith('前端退出，保留外部后端')
    })
  })
})
