// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { testView, type TestNode } from '../../../tests/vueRenderer'
import DesktopSessionWindow from './DesktopSessionWindow.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, te: () => false }) }))
vi.mock('./DesktopSessionDiagnostics.vue', () => ({ default: { render: () => null } }))

it('分身连接后在顶行显示音量，保留注销按钮', async () => {
  const changeVolume = vi.fn()
  vi.stubGlobal('window', {
    electronAPI: {
      desktopSessionCheck: async () => ({
        state: 'connected',
        windowState: 'visible',
        checks: [{ ok: true }],
      }),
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
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
