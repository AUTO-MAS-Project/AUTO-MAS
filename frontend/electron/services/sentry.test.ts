import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import type { Event, EventHint } from '@sentry/electron/main'
const sdk = vi.hoisted(() => {
  const options = { enabled: true }
  const client = { getOptions: () => options }
  const captureEvent = vi.fn<(event: Event, hint?: EventHint) => void>()
  const init =
    vi.fn<
      (options: {
        beforeSend(event: Event, hint: EventHint): Event | null
        integrations(defaultIntegrations: { name: string }[]): { name: string }[]
      }) => void
    >()
  const setTag = vi.fn()
  const startSpan = vi.fn((_: unknown, operation: () => Promise<unknown>) => operation())
  const metrics = { count: vi.fn(), distribution: vi.fn() }
  const load = vi.fn(() => ({
    getClient: () => (init.mock.calls.length ? client : undefined),
    init,
    setTag,
    startSpan,
    captureEvent,
    metrics,
  }))
  return {
    options,
    captureEvent,
    init,
    setTag,
    startSpan,
    metrics,
    load,
    active: true,
    permission: 1,
    dev: false,
  }
})
vi.mock('./sentrySdk', () => ({ loadMainSentry: sdk.load }))
vi.mock('electron', () => ({ app: { getVersion: () => 'test' } }))
vi.mock('./startupHardware/monitor', () => ({
  startupAttempt: () =>
    sdk.active
      ? {
          wallStart: 0,
          generation: 1,
          snapshot: () => ({
            coverage: 'sampled',
            sample_age: '<1s',
            cpu_peak: '90-100%',
            unknown: 'private',
          }),
        }
      : undefined,
  isStartupUploadAllowed: (generation: number | null) => generation === sdk.permission,
}))
vi.mock('./instanceConfig', () => ({ isDevelopmentEnvironment: () => sdk.dev }))

const crash = { reason: 'killed', exitCode: 1073807364, crashCount: 1, action: 'reload' as const }
const result = { outcome: 'success' as const, resultKind: 'ready' as const, durationMs: 100.2 }

let sentry: typeof import('./sentry')

beforeEach(async () => {
  vi.resetModules()
  sdk.init.mockClear()
  sdk.load.mockClear()
  sdk.captureEvent.mockClear()
  sdk.setTag.mockClear()
  sdk.startSpan.mockClear()
  sdk.metrics.count.mockClear()
  sdk.metrics.distribution.mockClear()
  sdk.options.enabled = true
  sdk.active = true
  sdk.permission = 1
  sdk.dev = false
  sentry = await import('./sentry')
})

describe('仅在启用主进程遥测时加载 SDK', () => {
  it.each([false, true])('未启用或开发环境（development=%s）不加载 SDK', async dev => {
    sdk.dev = dev
    sentry.configureMainSentry(dev)
    sentry.captureMainRendererCrash(crash)
    sentry.captureStartupHostFailure('runtime_binary', 'unknown')
    sentry.beginMainRendererReload(crash)(result)
    sentry.recordMainCount('test', {})
    sentry.recordMainStartup()
    const operation = vi.fn(async () => 42)
    await expect(sentry.observeMainOperation('test', 'test', {}, operation)).resolves.toBe(42)
    expect(operation).toHaveBeenCalledTimes(1)
    expect(sdk.load).not.toHaveBeenCalled()
    expect(sdk.init).not.toHaveBeenCalled()
    expect(sdk.captureEvent).not.toHaveBeenCalled()
  })

  it('初始启用时同步加载并初始化，停用、再启用不重新加载', () => {
    expect(sdk.load).not.toHaveBeenCalled()
    sentry.configureMainSentry(true)
    expect(sdk.load).toHaveBeenCalledTimes(1)
    expect(sdk.init).toHaveBeenCalledTimes(1)
    sentry.recordMainCount('test', {})
    expect(sdk.metrics.count).toHaveBeenCalledTimes(1)
    sentry.configureMainSentry(false)
    sentry.recordMainCount('test', {})
    expect(sdk.metrics.count).toHaveBeenCalledTimes(1)
    sentry.configureMainSentry(true)
    sentry.recordMainCount('test', {})
    expect(sdk.metrics.count).toHaveBeenCalledTimes(2)
    expect(sdk.load).toHaveBeenCalledTimes(1)
    expect(sdk.init).toHaveBeenCalledTimes(1)
  })

  it('启用时同步初始化，保留脱敏选项、崩溃集成过滤及执行回调', async () => {
    sentry.configureMainSentry(true)
    expect(sdk.load.mock.invocationCallOrder[0]).toBeLessThan(sdk.init.mock.invocationCallOrder[0])
    expect(sdk.init.mock.invocationCallOrder[0]).toBeLessThan(
      sdk.setTag.mock.invocationCallOrder[0]
    )
    expect(sdk.setTag).toHaveBeenCalledWith('component', 'electron-main')
    expect(sdk.init).toHaveBeenCalledWith(
      expect.objectContaining({
        enabled: true,
        sendDefaultPii: false,
        includeLocalVariables: false,
        attachScreenshot: false,
        enableRendererProfiling: false,
        tracesSampleRate: 0.05,
        beforeSend: expect.any(Function),
        beforeSendTransaction: expect.any(Function),
      })
    )
    expect(
      sdk.init.mock.calls[0][0].integrations([
        { name: 'Console' },
        { name: 'ElectronMinidump' },
        { name: 'StartupTracing' },
      ])
    ).toEqual([{ name: 'StartupTracing' }])
    const attributes = { attempt: 1 }
    sentry.recordMainDuration('test.duration', 15, attributes)
    expect(sdk.metrics.distribution).toHaveBeenCalledWith('test.duration', 15, {
      unit: 'millisecond',
      attributes,
    })
    const operation = vi.fn(async () => 42)
    await expect(
      sentry.observeMainOperation('test', 'operation', attributes, operation)
    ).resolves.toBe(42)
    expect(sdk.startSpan).toHaveBeenCalledWith(
      { name: 'test', op: 'operation', attributes },
      operation
    )
    const cancelled = new Error('cancelled')
    const failure = vi.fn(async () => {
      throw cancelled
    })
    await expect(
      sentry.observeMainOperation('test', 'operation', attributes, failure)
    ).rejects.toBe(cancelled)
    expect(failure).toHaveBeenCalledTimes(1)
  })

  it('启用时启动耗时包含延后执行的 SDK 加载', async () => {
    let clock = 100
    const spy = vi.spyOn(performance, 'now').mockImplementation(() => clock)
    try {
      vi.resetModules()
      sentry = await import('./sentry')
      const loader = sdk.load.getMockImplementation()!
      sdk.load.mockImplementationOnce(() => {
        clock += 500
        return loader()
      })
      clock += 200
      sentry.configureMainSentry(true)
      clock += 300
      sentry.recordMainStartup()
      expect(sdk.metrics.distribution).toHaveBeenCalledWith('auto_mas.app.startup.duration', 1000, {
        unit: 'millisecond',
        attributes: { component: 'electron-main' },
      })
    } finally {
      spy.mockRestore()
    }
  })
  it('初始停用后首次启用仍同步初始化，旧禁用阶段的重载不上报', () => {
    sentry.configureMainSentry(false)
    const disabled = sentry.beginMainRendererReload(crash)
    expect(sdk.load).not.toHaveBeenCalled()
    sentry.configureMainSentry(true)
    expect(sdk.load).toHaveBeenCalledTimes(1)
    expect(sdk.init).toHaveBeenCalledTimes(1)
    disabled(result)
    expect(sdk.captureEvent).not.toHaveBeenCalled()
    sentry.captureMainRendererCrash(crash)
    expect(sdk.captureEvent).toHaveBeenCalledTimes(1)
  })
})

describe('渲染恢复 Sentry 上报', () => {
  beforeEach(() => sentry.configureMainSentry(true))
  it('发送前仅为崩溃和失败的重载附上启动硬件摘要', () => {
    sentry.captureMainRendererCrash(crash)
    const finish = sentry.beginMainRendererReload(crash)
    finish(result)
    finish({ outcome: 'cancelled', resultKind: 'window_closed', durationMs: 1 })
    finish({ outcome: 'unknown', resultKind: 'timeout', durationMs: 1 })
    finish({ outcome: 'failure', resultKind: 'load_failed', durationMs: 1 })
    const { beforeSend } = sdk.init.mock.calls[0][0]
    const received = sdk.captureEvent.mock.calls.map(
      ([event, hint]) =>
        beforeSend(
          {
            ...event,
            timestamp: Date.now() / 1000,
            contexts: { startup_resources: { untrusted: true } },
          },
          hint ?? {}
        )?.contexts?.startup_resources
    )
    expect(received.map(Boolean)).toEqual([true, false, false, false, true])
    expect(received[0]).toEqual({ coverage: 'sampled', sample_age: '<1s', cpu_peak: '90-100%' })
  })
  it('发送前采样已结束时仍保留失败现场，撤销许可后丢弃待发事件', () => {
    sentry.captureStartupHostFailure('runtime_binary', 'unknown')
    const [event, hint] = sdk.captureEvent.mock.calls[0]
    const { beforeSend } = sdk.init.mock.calls[0][0]
    sdk.active = false
    expect(beforeSend({ ...event }, hint ?? {})?.contexts?.startup_resources).toEqual({
      coverage: 'sampled',
      sample_age: '<1s',
      cpu_peak: '90-100%',
    })
    expect(
      beforeSend(
        { ...event, contexts: { startup_resources: { raw: 'untrusted' } } },
        { data: { startupFailure: { resources: { raw: 'untrusted' } } } }
      )?.contexts?.startup_resources
    ).toBeUndefined()
    sdk.permission++
    expect(beforeSend({ ...event }, hint ?? {})).toBeNull()
    sdk.permission = 1
    sentry.configureMainSentry(false)
    sentry.configureMainSentry(true)
    expect(beforeSend({ ...event }, hint ?? {})).toBeNull()
  })
  it('关闭再开启不补发旧尝试，关闭时开始的尝试也不发送', () => {
    const finish = sentry.beginMainRendererReload(crash)
    sentry.configureMainSentry(false)
    const disabledFinish = sentry.beginMainRendererReload(crash)
    sentry.configureMainSentry(true)
    finish(result)
    disabledFinish(result)
    expect(sdk.captureEvent).not.toHaveBeenCalled()
    sentry.beginMainRendererReload(crash)({
      ...result,
      outcome: 'failure',
      resultKind: 'load_failed',
      loadErrorCode: -6,
    })
    expect(sdk.captureEvent).toHaveBeenCalledTimes(1)
  })
})
