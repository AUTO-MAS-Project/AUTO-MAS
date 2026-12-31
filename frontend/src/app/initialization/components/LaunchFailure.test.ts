// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { message as feedback } from 'ant-design-vue'
import { createI18n } from 'vue-i18n'
import { deferred, fire, testView } from '../../../../tests/vueRenderer'
import zhCN from '@/core/i18n/bootstrap/zh-CN.json'
import { decideFailureActions } from '@/app/bootstrap/initializationDecision'
import desktopSessionMessages from '../../../../electron/services/desktopSessionMessages.json'
import type { PluginConflictReport } from '../../../../electron/services/runtime/pluginConflictReport'
import LaunchFailure from './LaunchFailure.vue'

vi.mock('@/core/logs/useLogExport', () => ({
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

const confirm = vi.hoisted(() => vi.fn())
vi.mock('ant-design-vue', () => ({ Modal: { confirm }, message: { warning: vi.fn() } }))

it('查询不完整时直接回到主循环，不启动独立求解', async () => {
  const { view, action } = mountRepair({
    operationId: 'op',
    outcome: 'query_incomplete',
    startupOutcome: 'query_incomplete',
    stage: 'catalog',
    message: '发行清单暂时不可用',
    retryable: true,
    conflicts: [],
  })
  try {
    await fire(view.find('button', zhCN.pluginConflict.retryQuery)!, 'onClick')
    expect(action).toHaveBeenCalledExactlyOnceWith('retry', { operationId: 'op', uninstalls: [] })
  } finally {
    view.app.unmount()
  }
})

it('旧安装交接中断时直接显示原路径与恢复提示，不提供查询或启动重试', () => {
  const message = '请先恢复旧环境 plugins/pypi/site-packages.previous'
  const { view } = mountRepair({
    operationId: 'op',
    code: 'LEGACY_INSTALLATION_INCOMPLETE',
    outcome: 'failed',
    startupOutcome: 'prepare_failed',
    stage: 'candidate.input',
    message,
    retryable: false,
    conflicts: [],
  })
  try {
    const notice = view.all().find(node => node.props.role === 'alert')
    expect(notice).toBeDefined()
    expect(view.text(notice)).toContain(message)
    expect(view.text(notice)).toContain(zhCN.failure.legacyHandoffNext)
    expect(view.find('button', zhCN.pluginConflict.retryQuery)).toBeUndefined()
    expect(view.find('button', zhCN.init.step.retry)).toBeUndefined()
    expect(view.find('button', zhCN.pluginConflict.exitRepair)).toBeTruthy()
  } finally {
    view.app.unmount()
  }
})

function mountRepair(report: PluginConflictReport) {
  const action = vi.fn()
  vi.stubGlobal('window', { electronAPI: {} })
  const view = testView(
    defineComponent(
      () => () =>
        h(LaunchFailure, {
          title: '启动',
          conflictReport: report,
          failureActions: decideFailureActions({
            code: report.code,
            retryable: report.retryable,
            stage: 'backend',
            runtimeMode: 'managed',
          }).actions,
          onAction: action,
        })
    )
  )
  view.stub({
    AAlert: 'div',
    AButton: 'button',
    ABadge: 'span',
    ACheckbox: 'input',
    ACheckboxGroup: 'div',
    AProgress: 'progress',
    ASpace: 'aside',
  })
  view.app.use(
    createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': { bootstrap: zhCN } } })
  )
  view.mount()
  return { view, action }
}

it('换入中断后查询失败不开放预检，可直接重试原换入', async () => {
  const { view, action } = mountRepair({
    operationId: 'op',
    outcome: 'query_incomplete',
    startupOutcome: 'query_incomplete',
    stage: 'yanks',
    retryOnly: true,
    retryable: true,
    message: '撤包未查清',
    conflicts: [],
  })
  try {
    await vi.waitFor(() => expect(view.find('button', '重试')).toBeTruthy())
    expect(view.find('button', '重试预检')).toBeUndefined()
    await fire(view.find('button', '重试')!, 'onClick')
    expect(action).toHaveBeenCalledExactlyOnceWith('retry')
  } finally {
    view.app.unmount()
  }
})

it('取消全部卸载可普通重试，选中后只向启动主流程提交一次', async () => {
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
  const { view, action } = mountRepair({
    ...report,
    choices: choices.map(c => ({ ...c, effectiveSpecifier: null })),
  })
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
    expect(action).toHaveBeenCalledOnce()
    expect(action).toHaveBeenLastCalledWith('retry', { operationId: 'op', uninstalls: ['test'] })
    await fire(view.find('button', '重新预检')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', '查看最终方案')).toBeUndefined())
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
  view.stub({
    AAlert: 'div',
    AButton: 'button',
    ABadge: 'span',
    ACheckbox: 'input',
    ACheckboxGroup: 'div',
    AProgress: 'progress',
    ASpace: 'aside',
  })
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

it('可用历史备份须明确确认后按原编号还原', async () => {
  const { view, action } = mountRepair({
    operationId: 'op',
    stage: 'config_migration',
    outcome: 'failed',
    startupOutcome: 'startup_failed',
    retryable: true,
    message: '失败',
    conflicts: [],
    backup: { id: 'history', completedAt: '2026-01-01T00:00:00Z' },
  })
  try {
    const label = zhCN.pluginConflict.restoreBackup.replace(
      '{time}',
      new Date('2026-01-01T00:00:00Z').toLocaleString()
    )
    await vi.waitFor(() => expect(view.find('button', label)).toBeTruthy())
    await fire(view.find('button', label)!, 'onClick')
    expect(action).not.toHaveBeenCalled()
    expect(confirm).toHaveBeenCalledOnce()
    confirm.mock.calls[0][0].onOk()
    expect(action).toHaveBeenCalledWith('retry', {
      operationId: 'op',
      uninstalls: [],
      restoreBackupId: 'history',
    })
  } finally {
    view.app.unmount()
  }
})

it('多轮无解回显已确认的卸载项，可以追加或全部清空后重试', async () => {
  const { view, action } = mountRepair({
    operationId: 'op',
    outcome: 'unsolvable',
    startupOutcome: 'unsolvable',
    stage: 'candidate.solve',
    retryable: true,
    message: '',
    conflicts: [],
    confirmedUninstalls: ['first'],
    choices: ['first', 'second'].map(pluginName => ({
      pluginName,
      displayName: pluginName,
      packageName: pluginName,
      installedVersion: '1.0',
      requiresDist: [],
      dependents: [],
      effectiveSpecifier: null,
      affectedData: { scripts: 0, plans: 0, games: 0 },
    })),
  })
  try {
    const [a, b] = view.all().filter(el => el.tag === 'input')
    expect(a.props.checked).toBe(true)
    expect(b.props.checked).toBe(false)
    await fire(b, 'onChange', { target: { checked: true } })
    const button = view.find('button', '重新预检')!
    await fire(button, 'onClick')
    expect(action).toHaveBeenLastCalledWith('retry', {
      operationId: 'op',
      uninstalls: ['first', 'second'],
    })
    for (const box of [a, b]) await fire(box, 'onChange', { target: { checked: false } })
    expect(button.props.disabled).toBe(false)
    await fire(button, 'onClick')
    expect(action).toHaveBeenLastCalledWith('retry', { operationId: 'op', uninstalls: [] })
  } finally {
    view.app.unmount()
  }
})
