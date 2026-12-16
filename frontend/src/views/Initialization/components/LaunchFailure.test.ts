// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { message as feedback } from 'ant-design-vue'
import { createI18n } from 'vue-i18n'
import { deferred, fire, testView } from '../../../../tests/vueRenderer'
import zhCN from '@/i18n/bootstrap/zh-CN.json'
import desktopSessionMessages from '../../../../electron/services/desktopSessionMessages.json'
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
  const { view } = mountRepair(report, preview)
  try {
    await vi.waitFor(() => expect(preview).toHaveBeenCalledOnce())
    expect(preview).toHaveBeenCalledWith(operationId, undefined)
    expect(view.find('strong', 'auto-mas-missing-fixture')).toBeTruthy()
    expect(view.find('code', 'auto-mas-core==2.0')).toBeTruthy()
    expect(view.find('p', '已恢复原环境和数据。')).toBeTruthy()
    expect(view.find('button', '重试')).toBeUndefined()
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

function mountRepair(report: PluginConflictReport, preview: ReturnType<typeof vi.fn>) {
  const action = vi.fn()
  vi.stubGlobal('window', { electronAPI: { pluginStartupPreview: preview } })
  const view = testView(
    defineComponent(
      () => () =>
        h(LaunchFailure, {
          title: '启动',
          conflictReport: report,
          failureActions: [{ kind: 'retry', labelKey: 'bootstrap.init.step.retry' }],
          onAction: action,
        })
    )
  )
  view.stub({ AAlert: 'div', AButton: 'button', AProgress: 'progress', ASpace: 'aside' })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  return { view, action }
}

it('换入中断后查询失败不开放预检，可直接重试原换入', async () => {
  const preview = vi.fn()
  const { view, action } = mountRepair(
    {
      operationId: 'op',
      outcome: 'query_incomplete',
      startupOutcome: 'query_incomplete',
      stage: 'yanks',
      retryOnly: true,
      retryable: true,
      message: '撤包未查清',
      conflicts: [],
    },
    preview
  )
  try {
    await vi.waitFor(() => expect(view.find('button', '重试')).toBeTruthy())
    expect(preview).not.toHaveBeenCalled()
    expect(view.find('button', '重试预检')).toBeUndefined()
    await fire(view.find('button', '重试')!, 'onClick')
    expect(action).toHaveBeenCalledExactlyOnceWith('retry')
  } finally {
    view.app.unmount()
  }
})

it('整包恢复后取消全部卸载可普通重试，只有选择匹配才可确认预检方案', async () => {
  const report: PluginConflictReport = {
    operationId: 'op',
    outcome: 'failed',
    startupOutcome: 'startup_failed',
    recovery: 'retained_new_sdk_restored_data',
    stage: 'plugin_load',
    retryable: true,
    message: '缺包',
    conflicts: [],
  }
  const choices = [
    {
      pluginName: 'test',
      displayName: '测试插件',
      packageName: 'auto-mas-test',
      installedVersion: '1.0',
      dependents: [],
      requiresDist: [],
      affectedData: { scripts: 0, plans: 0, games: 0 },
    },
  ]
  const changes = { uninstalls: ['test'], resolved: [] }
  const preview = vi
    .fn()
    .mockResolvedValueOnce({ operationId: 'op', choices, report })
    .mockResolvedValueOnce({ operationId: 'op', choices, changes })
    .mockRejectedValueOnce(new Error('预检中断'))
  const { view, action } = mountRepair(report, preview)
  const select = (checked: boolean) =>
    fire(view.find('input')!, 'onChange', { target: { checked } })
  try {
    await vi.waitFor(() => expect(view.find('input')).toBeTruthy())
    expect(view.find('button', '重试')).toBeTruthy()
    await select(true)
    expect(view.find('button', '重试')).toBeUndefined()
    await select(false)
    expect(view.find('button', '重试')).toBeTruthy()
    await select(true)
    await fire(view.find('button', '重新预检')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', '确认')).toBeTruthy())
    await select(false)
    expect(view.find('button', '确认')).toBeUndefined()
    await fire(view.find('button', '重试')!, 'onClick')
    expect(action).toHaveBeenCalledExactlyOnceWith('retry')
    await select(true)
    await fire(view.find('button', '确认')!, 'onClick')
    expect(action).toHaveBeenLastCalledWith('retry', { operationId: 'op', ...changes })
    await fire(view.find('button', '重新预检')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', '确认')).toBeUndefined())
    expect(view.find('button', '重试')).toBeUndefined()
    expect(view.find('button', '重新预检')?.props.disabled).toBe(false)
  } finally {
    view.app.unmount()
  }
})

it.each([true, false])('降级等启动阻断仍要先通过退出预检（%s）', async success => {
  const appQuit = vi.fn()
  const preflight = deferred<{ success: boolean }>()
  const appStopBackendForQuit = vi.fn(() => preflight.promise)
  const warning = vi.spyOn(feedback, 'warning').mockImplementation(vi.fn())
  vi.stubGlobal('window', { electronAPI: { appQuit, appStopBackendForQuit } })
  const view = testView(
    defineComponent(
      () => () => h(LaunchFailure, { title: '启动', message: '当前版本过低', startupBlocked: true })
    )
  )
  view.stub({ AAlert: 'div', AButton: 'button', AProgress: 'progress', ASpace: 'aside' })
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: {
        'zh-CN': { bootstrap: { ...zhCN, desktopSession: desktopSessionMessages['zh-CN'] } },
      },
    })
  )
  view.mount()
  try {
    expect(view.find('button', '重试')).toBeUndefined()
    await fire(view.find('button', '退出修复')!, 'onClick')
    expect(appStopBackendForQuit).toHaveBeenCalledOnce()
    expect(appQuit).not.toHaveBeenCalled()
    preflight.resolve({ success })
    await vi.waitFor(() => expect(success ? appQuit : warning).toHaveBeenCalledOnce())
    expect(appQuit).toHaveBeenCalledTimes(success ? 1 : 0)
    if (!success) expect(warning).toHaveBeenCalledWith(desktopSessionMessages['zh-CN'].closeFailed)
  } finally {
    warning.mockRestore()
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
