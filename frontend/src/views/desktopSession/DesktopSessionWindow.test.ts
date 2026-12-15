// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView, type TestNode } from '../../../tests/vueRenderer'
import type { DesktopSessionSnapshot } from '../../../electron/services/desktopSessionProtocol'
import DesktopSessionWindow from './DesktopSessionWindow.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, te: () => false }) }))
vi.mock('./DesktopSessionDiagnostics.vue', () => ({ default: { render: () => null } }))
const { messageInfo } = vi.hoisted(() => ({ messageInfo: vi.fn() }))
vi.mock('ant-design-vue', () => ({ message: { info: messageInfo, error: vi.fn() } }))

it('分身连接后可在工具栏切换控制方式，保留音量与注销按钮', async () => {
  const changeVolume = vi.fn()
  let listener: ((value: DesktopSessionSnapshot) => void) | undefined
  const snapshot: DesktopSessionSnapshot = {
    state: 'connected',
    windowState: 'visible',
    checks: [{ code: 'ready', required: true, ok: true, value: null }],
    busy: false,
    executing: false,
    controlMode: 'manual',
    idleClosePolicy: 'keep',
  }
  const changeControl = vi.fn(async () => {
    listener?.({ ...snapshot, controlMode: 'mas', idleClosePolicy: 'logoff' })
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
  try {
    await vi.waitFor(() => expect(view.find('slider')).toBeDefined())
    const header = view.find('header')!
    expect(view.all(header)).toContain(view.find('slider'))
    expect(view.text(header)).toContain('bootstrap.desktopSession.volume')
    expect(view.text(header)).not.toMatch(/desktopSession\.(show|hide)\b/)
    expect(view.find('button', 'bootstrap.desktopSession.closeLogoff')).toBeDefined()
    const sliderChange = view.find('slider')?.props.onChange as (volume: number) => void
    sliderChange(30)
    expect(changeVolume).toHaveBeenCalledWith(30)
    const group = view.find('compact')!
    expect(view.all(header)).toContain(group)
    const mas = view.find('button', 'bootstrap.desktopSession.controlMas')!
    const manual = view.find('button', 'bootstrap.desktopSession.controlManual')!
    expect(manual.props['aria-pressed']).toBe(true)
    await fire(mas, 'onClick')
    expect(changeControl).toHaveBeenCalledWith('mas')
    await vi.waitFor(() => expect(mas.props['aria-pressed']).toBe(true))
    expect(mas.props.title).toBe('bootstrap.desktopSession.controlMasHintLogoff')
    expect(manual.props['aria-pressed']).toBe(false)
    expect(messageInfo).toHaveBeenCalledWith('bootstrap.desktopSession.controlMasIdle')
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
