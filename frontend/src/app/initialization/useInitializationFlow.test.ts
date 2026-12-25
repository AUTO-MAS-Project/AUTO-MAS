import { i18n } from '@/platform/i18n'
import { useBackendI18nStore } from '@/platform/i18n/backendI18n'
import { createPinia } from 'pinia'
import { renderToString } from '@vue/server-renderer'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { createSSRApp, defineComponent } from 'vue'
import { useInitializationFlow } from './useInitializationFlow'

const lifecycle = vi.hoisted(() => ({ mounted: [] as Array<() => unknown> }))
vi.mock('vue', async importOriginal => ({
  ...(await importOriginal<typeof import('vue')>()),
  onMounted: (callback: () => unknown) => lifecycle.mounted.push(callback),
  onUnmounted: vi.fn(),
}))
vi.mock('ant-design-vue', () => ({
  message: { error: vi.fn(), warning: vi.fn(), success: vi.fn() },
}))
vi.mock('@/platform/runtime/environment', () => ({
  isDevelopmentEnvironment: false,
  isBrowserDevelopment: () => false,
  managesBackendProcess: () => true,
}))
vi.mock('@/platform/telemetry/analytics', () => ({
  beginAnalyticsOperation: () => ({ finish: vi.fn() }),
  beginInitializationAnalytics: () => ({ finish: vi.fn() }),
}))
vi.mock('@/platform/websocket/subscriptions', () => ({
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
}))
vi.mock('@/platform/websocket/connection', () => ({ connectionState: vi.fn() }))
vi.mock('./finishInitializationEntry', () => ({ finishInitializationEntry: vi.fn() }))
vi.mock('@/modules/update/public/useVersionService', () => ({ getBackendVersion: vi.fn() }))

type Payload = Record<string, unknown>
let receive: (payload: Payload) => void
let flow: ReturnType<typeof useInitializationFlow>
const logger = { info: vi.fn(), warn: vi.fn(), error: vi.fn() }

async function initialize(pluginBatchRepair?: string) {
  const app = createSSRApp(
    defineComponent({
      setup() {
        flow = useInitializationFlow(pluginBatchRepair)
        return () => null
      },
    })
  )
  app.use(i18n)
  app.use(createPinia())
  await renderToString(app)
  for (const callback of lifecycle.mounted) await callback()
}
beforeEach(() => {
  vi.useFakeTimers()
  lifecycle.mounted.length = 0
  vi.stubGlobal('sessionStorage', { getItem: () => null })
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => logger,
      getRuntimeInitContext: async () => ({ mode: 'managed' }),
      loadConfig: async () => ({}),
      getInitializedVersion: async () => '',
      onInitializationProgress: (callback: typeof receive) => {
        receive = callback
      },
    },
  })
  i18n.global.locale.value = 'zh-CN'
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('managed recovery routing', () => {
  it('进入应用加载词表时不再启动后端，用户取消进入后才恢复启动步骤', async () => {
    await initialize()
    receive({ stage: 'backend', status: 'running', progress: 0 })
    const resources = useBackendI18nStore()
    expect(flow.isBackendStep.value).toBe(true)
    await flow.handleBackendComplete()
    resources.requested = true
    expect(flow.isBackendStep.value).toBe(false)
    resources.cancelEntry()
    expect(flow.isBackendStep.value).toBe(true)
  })

  it('下载完成时依赖步骤仍在处理，直到收到步骤完成事件', async () => {
    await initialize()
    const state = () => flow.launchSteps.value.find(step => step.key === 'dependency')?.state
    receive({
      stage: 'dependency',
      runtimeStage: 'candidate.solve',
      item: 'python.tar.gz',
      status: 'running',
      progress: 100,
      message: '正在下载受管 Python',
    })
    expect(state()).toBe('current')
    receive({
      stage: 'dependency',
      status: 'running',
      progress: 0,
      message: '正在联合检查插件依赖',
    })
    expect(state()).toBe('current')
    receive({ stage: 'dependency', status: 'completed', progress: 100 })
    expect(state()).toBe('done')
  })

  it('未传步骤状态的旧安装器仍可通过百分比完成步骤', async () => {
    await initialize()
    receive({ stage: 'dependency', progress: 100 })
    expect(flow.launchSteps.value.find(step => step.key === 'dependency')?.state).toBe('done')
  })

  it('按操作号确认初始化窗口收到的方案，回复后移除待确认状态', async () => {
    window.electronAPI.respondStartupPlan = vi.fn().mockResolvedValue(undefined)
    await initialize()
    const plan = {
      operationId: 'pending-id',
      choices: [],
      changes: { uninstalls: [], resolved: [] },
    }
    receive({ stage: 'dependency', progress: 0, message: '', startupPlan: plan })
    expect(flow.startupPlan.value).toEqual(plan)
    await flow.respondStartupPlan(true)
    expect(window.electronAPI.respondStartupPlan).toHaveBeenCalledWith(plan.operationId, true)
    expect(flow.startupPlan.value).toBeUndefined()
  })

  it.each([true, false])(
    '进入在线修复只展示本批报告，显式重试才启动 (autoUpdate=%s)',
    async autoUpdate => {
      const api = window.electronAPI
      const id = 'same-batch'
      const report = {
        operationId: id,
        stage: 'rolling_back',
        code: 'BUSINESS_START_FAILED',
        outcome: 'failed',
        startupOutcome: 'startup_failed',
        recovery: 'restored_previous',
        retryable: true,
        message: '旧环境已恢复但未通过启动验证',
        conflicts: [],
      }
      api.pluginBatchStatus = vi.fn().mockResolvedValue({
        available: true,
        snapshot: { phase: 'repair', operationId: id, canEnterRepair: true, report },
      })
      api.loadConfig = vi.fn().mockResolvedValue({ Update: { IfAutoUpdate: autoUpdate } })
      api.backendStart = vi.fn().mockResolvedValue({ success: true })
      api.initialize = vi.fn()
      await initialize(id)
      await vi.runAllTimersAsync()
      expect(flow.failureProps.value).toMatchObject({
        startupBlocked: true,
        conflictReport: report,
      })
      expect(flow.hasFailed.value).toBe(true)
      expect(api.backendStart).not.toHaveBeenCalled()
      expect(api.initialize).not.toHaveBeenCalled()
      await flow.handleFailureAction('retry')
      expect(api.backendStart).toHaveBeenCalledExactlyOnceWith(true, undefined)
    }
  )

  it('离线修复重试把预览选择交还主进程，失败时仍停在修复页', async () => {
    const api = window.electronAPI
    const report = {
      operationId: 'same-op',
      startupOutcome: 'unsolvable',
      outcome: 'unsolvable',
      message: '无解',
      retryable: false,
      stage: 'candidate.solve',
      conflicts: [],
    } as const
    api.desktopStartupStatus = vi.fn().mockResolvedValue({
      runtimeMode: 'managed',
      flowKind: 'update',
      fullInitialization: true,
      state: 'failed',
      progress: [],
    })
    api.waitDesktopStartup = vi.fn().mockResolvedValue({
      success: false,
      failedStage: 'backend',
      runtimeFailure: { conflictReport: report },
    })
    api.backendStart = vi.fn().mockResolvedValue({
      success: false,
      runtimeFailure: { conflictReport: { ...report, stage: 'candidate.verify' } },
    })
    await initialize()
    const selection = { operationId: report.operationId, uninstalls: ['example'] }
    await flow.handleFailureAction('retry', selection)
    expect(api.backendStart).toHaveBeenCalledWith(true, selection)
    expect(flow.hasFailed.value).toBe(true)
    expect(flow.failureProps.value.conflictReport?.stage).toBe('candidate.verify')
    expect(flow.failureProps.value.showSkipButton).toBe(false)
  })

  describe.each(['dependency-restore', 'missing-runtime'] as const)('%s', scenario => {
    it('shows the actual failed stage when dependency recovery has to restore program files', async () => {
      const api = window.electronAPI
      if (scenario === 'missing-runtime') {
        api.desktopStartupStatus = async () => ({
          runtimeMode: 'managed',
          flowKind: 'startup',
          fullInitialization: false,
          state: 'failed',
          progress: [],
        })
        api.waitDesktopStartup = async () => ({
          success: false,
          failedStage: 'backend',
          error: 'Runtime executable is missing',
          code: 'RUNTIME_NOT_FOUND',
          retryable: false,
          remediation: ['update-desktop', 'contact-support'],
        })
        const bootstrap = vi
          .fn()
          .mockResolvedValueOnce({
            success: false,
            failedStage: 'python',
            failureOrigin: 'runtime_binary',
            code: 'RUNTIME_BINARY_ALIGN_ERROR',
            retryable: true,
            remediation: ['retry', 'open-log'],
            error: 'Download interrupted',
          })
          .mockResolvedValueOnce({
            success: true,
            completedStages: ['python', 'repository', 'dependency'],
          })
        api.initialize = bootstrap
        api.installPython = vi.fn()
        api.pullRepository = vi.fn()
        api.installDependencies = vi.fn()

        await initialize()
        expect(flow.failureProps.value.failureActions).toContainEqual(
          expect.objectContaining({ kind: 'retry' })
        )
        expect(bootstrap).not.toHaveBeenCalled()
        await flow.handleFailureAction('retry')
        expect(flow.hasFailed.value).toBe(true)
        expect(flow.currentStep.value.key).toBe('python')
        expect(flow.failureProps.value.message).toBe('Download interrupted')
        expect(flow.failureProps.value.failureActions).toContainEqual(
          expect.objectContaining({ kind: 'retry' })
        )

        await flow.handleFailureAction('retry')
        expect(bootstrap.mock.calls).toEqual([
          [expect.any(String), false],
          [expect.any(String), false],
        ])
        expect(api.installPython).not.toHaveBeenCalled()
        expect(api.pullRepository).not.toHaveBeenCalled()
        expect(api.installDependencies).not.toHaveBeenCalled()
        expect(flow.isBackendStep.value).toBe(true)
        expect(flow.hasFailed.value).toBe(false)
        return
      }

      await initialize()
      receive({ stage: 'dependency', status: 'failed', message: 'lockfile missing' })
      api.installDependencies = vi.fn(async () => ({
        success: false,
        failedStage: 'repository',
        error: 'Program files could not be restored',
        logs: 'git: program files unavailable',
        code: 'WORKSPACE_RESTORE_FAILED',
        retryable: false,
      }))
      await flow.handleFailureAction('retry')
      expect(flow.currentStep.value.key).toBe('repository')
      expect(flow.failureProps.value.failureActions.map(action => action.kind)).toEqual([
        'restore-workspace',
        'open-log',
      ])
      expect(flow.hasFailed.value).toBe(true)
      expect(flow.failureProps.value.message).toBe('Program files could not be restored')
      expect(flow.failureProps.value.failureLogs).toBe('git: program files unavailable')
      api.initialize = vi.fn().mockResolvedValueOnce({
        success: false,
        failedStage: 'repository',
        error: 'fatal: original restore error',
        logs: 'stderr: original restore output',
        code: 'GIT_CLONE_FAILED',
        retryable: true,
      })
      await flow.handleFailureAction('restore-workspace')
      expect(flow.currentStep.value.key).toBe('repository')
      expect(flow.hasFailed.value).toBe(true)
      expect(flow.failureProps.value.message).toBe('fatal: original restore error')
      expect(flow.failureProps.value.failureLogs).toBe('stderr: original restore output')
    })
  })
})
