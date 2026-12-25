// @vitest-environment vue-client
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { message } from 'ant-design-vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../electron/services/desktopSessionMessages.json'
import { fire, testView } from '../../../tests/vueRenderer'
import RdpStatusSettings from './RdpStatusSettings.vue'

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

function mountSettings(invoke: ReturnType<typeof vi.fn>, supported = true) {
  const target = new EventTarget()
  vi.stubGlobal(
    'window',
    Object.assign(target, {
      electronAPI: { desktopSessionSupported: async () => supported, localRdp: invoke },
    })
  )
  const view = testView(defineComponent(() => () => h(RdpStatusSettings, { active: true })))
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: { desktopSession: messages['zh-CN'] } } },
    })
  )
  view.stub({ 'a-button': 'button' })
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
    .mockResolvedValueOnce({ enabled: false })
    .mockResolvedValueOnce({ enabled: true })
    .mockResolvedValueOnce({ disabled: true })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：未启用'))
    expect(view.all().filter(el => el.tag === 'button')).toHaveLength(1)
    await fire(view.find('button', '一键启用')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：已启用'))
    await fire(view.find('button', '一键禁用')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('桌面分身状态：未启用'))
    expect(invoke.mock.calls).toEqual([
      ['childState'],
      ['enableChild', { expectedMode: 'desktop-session' }],
      ['disableChildForSwitch', { expectedMode: 'desktop-session' }],
    ])
  } finally {
    view.app.unmount()
  }
})

it('状态未知时只能重试读取；从预览返回时同步外部更改', async () => {
  const invoke = vi
    .fn()
    .mockRejectedValueOnce(new Error('session_mode_unknown'))
    .mockResolvedValueOnce({ enabled: true })
    .mockResolvedValueOnce({ enabled: false })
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
    .mockResolvedValueOnce({ enabled: true })
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce({ enabled: true })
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
    expect(view.find('button')).toBeUndefined()
    expect(invoke).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
  }
})
