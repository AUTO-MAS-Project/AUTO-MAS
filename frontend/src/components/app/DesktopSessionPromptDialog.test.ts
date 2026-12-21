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
  ['mas', false, 'closePreviewAutoLogoff'],
  ['manual', false, 'closePreviewKeep'],
  ['mas', true, 'closePreviewRunning'],
  ['manual', true, 'closePreviewKeep'],
] satisfies [DesktopSessionCloseRisk['controlMode'], boolean, string][])(
  '关窗文案匹配 %s，任务运行=%s',
  async (controlMode, activeTasks, label) => {
    const selected: DesktopSessionPrompt = {
      id: 1,
      kind: activeTasks ? 'close-running' : 'close-idle',
      risk: { controlMode, activeTasks, unmanagedPrograms: false },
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

it.each([true, false])('主窗通用确认使用业务按钮并回传当前弹窗编号，危险操作=%s', async danger => {
  const respond = vi.fn()
  const selected: DesktopSessionPrompt = {
    id: 81,
    kind: 'confirmation',
    title: '操作',
    message: '确认操作？',
    cancel: '保留现状',
    confirm: '继续操作',
    danger,
  }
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
    await vi.waitFor(() => expect(view.find('button', '继续操作')).toBeDefined())
    expect(view.find('button', '继续操作')?.props.danger).toBe(danger)
    expect(view.find('button', '保留现状')).toBeDefined()
    await fire(view.find('button', '继续操作')!, 'onClick')
    expect(respond).toHaveBeenCalledWith(81, 'confirm')
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
