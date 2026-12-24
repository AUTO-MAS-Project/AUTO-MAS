// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../../electron/services/localRdpMessages.json'
import { fire, testView } from '../../../../tests/vueRenderer'
import ExecutionSessionSettings from './ExecutionSessionSettings.vue'

vi.mock('../../desktop-session/DesktopSessionSettings.vue', () => ({
  default: defineComponent(() => () => h('desktop-pane')),
}))
vi.mock('../../desktop-session/RdpStatusSettings.vue', () => ({
  default: defineComponent(() => () => h('status-pane')),
}))
vi.mock('../../desktop-session/localRdp/LocalRdpSettings.vue', () => ({
  default: defineComponent(() => () => h('local-pane')),
}))
vi.mock('@/shared/ui', () => {
  const slot = defineComponent(
    (_, { slots }) =>
      () =>
        h('section', slots.default?.())
  )
  return {
    SectionCard: slot,
    SettingRow: slot,
    AppModal: defineComponent({
      props: {
        open: Boolean,
        footer: { type: String, default: 'confirm' },
        okDisabled: Boolean,
        okText: String,
        layer: String,
      },
      emits: ['ok', 'update:open'],
      setup:
        (props, { emit, slots }) =>
        () =>
          props.open
            ? h('modal', { layer: props.layer }, [
                ...(slots.default?.() ?? []),
                h(
                  'button',
                  { onClick: () => emit('update:open', false) },
                  props.layer === 'nested' ? 'Cancel nested' : 'Cancel'
                ),
                ...(props.footer === 'confirm'
                  ? [
                      h(
                        'button',
                        { disabled: props.okDisabled, onClick: () => emit('ok') },
                        props.okText || 'Confirm'
                      ),
                    ]
                  : []),
              ])
            : null,
    }),
  }
})
function mountView(updateSettings = vi.fn(async () => true)) {
  const view = testView(
    defineComponent(
      () => () =>
        h(ExecutionSessionSettings, {
          active: true,
          settings: {},
          handleSettingGroupChange: updateSettings,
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
  return view
}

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
  const view = mountView()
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

it.each(['success', 'cancel', 'busy', 'failed', 'changed', 'still-enabled', 'unverified'] as const)(
  'confirms Windows child sessions OFF separately, then rechecks before writing (%s)',
  async outcome => {
    let phase = 0
    let current = 'desktop-session'
    const invoke = vi.fn(
      async (
        action: string,
        request?: { expectedMode: string; mode?: string; checkOnly?: boolean }
      ) => {
        if (action === 'modeState') return { supported: true, mode: current }
        if (action === 'disableChildForSwitch') {
          phase = 1
          if (outcome === 'failed') throw new Error('child_session_disable_denied')
          return { disabled: outcome !== 'unverified' }
        }
        if (action !== 'mode') throw new Error('unexpected action: ' + action)
        if (!phase)
          throw new Error(outcome === 'busy' ? 'local_session_mode_busy' : 'session_mode_enabled')
        if (outcome === 'changed') throw new Error('session_mode_changed')
        if (outcome === 'still-enabled') throw new Error('session_mode_enabled')
        if (request?.checkOnly === false) current = request.mode!
        return { mode: request!.mode }
      }
    )
    vi.stubGlobal('window', { electronAPI: { localRdp: invoke } })
    const updateSettings = vi.fn(async () => true)
    const view = mountView(updateSettings)
    try {
      await vi.waitFor(() => expect(view.find('desktop-pane')).toBeDefined())
      await fire(view.find('segmented')!, 'onChange', 'local-rdp')
      const buttons = (s: string) =>
        view.all().filter(e => e.tag === 'button' && view.text(e) === s)
      const label = messages['zh-CN'].disableChild
      await vi.waitFor(() => expect(view.find('alert')).toBeDefined())
      expect(buttons(label).length).toBe(outcome === 'busy' ? 0 : 1)
      if (outcome !== 'busy') {
        await fire(buttons(label)[0], 'onClick')
        expect(view.text()).toContain('不更改其他环境设置')
        expect(view.text()).toContain('不改原配置')
        expect(invoke).not.toHaveBeenCalledWith('disableChildForSwitch', expect.anything())
        if (outcome === 'cancel') await fire(view.find('button', 'Cancel nested')!, 'onClick')
        else {
          await fire(buttons(label)[1], 'onClick')
          await vi.waitFor(() =>
            expect(invoke).toHaveBeenCalledWith('disableChildForSwitch', {
              expectedMode: 'desktop-session',
            })
          )
        }
      }
      const check = { expectedMode: 'desktop-session', mode: 'local-rdp', checkOnly: true }
      const write = { ...check, checkOnly: false }
      if (outcome === 'success') {
        await vi.waitFor(() => expect(view.find('local-pane')).toBeDefined())
        expect(invoke.mock.calls.filter(([a]) => a !== 'modeState')).toEqual([
          ['mode', check],
          ['disableChildForSwitch', { expectedMode: 'desktop-session' }],
          ['mode', check],
          ['mode', write],
        ])
      } else {
        expect(invoke).not.toHaveBeenCalledWith('mode', write)
        expect(view.find('desktop-pane')).toBeDefined()
      }
      expect(updateSettings).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
      vi.unstubAllGlobals()
    }
  }
)
