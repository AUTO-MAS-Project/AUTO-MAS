// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../../electron/services/localRdpMessages.json'
import { fire, testView } from '../../../../tests/vueRenderer'
import ExecutionSessionSettings from './ExecutionSessionSettings.vue'

vi.mock('../../desktopSession/DesktopSessionSettings.vue', () => ({
  default: defineComponent(() => () => h('desktop-pane')),
}))
vi.mock('../../desktopSession/RdpStatusSettings.vue', () => ({
  default: defineComponent(() => () => h('status-pane')),
}))
vi.mock('../../localRdp/LocalRdpSettings.vue', () => ({
  default: defineComponent(() => () => h('local-pane')),
}))
vi.mock('@/components/ui', () => {
  const slot = defineComponent(
    (_, { slots }) =>
      () =>
        h('section', slots.default?.())
  )
  return {
    SectionCard: slot,
    SettingRow: slot,
    AppModal: defineComponent({
      props: { open: Boolean, footer: String, okDisabled: Boolean },
      emits: ['ok', 'update:open'],
      setup:
        (props, { emit, slots }) =>
        () =>
          props.open
            ? h('modal', [
                ...(slots.default?.() ?? []),
                h('button', { onClick: () => emit('update:open', false) }, 'Cancel'),
                ...(props.footer === 'confirm'
                  ? [
                      h(
                        'button',
                        { disabled: props.okDisabled, onClick: () => emit('ok') },
                        'Confirm'
                      ),
                    ]
                  : []),
              ])
            : null,
    }),
  }
})
it('always explains a change, cancels without a write, rechecks on confirmation, and mounts only the selected pane', async () => {
  let mode = 'desktop-session'
  let blocked = false
  const invoke = vi.fn(async (action: string, request?: { mode: string; checkOnly: boolean }) => {
    if (action === 'modeState') return { mode, supported: true }
    if (blocked) throw new Error('session_mode_enabled')
    if (!request!.checkOnly) mode = request!.mode
    return { mode }
  })
  vi.stubGlobal('window', { electronAPI: { localRdp: invoke } })
  const view = testView(
    defineComponent(
      () => () =>
        h(ExecutionSessionSettings, {
          active: true,
          settings: {},
          handleSettingGroupChange: async () => true,
        })
    )
  )
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: { localRdp: messages['zh-CN'] } } },
    })
  )
  view.stub({ 'a-segmented': 'segmented', 'a-alert': 'alert', 'a-button': 'button' })
  view.mount()
  try {
    await vi.waitFor(() => expect(view.find('desktop-pane')).toBeDefined())
    expect(view.find('local-pane')).toBeUndefined()
    const choose = (target: string) => fire(view.find('segmented')!, 'onChange', target)
    await choose('desktop-session')
    expect(view.find('modal')).toBeUndefined()
    await choose('local-rdp')
    expect(view.text()).toContain('互斥')
    expect(view.text()).toContain('主桌面')
    expect(invoke).toHaveBeenCalledWith('mode', {
      expectedMode: 'desktop-session',
      mode: 'local-rdp',
      checkOnly: true,
    })
    await fire(view.find('button', 'Cancel')!, 'onClick')
    expect(mode).toBe('desktop-session')
    await choose('local-rdp')
    await vi.waitFor(() => expect(view.find('button', 'Confirm')?.props.disabled).toBe(false))
    await fire(view.find('button', 'Confirm')!, 'onClick')
    await vi.waitFor(() => expect(view.find('local-pane')).toBeDefined())
    expect(view.find('desktop-pane')).toBeUndefined()
    // 状态变化发生在预检与确认之间：服务端拒绝，旧面板和配置都保留。
    await choose('desktop-session')
    await vi.waitFor(() => expect(view.find('button', 'Confirm')?.props.disabled).toBe(false))
    blocked = true
    await fire(view.find('button', 'Confirm')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', 'Confirm')).toBeUndefined())
    expect(view.find('alert')?.props.message).toContain('当前模式仍已启用')
    expect(mode).toBe('local-rdp')
    expect(view.find('local-pane')).toBeDefined()
    await fire(view.find('button', 'Cancel')!, 'onClick')
    await choose('desktop-session')
    await vi.waitFor(() => expect(view.find('alert')?.props.message).toContain('当前模式仍已启用'))
    expect(view.find('button', 'Confirm')).toBeUndefined()
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
