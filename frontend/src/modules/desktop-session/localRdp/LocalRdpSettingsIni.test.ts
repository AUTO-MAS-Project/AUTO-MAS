// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../../electron/services/localRdpMessages.json'
import type {
  LocalRdpDetection,
  LocalRdpState,
} from '../../../../electron/services/localRdpProtocol'
import { fire, testView } from '../../../../tests/vueRenderer'
import LocalRdpSettings from './LocalRdpSettings.vue'

const notice = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('ant-design-vue', () => ({ message: notice }))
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
  const AppModal = defineComponent({
    props: {
      open: Boolean,
      title: String,
      okText: String,
      okDisabled: Boolean,
      submitting: Boolean,
    },
    emits: ['ok', 'cancel'],
    setup(props, { slots, emit }) {
      return () =>
        props.open
          ? h('modal', [
              h('modal-header', slots.header?.()),
              h('modal-body', slots.default?.()),
              h(
                'button',
                {
                  class: 'modal-ok',
                  onClick: () => {
                    if (!props.okDisabled && !props.submitting) emit('ok')
                  },
                },
                props.okText
              ),
            ])
          : null
    },
  })
  return { SectionCard: slot, SettingRow: slot, AppModal }
})

it('未覆盖当前版本时在添加通道用户旁提供获取 INI 弹窗并可粘贴保存', async () => {
  const state: LocalRdpState = { supported: true, mode: 'local-rdp', busy: false, channels: [] }
  let detection: LocalRdpDetection = {
    versionUncovered: true,
    checks: [
      { key: 'wrapper', status: 'warning', detail: '未检测到已登记的 RDP Wrapper' },
      { key: 'version', status: 'warning', detail: 'TermService 10.0.29639.1000 尚未被 INI 覆盖' },
    ],
  }
  const invoke = vi.fn(async (action: string, payload?: unknown) => {
    if (action === 'state') return state
    if (action === 'detect') return detection
    if (action === 'saveIni') {
      expect(payload).toEqual({ content: '[10.0.29639.1000]\nTest.X64=1\n' })
      detection = {
        versionUncovered: false,
        checks: [
          { key: 'wrapper', status: 'warning', detail: '未检测到已登记的 RDP Wrapper' },
          { key: 'version', status: 'ok', detail: 'TermService 10.0.29639.1000 已被 INI 覆盖' },
        ],
      }
      return detection
    }
    throw new Error(`unexpected ${action}`)
  })
  const openUrl = vi.fn(async () => ({ success: true }))
  vi.stubGlobal('window', { electronAPI: { localRdp: invoke, openUrl } })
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
    'a-textarea': 'textarea',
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
      props: { dataSource: { type: Array as unknown as () => unknown[], required: true } },
      setup:
        (props, { slots }) =>
        () =>
          h(
            'list',
            Array.isArray(props.dataSource)
              ? props.dataSource.flatMap(item => slots.renderItem?.({ item }) ?? [])
              : []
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
    await vi.waitFor(() => expect(view.find('button', '获取 INI')).toBeDefined())
    const toolbarLabels = view
      .all()
      .filter(el => el.tag === 'button')
      .map(el => view.text(el).trim())
    expect(toolbarLabels).toContain('添加通道用户')
    await fire(view.find('button', '获取 INI')!, 'onClick')
    const modal = view.find('modal')
    expect(modal).toBeDefined()
    const getIniButtons = view
      .all()
      .filter(el => el.tag === 'button' && view.text(el).trim() === '获取 INI')
    expect(getIniButtons).toHaveLength(2)
    await fire(getIniButtons[1], 'onClick')
    await vi.waitFor(() =>
      expect(openUrl).toHaveBeenCalledWith('https://github.com/stascorp/rdpwrap/issues')
    )

    const textarea = view.find('textarea')!
    expect(textarea.props.placeholder).toBe('粘贴包含当前版本节的 rdpwrap.ini 内容')
    await fire(textarea, 'onUpdate:value', '[10.0.29639.1000]\nTest.X64=1\n')
    const save = view.all().find(el => el.tag === 'button' && view.text(el).trim() === '保存 INI')!
    await fire(save, 'onClick')
    await vi.waitFor(() =>
      expect(invoke).toHaveBeenCalledWith('saveIni', {
        content: '[10.0.29639.1000]\nTest.X64=1\n',
      })
    )
    expect(notice.success).toHaveBeenCalledWith('自定义 INI 已保存，可重新启用 RDP。')
    expect(view.find('modal')).toBeUndefined()
    expect(view.find('button', '获取 INI')).toBeUndefined()
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('所填 INI 未覆盖当前版本时在弹窗内显示错误并保留输入', async () => {
  const state: LocalRdpState = { supported: true, mode: 'local-rdp', busy: false, channels: [] }
  const detection: LocalRdpDetection = {
    versionUncovered: true,
    checks: [
      { key: 'version', status: 'warning', detail: 'TermService 10.0.29639.1000 尚未被 INI 覆盖' },
    ],
  }
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state') return state
    if (action === 'detect') return detection
    if (action === 'saveIni') throw new Error('rdp_custom_ini_uncovered')
    throw new Error(`unexpected ${action}`)
  })
  vi.stubGlobal('window', { electronAPI: { localRdp: invoke, openUrl: vi.fn() } })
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
    'a-button': 'button',
    'a-tag': 'tag',
    'a-textarea': 'textarea',
  })
  view.app.component(
    'AAlert',
    defineComponent({
      props: { message: String },
      setup: props => () => h('alert', props.message),
    })
  )
  view.mount()
  try {
    await vi.waitFor(() => expect(view.find('button', '获取 INI')).toBeDefined())
    await fire(view.find('button', '获取 INI')!, 'onClick')
    const textarea = view.find('textarea')!
    await fire(textarea, 'onUpdate:value', '[10.0.11111.1]\nTest.X64=1\n')
    const save = view.all().find(el => el.tag === 'button' && view.text(el).trim() === '保存 INI')!
    await fire(save, 'onClick')
    await vi.waitFor(() => expect(view.find('alert')).toBeDefined())
    expect(view.text()).toContain('所填 INI 未覆盖当前 Windows 版本')
    expect(view.find('textarea')?.props.value).toBe('[10.0.11111.1]\nTest.X64=1\n')
    expect(view.find('modal')).toBeDefined()
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
