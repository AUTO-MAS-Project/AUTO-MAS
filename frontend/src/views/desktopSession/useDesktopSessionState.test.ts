// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { message } from 'ant-design-vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../electron/services/desktopSessionMessages.json'
import { fire, testView } from '../../../tests/vueRenderer'
import DesktopSessionSettings from './DesktopSessionSettings.vue'

vi.mock('@/utils/config', () => ({ getConfig: async () => ({}), saveConfig: vi.fn() }))

vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('@/components/ui/SettingRow.vue', () => ({
  default: defineComponent({
    props: { label: { type: String, required: true } },
    setup:
      (props, { slots }) =>
      () =>
        h('section', [props.label, slots.default?.()]),
  }),
}))

function mountSettings(invoke: ReturnType<typeof vi.fn>, supported = true, overrides = {}) {
  const target = new EventTarget()
  vi.stubGlobal(
    'window',
    Object.assign(target, {
      electronAPI: {
        desktopSessionSupported: async () => supported,
        localRdp: invoke,
        ...overrides,
      },
    })
  )
  const view = testView(defineComponent(() => () => h(DesktopSessionSettings, { active: true })))
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: { desktopSession: messages['zh-CN'] } } },
    })
  )
  view.stub({ 'a-button': 'button', 'a-select': 'select', 'a-alert': 'alert' })
  view.mount()
  return view
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it('只显示子会话状态和一个按钮，启用和禁用都不切换模式', async () => {
  const invoke = vi
    .fn()
    .mockResolvedValueOnce({ enabled: false, session: 'none' })
    .mockResolvedValueOnce({ enabled: true, session: 'none' })
    .mockResolvedValueOnce({ enabled: true, session: 'none' })
    .mockResolvedValueOnce({ disabled: true })
    .mockResolvedValueOnce({ enabled: false, session: 'none' })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：未启用'))
    expect(view.find('button', '打开桌面分身')).toBeUndefined()
    await fire(view.find('button', '一键启用')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：已启用'))
    await fire(view.find('button', '一键禁用')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：未启用'))
    expect(invoke.mock.calls).toEqual([
      ['childState'],
      ['enableChild', { expectedMode: 'desktop-session' }],
      ['childState'],
      ['disableChildForSwitch', { expectedMode: 'desktop-session' }],
      ['childState'],
    ])
  } finally {
    view.app.unmount()
  }
})

it('状态未知时只能重试读取；从预览返回时同步外部更改', async () => {
  const invoke = vi
    .fn()
    .mockRejectedValueOnce(new Error('session_mode_unknown'))
    .mockResolvedValueOnce({ enabled: true, session: 'none' })
    .mockResolvedValueOnce({ enabled: false, session: 'none' })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：未知'))
    await fire(view.find('button', '重试')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', '一键禁用')).toBeDefined())
    window.dispatchEvent(new Event('focus'))
    await vi.waitFor(() => expect(view.find('button', '一键启用')).toBeDefined())
    expect(invoke.mock.calls).toEqual([['childState'], ['childState'], ['childState']])
  } finally {
    view.app.unmount()
  }
})

it('禁用期间不重复提交，后端拒绝时按重新读取的状态显示', async () => {
  let reject!: (error: Error) => void
  const pending = new Promise<never>((_, fail) => {
    reject = fail
  })
  const invoke = vi
    .fn()
    .mockResolvedValueOnce({ enabled: true, session: 'none' })
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce({ enabled: true, session: 'none' })
  const view = mountSettings(invoke)
  try {
    const button = () => view.find('button', '一键禁用')!
    await vi.waitFor(() => expect(button()).toBeDefined())
    await fire(button(), 'onClick')
    expect(button().props.disabled).toBe(true)
    await fire(button(), 'onClick')
    reject(new Error('local_session_mode_busy'))
    await vi.waitFor(() => expect(button()?.props.disabled).toBe(false))
    expect(view.text()).toContain('桌面分身状态：已启用')
    expect(invoke).toHaveBeenCalledTimes(3)
    expect(message.error).toHaveBeenCalledWith(messages['zh-CN'].errors.busy)
  } finally {
    view.app.unmount()
  }
})

it('不支持桌面分身时不读取 Windows 开关', async () => {
  const invoke = vi.fn()
  const view = mountSettings(invoke, false)
  try {
    await Promise.resolve()
    expect(view.find('button', '重试')).toBeUndefined()
    expect(invoke).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
  }
})

it.each([
  ['connected', '显示分身'],
  ['unmanaged', '接管分身'],
])('已有分身 %s 可以单独打开、注销或禁用', async (session, label) => {
  const invoke = vi.fn(async (action: string) =>
    action === 'childState' ? { enabled: true, session } : { disabled: true }
  )
  const desktopSessionLogout = vi
    .fn()
    .mockResolvedValueOnce('closed')
    .mockResolvedValueOnce('logged-off')
  const desktopSessionOpen = vi.fn()
  const view = mountSettings(invoke, true, { desktopSessionLogout, desktopSessionOpen })
  try {
    await vi.waitFor(() => expect(view.find('button', label)).toBeDefined())
    await fire(view.find('button', label)!, 'onClick')
    await vi.waitFor(() =>
      expect(desktopSessionOpen).toHaveBeenCalledWith({ resolution: '1080p', queueIds: [] })
    )
    await fire(view.find('button', '注销分身')!, 'onClick')
    await vi.waitFor(() => expect(desktopSessionLogout).toHaveBeenCalledWith())
    expect(invoke.mock.calls.every(([action]) => action === 'childState')).toBe(true)
    await fire(view.find('button', '一键禁用')!, 'onClick')
    await vi.waitFor(() =>
      expect(invoke).toHaveBeenCalledWith('disableChildForSwitch', {
        expectedMode: 'desktop-session',
      })
    )
    expect(desktopSessionLogout).toHaveBeenCalledWith('disable')
  } finally {
    view.app.unmount()
  }
})

it.each(['cancelled', 'unverified', 'idle', 'blocked', 'closed', 'in-use'])(
  '注销结果为 %s 时不能继续禁用',
  async outcome => {
    const invoke = vi.fn(async (_action: string) => ({ enabled: true, session: 'unmanaged' }))
    const desktopSessionLogout = vi.fn(async () => outcome)
    const view = mountSettings(invoke, true, { desktopSessionLogout })
    try {
      await vi.waitFor(() => expect(view.find('button', '接管分身')).toBeDefined())
      await fire(view.find('button', '一键禁用')!, 'onClick')
      await vi.waitFor(() => expect(invoke).toHaveBeenCalledTimes(2))
      expect(desktopSessionLogout).toHaveBeenCalledWith('disable')
      expect(invoke.mock.calls.every(([action]) => action === 'childState')).toBe(true)
      if (outcome === 'in-use')
        expect(message.error).toHaveBeenCalledWith(messages['zh-CN'].childSwitch.inUse)
    } finally {
      view.app.unmount()
    }
  }
)
