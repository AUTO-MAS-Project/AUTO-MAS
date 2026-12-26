// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView, type TestNode } from '../../../tests/vueRenderer'
import type { DesktopSessionSnapshot } from '../../../electron/services/desktopSessionProtocol'
import DesktopSessionWindow from './DesktopSessionWindow.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, te: () => false }) }))
vi.mock('./DesktopSessionDiagnostics.vue', () => ({ default: { render: () => null } }))
vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))

function mountWindow() {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe(node: TestNode) {
        Object.assign(node, {
          getBoundingClientRect: () => ({ x: 0, y: 0, width: 700, height: 480 }),
        })
      }
      disconnect() {}
    }
  )
  const view = testView(DesktopSessionWindow)
  view.stub({
    'a-flex': 'flex',
    'a-badge': 'badge',
    'a-typography-text': 'text',
    'a-typography-paragraph': 'paragraph',
    'a-tag': 'tag',
    'a-alert': 'alert',
    'a-spin': 'spin',
    'a-space': 'space',
    'a-space-compact': 'compact',
    'a-button': 'button',
    'a-slider': 'slider',
  })
  view.mount()
  return view
}

it('分身连接后可在工具栏切换控制方式，保留音量并通过关闭窗口注销', async () => {
  const changeVolume = vi.fn()
  let listener: ((value: DesktopSessionSnapshot) => void) | undefined
  const snapshot: DesktopSessionSnapshot = {
    state: 'connected',
    windowState: 'visible',
    checks: [{ code: 'ready', required: true, ok: true, value: null }],
    busy: false,
    executing: false,
    controlMode: 'manual',
  }
  const changeControl = vi.fn(async () => {
    listener?.({ ...snapshot, controlMode: 'mas' })
    return { controlMode: 'mas' }
  })
  vi.stubGlobal('window', {
    electronAPI: {
      desktopSessionCheck: async () => snapshot,
      onDesktopSessionState: (cb: typeof listener) => {
        listener = cb
        return () => {}
      },
      desktopSessionSetControlMode: changeControl,
      desktopSessionVolume: changeVolume,
    },
  })
  const view = mountWindow()
  try {
    await vi.waitFor(() => expect(view.find('slider')).toBeDefined())
    const header = view.find('header')!
    expect(view.all(header)).toContain(view.find('slider'))
    expect(view.text(header)).toContain('bootstrap.desktopSession.volume')
    expect(view.text(header)).not.toMatch(/desktopSession\.(show|hide)\b/)
    expect(view.find('button', 'bootstrap.desktopSession.closeLogoff')).toBeUndefined()
    expect(view.find('button', 'bootstrap.desktopSession.viewLogs')).toBeDefined()
    const sliderChange = view.find('slider')?.props.onChange as (volume: number) => void
    sliderChange(30)
    expect(changeVolume).toHaveBeenCalledWith(30)
    const group = view.find('compact')!
    expect(view.all(header)).toContain(group)
    const mas = view.find('button', 'bootstrap.desktopSession.controlMas')!
    const manual = view.find('button', 'bootstrap.desktopSession.controlManual')!
    expect(manual.props['aria-pressed']).toBe(true)
    vi.useFakeTimers()
    await fire(mas, 'onClick')
    expect(changeControl).toHaveBeenCalledWith('mas')
    await vi.waitFor(() => expect(mas.props['aria-pressed']).toBe(true))
    expect(mas.props.title).toBe('bootstrap.desktopSession.controlMasHintLogoff')
    expect(manual.props['aria-pressed']).toBe(false)
    expect(view.find('alert')?.props.message).toBe('bootstrap.desktopSession.controlMasHintLogoff')
    await vi.advanceTimersByTimeAsync(6000)
    expect(view.find('alert')).toBeUndefined()
    changeControl.mockRejectedValueOnce(new Error('host_unavailable'))
    await fire(manual, 'onClick')
    await vi.waitFor(() =>
      expect(view.find('alert')?.props.message).toBe('bootstrap.desktopSession.controlFailed')
    )
  } finally {
    vi.useRealTimers()
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it.each(['cancel', 'main-only', 'split'] as const)(
  '收到队列请求并完成 %s 后结束加载，不额外连接分身',
  async variant => {
    const idle: DesktopSessionSnapshot = {
      state: 'idle',
      windowState: 'visible',
      checks: [{ code: 'ready', required: true, ok: true, value: null }],
      busy: false,
      executing: false,
    }
    const request = { queueIds: ['queue'], resolution: '1080p', forTask: false }
    const pending = vi.fn().mockResolvedValueOnce(request).mockResolvedValue(null)
    const result = {
      queueId: 'queue',
      taskId: 'task',
      targetKind: 'queue',
      code: '',
      label: 'selected queue',
      ...(variant === 'main-only' ? { executionSession: 'main' } : {}),
    }
    let listener: ((value: DesktopSessionSnapshot) => void) | undefined
    const start = vi.fn(async () => {
      if (variant === 'split') {
        listener?.({ ...idle, state: 'connected', sessionId: 3, controlMode: 'mas' })
      }
      return { queues: variant === 'cancel' ? [] : [result] }
    })
    vi.stubGlobal('window', {
      electronAPI: {
        desktopSessionCheck: async () => idle,
        desktopSessionPending: pending,
        desktopSessionStart: start,
        onDesktopSessionState: (cb: typeof listener) => {
          listener = cb
          return () => {}
        },
      },
    })
    const view = mountWindow()
    try {
      // 快速取消或仅派发主桌面也允许在 check() 恢复前消费 pending。
      await vi.waitFor(() => {
        expect(pending).toHaveBeenCalledTimes(2)
        expect(view.find('badge')?.props.text).toBe(
          variant === 'split'
            ? 'bootstrap.desktopSession.connected'
            : 'bootstrap.desktopSession.idle'
        )
      })
      expect(start).toHaveBeenCalledExactlyOnceWith({
        queueIds: ['queue'],
        resolution: '1080p',
        taskConnectId: undefined,
      })
      if (variant !== 'split') {
        const connect = view.find('button', 'bootstrap.desktopSession.start')!
        expect(connect.props.loading).toBe(false)
        expect(connect.props.disabled).toBe(false)
      } else {
        expect(view.find('button', 'bootstrap.desktopSession.closeLogoff')).toBeUndefined()
        expect(view.find('button', 'bootstrap.desktopSession.viewLogs')).toBeDefined()
      }
      if (variant !== 'cancel') expect(view.text(view.find('main')!)).toContain('selected queue')
    } finally {
      view.app.unmount()
      vi.unstubAllGlobals()
    }
  }
)

it.each(['pending_reboot', 'reboot_recheck_failed'] as const)(
  '%s 阻止当前预览自动启动，即使单项检测都通过',
  async status => {
    const start = vi.fn()
    const state: DesktopSessionSnapshot = {
      state: 'idle',
      windowState: 'visible',
      checks: [{ code: 'ready', required: true, ok: true, value: null }],
      busy: false,
      executing: false,
      pendingReboot: {
        status,
        recordId: 'repair',
        reason: 'lsm_access_denied',
        changes: ['rdp_local_disabled'],
        canUndo: true,
        createdAt: '2026-12-15T07:00:00Z',
      },
    }
    vi.stubGlobal('window', {
      electronAPI: { desktopSessionCheck: async () => state, desktopSessionStart: start },
    })
    const view = mountWindow()
    try {
      const title = status === 'pending_reboot' ? 'waitingTitle' : 'failedTitle'
      await vi.waitFor(() =>
        expect(view.find('badge')?.props.text).toBe(
          'bootstrap.desktopSession.pendingReboot.' + title
        )
      )
      expect(view.find('button', 'bootstrap.desktopSession.start')).toBeUndefined()
      expect(start).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
      vi.unstubAllGlobals()
    }
  }
)
