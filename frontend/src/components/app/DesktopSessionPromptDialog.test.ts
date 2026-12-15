// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { fire, testView } from '../../../tests/vueRenderer'
import type {
  DesktopSessionCloseRisk,
  DesktopSessionPrompt,
} from '../../../electron/services/desktopSessionProtocol'
import DesktopSessionPromptDialog from './DesktopSessionPromptDialog.vue'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/components/ui/AppModal.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent(
      (_, { slots }) =>
        () =>
          h('dialog', slots.footer?.())
    ),
  }
})

it.each([
  ['mas', 'logoff', false, 'closePreviewAutoLogoff'],
  ['mas', 'disconnect', false, 'closePreviewAutoDisconnect'],
  ['manual', 'keep', false, 'closePreviewKeep'],
  ['mas', 'logoff', true, 'closePreviewRunning'],
] satisfies [
  DesktopSessionCloseRisk['controlMode'],
  DesktopSessionCloseRisk['idleClosePolicy'],
  boolean,
  string,
][])(
  '关窗文案匹配 %s/%s，任务运行=%s',
  async (controlMode, idleClosePolicy, activeTasks, label) => {
    const selected: DesktopSessionPrompt = {
      id: 1,
      kind: activeTasks ? 'close-running' : 'close-idle',
      risk: { controlMode, idleClosePolicy, activeTasks, unmanagedPrograms: false },
    }
    const respond = vi.fn()
    vi.stubGlobal('window', {
      electronAPI: {
        getLogger: () => ({ warn: vi.fn() }),
        desktopSessionGetPrompt: vi.fn().mockResolvedValueOnce(selected).mockResolvedValue(null),
        desktopSessionRespondToPrompt: respond,
      },
    })
    vi.stubGlobal('requestAnimationFrame', () => 0)
    const view = testView(DesktopSessionPromptDialog)
    view.stub({ 'a-space': 'space', 'a-button': 'button' })
    view.mount()
    try {
      const get = () => view.find('button', `bootstrap.desktopSession.${label}`)
      await vi.waitFor(() => expect(get()).toBeDefined())
      expect(view.find('button', 'bootstrap.desktopSession.cancel')).toBeDefined()
      expect(
        view.find(
          'button',
          `bootstrap.desktopSession.${activeTasks ? 'stopTasksLogoff' : 'closeLogoff'}`
        )
      ).toBeDefined()
      await fire(get()!, 'onClick')
      expect(respond).toHaveBeenCalledWith(1, 'detach')
    } finally {
      view.app.unmount()
      vi.unstubAllGlobals()
    }
  }
)
