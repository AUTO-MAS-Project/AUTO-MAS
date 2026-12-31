// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView } from '../../../tests/vueRenderer'
import LocalRdpPreviewAdapter from './LocalRdpPreviewAdapter.vue'

vi.mock('@/shared/ui/AppModal.vue', () => ({ default: { render: () => null } }))
vi.mock('@ant-design/icons-vue', () => ({ ExclamationCircleOutlined: {} }))
vi.mock('ant-design-vue', () => ({
  ConfigProvider: (_: unknown, { slots }: { slots: { default: () => unknown } }) => slots.default(),
  Alert: 'alert',
  Button: 'button',
  Select: 'select',
  theme: { defaultAlgorithm: () => ({ colorBgContainer: '#fff' }) },
}))

it('多用户预览取消接管不报错，切换失败后保留原模式并允许重试', async () => {
  let mode = 'manual'
  const control = vi.fn(async (next: string): Promise<string | undefined> => (mode = next))
  control.mockResolvedValueOnce(undefined)
  control.mockRejectedValueOnce(new Error('unconfirmed'))
  const labels = {
    channelConnected: '已连接',
    controlManual: '手动',
    controlMas: 'MAS',
    controlFailed: '切换失败',
    switchToMas: '交给 MAS',
    switchToManual: '手动控制',
    runOnce: '执行一次',
    taskErrors: {},
  }
  const events = { addEventListener: vi.fn(), removeEventListener: vi.fn() }
  vi.stubGlobal('window', {
    ...events,
    matchMedia: () => ({ ...events, matches: false }),
    rdpToolbar: { control, state: async () => ({ labels, mode }), onPrompt: () => vi.fn() },
  })
  vi.stubGlobal('document', {
    documentElement: {
      classList: { toggle: vi.fn() },
      style: { setProperty: vi.fn() },
    },
  })
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    }
  )
  vi.stubGlobal('requestAnimationFrame', () => 1)
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
  const view = testView(LocalRdpPreviewAdapter)
  view.stub({
    'a-flex': 'flex',
    'a-badge': 'badge',
    'a-alert': 'alert',
    'a-typography-text': 'text',
    'a-space': 'space',
    'a-space-compact': 'compact',
    'a-button': 'button',
  })
  try {
    view.mount()
    await vi.waitFor(() => expect(view.find('button', 'MAS')).toBeDefined())
    const mas = view.find('button', 'MAS')!
    await fire(mas, 'onClick')
    await vi.waitFor(() => expect(mas.props.disabled).toBe(false))
    expect(view.find('alert')).toBeUndefined()
    expect(view.find('button', '手动')?.props['aria-pressed']).toBe(true)
    await fire(mas, 'onClick')
    await vi.waitFor(() => expect(view.find('alert')?.props.message).toBe('切换失败'))
    expect(mas.props['aria-pressed']).toBe(false)
    await fire(mas, 'onClick')
    await vi.waitFor(() => expect(mas.props['aria-pressed']).toBe(true))
    expect(view.find('alert')?.props.message).toBe('交给 MAS')
    expect(view.find('button', '执行一次')?.props.disabled).toBe(false)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
