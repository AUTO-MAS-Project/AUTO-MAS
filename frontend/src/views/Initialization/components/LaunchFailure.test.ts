// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../../tests/vueRenderer'
import zhCN from '@/i18n/bootstrap/zh-CN.json'
import type {
  OnlinePluginPreview,
  PluginConflictReport,
} from '../../../../electron/services/runtime/pluginConflictReport'
import LaunchFailure from './LaunchFailure.vue'

vi.mock('@/composables/useLogExport', () => ({
  useLogExport: () => ({ exportingLogs: ref(false), packageLogs: vi.fn() }),
}))
vi.mock('../useRuntimeBinaryUpdate', () => ({
  useRuntimeBinaryUpdate: () => ({
    updating: ref(false),
    canUpdateRuntime: ref(false),
    checkForUpdate: vi.fn(),
  }),
}))

afterEach(() => vi.unstubAllGlobals())

it.each([
  {
    outcome: 'query_incomplete',
    code: 'RELEASE_CATALOG_UNAVAILABLE',
    message: '发行清单暂时不可用',
  },
  { outcome: 'failed', code: 'SOLVER_INPUT_CLI_FAILED', message: '本地插件预检未能完成' },
] as const)('自动预检 $code 时保留原缺包、版本约束与恢复结果', async error => {
  const operationId = 'startup-repair'
  const report: PluginConflictReport = {
    operationId,
    outcome: 'unsolvable',
    startupOutcome: 'unsolvable',
    stage: 'candidate.solve',
    code: 'DEPENDENCY_UNSOLVABLE',
    message: '插件环境无法求解',
    retryable: false,
    recovery: 'restored_previous',
    conflicts: [
      {
        packageName: 'auto-mas-missing-fixture',
        requirements: ['auto-mas-core==2.0'],
        dependents: [],
        reason: 'missing_version',
      },
    ],
  }
  const inputFailure: OnlinePluginPreview = {
    operationId,
    choices: [],
    report: {
      ...error,
      operationId,
      stage: 'candidate.input',
      retryable: error.outcome === 'query_incomplete',
      conflicts: [],
    },
  }
  const preview = vi
    .fn()
    .mockResolvedValueOnce(inputFailure)
    .mockResolvedValueOnce({
      operationId,
      choices: [],
      report: {
        ...report,
        conflicts: [
          {
            packageName: 'auto-mas-next-fixture',
            requirements: ['auto-mas-core==3.0'],
            dependents: [],
          },
        ],
      },
    })
  vi.stubGlobal('window', {
    electronAPI: {
      pluginStartupPreview: preview,
    },
  })
  const view = testView(
    defineComponent(() => () => h(LaunchFailure, { title: '启动后端', conflictReport: report }))
  )
  view.stub({ AAlert: 'div', AButton: 'button', AProgress: 'progress', ASpace: 'aside' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    await vi.waitFor(() => expect(preview).toHaveBeenCalledOnce())
    expect(preview).toHaveBeenCalledWith(operationId, undefined)
    expect(view.find('strong', 'auto-mas-missing-fixture')).toBeTruthy()
    expect(view.find('code', 'auto-mas-core==2.0')).toBeTruthy()
    expect(view.find('p', '已恢复原环境和数据。')).toBeTruthy()
    await vi.waitFor(() => expect(view.find('p', error.message)?.props.role).toBe('status'))
    if (error.outcome === 'query_incomplete') {
      await fire(view.find('button', '重试预检')!, 'onClick')
      await vi.waitFor(() => expect(view.find('strong', 'auto-mas-next-fixture')).toBeTruthy())
      expect(preview).toHaveBeenLastCalledWith(operationId, [])
      expect(view.find('strong', 'auto-mas-missing-fixture')).toBeUndefined()
      expect(view.find('button', '重试预检')).toBeUndefined()
    }
  } finally {
    view.app.unmount()
  }
})

it('降级等不可重试的阻断没有冲突报告也可以退出修复', async () => {
  const appQuit = vi.fn()
  vi.stubGlobal('window', { electronAPI: { appQuit } })
  const view = testView(
    defineComponent(
      () => () => h(LaunchFailure, { title: '启动', message: '当前版本过低', startupBlocked: true })
    )
  )
  view.stub({ AAlert: 'div', AButton: 'button', AProgress: 'progress', ASpace: 'aside' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    expect(view.find('button', '重试')).toBeUndefined()
    await fire(view.find('button', '退出修复')!, 'onClick')
    expect(appQuit).toHaveBeenCalledOnce()
  } finally {
    view.app.unmount()
  }
})

it('普通启动失败不会读取旧安装留下的修复记录', async () => {
  const preview = vi.fn()
  vi.stubGlobal('window', {
    electronAPI: { pluginStartupPreview: preview },
  })
  const view = testView(
    defineComponent(() => () => h(LaunchFailure, { title: '启动后端', message: '本次启动失败' }))
  )
  view.stub({ AAlert: 'div', AButton: 'button', AProgress: 'progress', ASpace: 'aside' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  try {
    await vi.waitFor(() => expect(view.find('p', '本次启动失败')).toBeTruthy())
    expect(preview).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
  }
})
