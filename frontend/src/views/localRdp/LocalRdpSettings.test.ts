// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, type PropType } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../electron/services/localRdpMessages.json'
import type { LocalRdpDetection, LocalRdpState } from '../../../electron/services/localRdpProtocol'
import { fire, testView } from '../../../tests/vueRenderer'
import LocalRdpSettings from './LocalRdpSettings.vue'

vi.mock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
vi.mock('@/utils/config', () => ({
  getConfig: vi.fn(async () => ({})),
  saveConfig: vi.fn(async () => undefined),
}))
vi.mock('@/components/ui', () => {
  const slot = defineComponent(
    (_, { slots }) =>
      () =>
        h('section', slots.default?.())
  )
  return { SectionCard: slot, SettingRow: slot, AppModal: { render: () => null } }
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
    const restore = view.find('button', '还原 RDP')!
    expect(restore.props.disabled).toBe(true)
    expect(view.text()).toContain('RDP 由其他软件接管，AUTO-MAS 无法替它还原。')
    await fire(restore, 'onClick')
    expect(invoke).not.toHaveBeenCalledWith('recover', expect.anything())

    detection = {
      ...body,
      externallyManaged: false,
      checks: [{ key: 'wrapper', status: 'warning', detail: '无法确认 RDP 组件归属' }],
    }
    await fire(view.find('button', '重新检测')!, 'onClick')
    expect(view.find('tag', '需核对')).toBeDefined()
    expect(view.find('tag', '通过（由其他应用接管）')).toBeUndefined()
    expect(view.find('button', '还原 RDP')?.props.disabled).toBe(true)
    expect(view.text()).toContain('没有可恢复的 AUTO-MAS 故障记录')
    expect(invoke.mock.calls.filter(([action]) => action === 'detect')).toHaveLength(2)
    expect(invoke).not.toHaveBeenCalledWith('unlock')

    const pending = {
      state: 'recovery_required',
      transactionId: '12345678-0123-4567-89ab-123456789abc',
      steps: {},
    } as const
    detection = { ...body, recoveryOwnership: 'external', pendingRecovery: pending }
    await fire(view.find('button', '重新检测')!, 'onClick')
    expect(view.find('button', '还原 RDP')?.props.disabled).toBe(true)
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
