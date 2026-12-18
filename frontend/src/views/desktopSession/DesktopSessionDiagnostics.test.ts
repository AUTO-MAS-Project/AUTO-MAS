// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, shallowRef } from 'vue'
import { message } from 'ant-design-vue'
import { fire, testView } from '../../../tests/vueRenderer'
import type { DesktopSessionSnapshot } from '../../../electron/services/desktopSessionProtocol'
import DesktopSessionDiagnostics from './DesktopSessionDiagnostics.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, te: () => true }) }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn(), success: vi.fn() } }))
vi.mock('@/components/ui', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    AppModal: defineComponent({
      props: { open: Boolean },
      setup:
        (props, { slots }) =>
        () =>
          props.open ? h('modal', slots.default?.()) : null,
    }),
  }
})

const snapshot: DesktopSessionSnapshot = {
  state: 'blocked',
  windowState: 'visible',
  checks: [{ code: 'rdp_listener', value: null, ok: false, required: true }],
  repairPlan: ['rdp_local_disabled'],
  busy: false,
  executing: false,
}
const prefix = 'bootstrap.desktopSession.'
const label = (key: string) => prefix + key
const repair = vi.fn(async () => undefined)
const undo = vi.fn(async () => undefined)
const exportLogs = vi.fn<Window['electronAPI']['exportLogs']>()
const showItemInFolder = vi.fn()

function mountDiagnostics(current = snapshot) {
  vi.stubGlobal('window', {
    electronAPI: {
      desktopSessionRepair: repair,
      desktopSessionUndoRepair: undo,
      exportLogs,
      showItemInFolder,
      getLogger: () => ({ info() {}, error() {} }),
    },
  })
  const data = shallowRef(current)
  const confirming = shallowRef(false)
  const repairing = shallowRef(false)
  const view = testView(
    defineComponent({
      setup: () => () =>
        h(DesktopSessionDiagnostics, {
          snapshot: data.value,
          blocked: true,
          checking: false,
          starting: false,
          confirming: confirming.value,
          repairing: repairing.value,
          'onUpdate:confirming': value => (confirming.value = value),
          'onUpdate:repairing': value => (repairing.value = value),
        }),
    })
  )
  view.stub({
    'a-alert': 'alert',
    'a-button': 'button',
    'a-checkbox': 'checkbox',
    'a-flex': 'flex',
    'a-typography-text': 'text',
  })
  view.mount()
  return { ...view, data }
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  exportLogs.mockReset()
})

it('每次打开修复确认框都默认不保留，只有本次勾选才发送 true', async () => {
  const view = mountDiagnostics()
  const tryRepair = () => fire(view.find('button', label('tryRepair'))!, 'onClick')
  const checkbox = () => view.find('checkbox', label('pendingReboot.allowPreserve'))!
  try {
    await tryRepair()
    expect(checkbox().props.checked).toBe(false)
    await fire(checkbox(), 'onUpdate:checked', true)
    expect(checkbox().props.checked).toBe(true)
    await fire(view.find('modal')!, 'onCancel')
    expect(repair).not.toHaveBeenCalled()

    await tryRepair()
    expect(checkbox().props.checked).toBe(false)
    await fire(view.find('modal')!, 'onOk')
    expect(repair).toHaveBeenCalledExactlyOnceWith(snapshot.repairPlan, false)

    await tryRepair()
    await fire(checkbox(), 'onUpdate:checked', true)
    await fire(view.find('modal')!, 'onOk')
    expect(repair).toHaveBeenLastCalledWith(snapshot.repairPlan, true)
  } finally {
    view.app.unmount()
  }
})

it('中断的修复不显示等待重启，明确列出尚未还原的服务并允许重新撤销', async () => {
  const view = mountDiagnostics({
    ...snapshot,
    checks: [{ code: 'term_service_not_restored', ok: false, value: null, required: false }],
    pendingReboot: {
      status: 'repair_interrupted',
      recordId: 'incomplete',
      reason: 'repair_interrupted',
      changes: ['term_service_stopped'],
      createdAt: '2026-12-15T07:30:00Z',
      canUndo: true,
    },
  })
  try {
    expect(view.find('alert')?.props.message).toBe(label('pendingReboot.interruptedTitle'))
    expect(view.find('alert')?.props.description).toBe(
      label('errors.environment_repair_interrupted')
    )
    expect(view.find('text', label('diagnostics.term_service_not_restored'))).toBeDefined()
    expect(view.find('button', label('tryRepair'))).toBeUndefined()
    await fire(view.find('button', label('pendingReboot.undo'))!, 'onClick')
    await fire(view.find('modal')!, 'onOk')
    expect(undo).toHaveBeenCalledExactlyOnceWith('incomplete')
  } finally {
    view.app.unmount()
  }
})

it('无法确认服务归属时，在待重启页面和确认框提前提示撤销限制，但不隐藏撤销入口', async () => {
  const pending = {
    status: 'pending_reboot' as const,
    recordId: 'partial-undo',
    reason: 'term_service_pending' as const,
    changes: snapshot.repairPlan!,
    createdAt: '2026-12-15T07:30:00Z',
    canUndo: true,
    undoNeedsServiceStop: true as const,
  }
  const guidance = label('pendingReboot.undoServiceLimited')
  const view = mountDiagnostics({ ...snapshot, pendingReboot: pending })
  try {
    const alerts = () => view.all().filter(node => node.tag === 'alert')
    expect(alerts().some(node => node.props.message === guidance)).toBe(true)
    await fire(view.find('button', label('pendingReboot.undo'))!, 'onClick')
    expect(alerts().some(node => node.props.description === guidance)).toBe(true)
    await fire(view.find('modal')!, 'onOk')
    expect(undo).toHaveBeenCalledExactlyOnceWith(pending.recordId)

    view.data.value = {
      ...snapshot,
      pendingReboot: { ...pending, undoNeedsServiceStop: undefined },
    }
    await nextTick()
    expect(alerts().some(node => node.props.message === guidance)).toBe(false)
    expect(view.find('button', label('pendingReboot.undo'))).toBeDefined()
  } finally {
    view.app.unmount()
  }
})

it('等待重启时不显示再次修复，重启复查失败显示具体项与导出，可确认撤销当前记录', async () => {
  const pending = {
    status: 'pending_reboot' as const,
    recordId: 'current-repair',
    reason: 'windows_pending_reboot' as const,
    changes: snapshot.repairPlan!,
    createdAt: '2026-12-15T07:30:00Z',
    canUndo: true,
  }
  const view = mountDiagnostics({ ...snapshot, pendingReboot: pending })
  try {
    expect(view.find('alert')?.props.message).toBe(label('pendingReboot.waitingTitle'))
    expect(view.find('button', label('tryRepair'))).toBeUndefined()

    view.data.value = {
      ...snapshot,
      pendingReboot: { ...pending, status: 'reboot_recheck_failed' },
    }
    await nextTick()
    expect(view.find('alert')?.props.message).toBe(label('pendingReboot.failedTitle'))
    expect(view.find('alert')?.props.description).toBe(label('pendingReboot.failedHelp'))
    expect(view.find('text', label('diagnostics.rdp_listener'))).toBeDefined()
    exportLogs.mockResolvedValueOnce({ success: true, zipPath: 'logs.zip' })
    await fire(view.find('button', 'bootstrap.logs.package')!, 'onClick')
    await vi.waitFor(() => expect(showItemInFolder).toHaveBeenCalledWith('logs.zip'))
    expect(exportLogs).toHaveBeenCalledExactlyOnceWith({
      title: 'bootstrap.logs.package',
      zipFilterName: 'bootstrap.misc.zipArchive',
    })

    await fire(view.find('button', label('pendingReboot.undo'))!, 'onClick')
    expect(undo).not.toHaveBeenCalled()
    expect(view.find('checkbox')).toBeUndefined()
    await fire(view.find('modal')!, 'onOk')
    expect(undo).toHaveBeenCalledExactlyOnceWith(pending.recordId)
    expect(repair).not.toHaveBeenCalled()

    view.data.value = { ...snapshot, checks: [], repairPlan: [] }
    await nextTick()
    expect(view.find('button', label('pendingReboot.undo'))).toBeUndefined()
    expect(view.find('alert')?.props.message).not.toBe(label('pendingReboot.failedTitle'))
  } finally {
    view.app.unmount()
  }
})

it('诊断页的日志导出沿用设置的等待状态，重复点击不会重复打开，取消后可以重试', async () => {
  let cancel!: () => void
  exportLogs.mockImplementationOnce(
    () => new Promise(resolve => (cancel = () => resolve({ success: false, error: '用户取消' })))
  )
  const view = mountDiagnostics({ ...snapshot, code: 'environment_undo_failed' })
  const button = () => view.find('button', 'bootstrap.logs.package')!
  try {
    await fire(button(), 'onClick')
    expect(button().props.loading).toBe(true)
    await fire(button(), 'onClick')
    expect(exportLogs).toHaveBeenCalledOnce()
    cancel()
    await vi.waitFor(() => expect(button().props.loading).toBe(false))
    expect(message.error).not.toHaveBeenCalled()
    expect(message.success).not.toHaveBeenCalled()
    expect(showItemInFolder).not.toHaveBeenCalled()

    exportLogs.mockResolvedValueOnce({ success: false, errorCode: 'no-files' })
    await fire(button(), 'onClick')
    await vi.waitFor(() =>
      expect(message.error).toHaveBeenCalledWith('bootstrap.logs.toast.noFiles')
    )
  } finally {
    view.app.unmount()
  }
})
