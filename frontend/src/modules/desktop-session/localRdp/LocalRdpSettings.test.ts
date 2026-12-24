// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref, type PropType } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../../electron/services/localRdpMessages.json'
import type {
  LocalRdpDetection,
  LocalRdpState,
} from '../../../../electron/services/localRdpProtocol'
import { fire, testView } from '../../../../tests/vueRenderer'
import LocalRdpSettings from './LocalRdpSettings.vue'

vi.mock('ant-design-vue', () => ({
  message: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}))
vi.mock('@/host/config/config', () => ({
  getConfig: vi.fn(async () => ({})),
  saveConfig: vi.fn(async () => undefined),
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
      props: { open: Boolean, okText: String, okDisabled: Boolean },
      emits: ['ok', 'update:open'],
      setup:
        (props, { slots, emit }) =>
        () =>
          props.open
            ? h('modal', [
                ...(slots.default?.() ?? []),
                h('button', { onClick: () => emit('update:open', false) }, 'Cancel dialog'),
                h(
                  'button',
                  { disabled: props.okDisabled, onClick: () => emit('ok') },
                  'Confirm removal'
                ),
              ])
            : null,
    }),
  }
})

it('外部接管时卡片显示通过，版本由外部负责，实况只作为参考', async () => {
  const body: LocalRdpDetection = {
    externallyManaged: true,
    checks: [
      { key: 'wrapper', status: 'ok', detail: 'Windows 登记为由其他程序管理的 RDP Wrapper' },
      { key: 'listener', status: 'warning', detail: '未检测到 RDP-Tcp 监听' },
      { key: 'version', status: 'delegated', detail: '版本兼容性由原应用负责，AUTO-MAS 未检测。' },
    ],
    pendingRecovery: null,
  }
  const state: LocalRdpState = { supported: true, mode: 'local-rdp', busy: false, channels: [] }
  let detection = body
  const invoke = vi.fn(async (action: string) => (action === 'state' ? state : detection))
  vi.stubGlobal('window', { electronAPI: { localRdp: invoke } })
  const view = testView(defineComponent(() => () => h(LocalRdpSettings, { active: true })))
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: { localRdp: messages['zh-CN'] } } },
    })
  )
  view.stub({
    'a-segmented': 'segmented',
    'a-select': 'select',
    'a-button': 'button',
    'a-tag': 'tag',
  })
  view.app.component(
    'AAlert',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('alert', [...(slots.default?.() ?? []), ...(slots.description?.() ?? [])])
    )
  )
  view.app.component(
    'AList',
    defineComponent({
      props: {
        dataSource: { type: Array as PropType<LocalRdpDetection['checks']>, required: true },
      },
      setup:
        (props, { slots }) =>
        () =>
          h(
            'list',
            props.dataSource.flatMap(item => slots.renderItem?.({ item }) ?? [])
          ),
    })
  )
  view.app.component(
    'AListItem',
    defineComponent(
      (_, { slots }) =>
        () =>
          h('item', [...(slots.default?.() ?? []), ...(slots.actions?.() ?? [])])
    )
  )
  view.mount()
  try {
    const row = (detail: string) =>
      view.all().find(el => el.tag === 'item' && view.text(el).includes(detail))
    await vi.waitFor(() => expect(row(body.checks[0].detail)).toBeDefined())
    const listener = row(body.checks[1].detail)
    const version = row(body.checks[2].detail)
    expect(listener).toBeDefined()
    expect(version).toBeDefined()
    expect(view.text(row(body.checks[0].detail))).toContain('通过（由其他应用接管）')
    expect(view.text(listener)).toContain('仅供参考')
    expect(view.text(version)).toContain('由外部负责')
    expect(view.find('tag', '需核对')).toBeUndefined()
    expect(view.find('button', '启用 RDP')?.props.disabled).toBe(true)
    expect(view.find('button', '继续恢复')).toBeUndefined()
    expect(view.find('button', '还原 RDP')).toBeUndefined()
    expect(invoke).not.toHaveBeenCalledWith('recover', expect.anything())

    detection = {
      ...body,
      externallyManaged: false,
      checks: [{ key: 'wrapper', status: 'warning', detail: '无法确认 RDP 组件归属' }],
    }
    await fire(view.find('button', '重新检测')!, 'onClick')
    expect(view.find('tag', '需核对')).toBeDefined()
    expect(view.find('tag', '通过（由其他应用接管）')).toBeUndefined()
    expect(view.find('button', '还原 RDP')).toBeUndefined()
    expect(view.text()).not.toContain('RDP 设置恢复')
    expect(invoke.mock.calls.filter(([action]) => action === 'detect')).toHaveLength(2)
    expect(invoke).not.toHaveBeenCalledWith('unlock')

    const pending = {
      state: 'recovery_required',
      transactionId: '12345678-0123-4567-89ab-123456789abc',
      steps: {},
    } as const
    detection = { ...body, recoveryOwnership: 'external', pendingRecovery: pending }
    await fire(view.find('button', '重新检测')!, 'onClick')
    expect(view.text()).toContain('RDP 由其他软件接管，AUTO-MAS 无法替它还原。')
    expect(view.find('button', '还原 RDP')).toBeUndefined()
    expect(view.find('button', '继续恢复')).toBeUndefined()

    detection = {
      checks: [],
      externallyManaged: false,
      recoveryOwnership: 'windows',
      pendingRecovery: pending,
    }
    await fire(view.find('button', '重新检测')!, 'onClick')
    expect(view.find('button', '继续恢复')?.props.disabled).toBe(false)
    expect(invoke).not.toHaveBeenCalledWith('recover', expect.anything())
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it.each(['ordinary', 'cancel', 'removed', 'pending', 'foreign'] as const)(
  'uses the original second confirmation and removal path (%s)',
  async outcome => {
    const state: LocalRdpState = { supported: true, mode: 'local-rdp', busy: false, channels: [] }
    const detection: LocalRdpDetection = {
      checks: [],
      recoveryOwnership: outcome === 'foreign' ? 'external' : 'auto-mas',
      deployedTransactionId: 'owned-test',
    }
    const invoke = vi.fn(async (action: string) => {
      if (action === 'state') return state
      if (action === 'detect') return detection
      if (action === 'uninstall')
        return {
          state: outcome === 'pending' ? 'recovery_required' : 'rolled_back',
          detection: { checks: [], recoveryOwnership: 'windows' },
        }
      throw new Error('unexpected action ' + action)
    })
    vi.stubGlobal('window', { electronAPI: { localRdp: invoke } })
    const pane = ref<InstanceType<typeof LocalRdpSettings>>()
    const view = testView(
      defineComponent(() => () => h(LocalRdpSettings, { active: true, ref: pane }))
    )
    view.app.use(
      createI18n({
        legacy: false,
        locale: 'zh-CN',
        messages: { 'zh-CN': { bootstrap: { localRdp: messages['zh-CN'] } } },
      })
    )
    view.stub({
      'a-select': 'select',
      'a-button': 'button',
      'a-alert': 'alert',
      'a-tag': 'tag',
      'a-list': 'list',
    })
    view.mount()
    try {
      await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith('detect'))
      if (outcome === 'foreign') {
        expect(await pane.value!.openSwitchUninstall()).toBe(false)
        expect(view.find('modal')).toBeUndefined()
        expect(invoke).not.toHaveBeenCalledWith('uninstall')
        return
      }
      await vi.waitFor(() => expect(pane.value?.canUninstall).toBe(true))
      let result: Promise<boolean> | undefined
      if (outcome === 'ordinary') await fire(view.find('button', '卸载 RDP')!, 'onClick')
      else result = pane.value!.openSwitchUninstall()
      await vi.waitFor(() => expect(view.find('modal')).toBeDefined())
      expect(view.text()).toContain(messages['zh-CN'].uninstallConfirm)
      expect(view.text().includes(messages['zh-CN'].switchNotice)).toBe(outcome !== 'ordinary')
      expect(invoke).not.toHaveBeenCalledWith('uninstall')
      if (outcome === 'cancel') {
        await fire(view.find('button', 'Cancel dialog')!, 'onClick')
        expect(await result).toBe(false)
        expect(invoke).not.toHaveBeenCalledWith('uninstall')
      } else {
        await fire(view.find('button', 'Confirm removal')!, 'onClick')
        await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith('uninstall'))
        expect(invoke.mock.calls.filter(([a]) => a === 'uninstall')).toHaveLength(1)
        if (result) expect(await result).toBe(outcome === 'removed')
      }
      expect(invoke).not.toHaveBeenCalledWith('unlock')
    } finally {
      view.app.unmount()
      vi.unstubAllGlobals()
    }
  }
)
