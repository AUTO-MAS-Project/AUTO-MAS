// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../electron/services/localRdpMessages.json'
import desktopMessages from '../../../electron/services/desktopSessionMessages.json'
import type { LocalRdpDetection, LocalRdpState } from '../../../electron/services/localRdpProtocol'
import { fire, testView } from '../../../tests/vueRenderer'
import LocalRdpSettings from './LocalRdpSettings.vue'

const mocks = vi.hoisted(() => ({
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  getConfig: vi.fn(async () => ({}) as { localRdpResolution?: '1080p' | '1440p' | 'primary' }),
  saveConfig: vi.fn(async () => undefined),
}))

vi.mock('ant-design-vue', () => ({ message: mocks.message }))
vi.mock('@/composables/useTaskOptions', () => ({
  fetchTaskTargets: async () => [
    { value: 'selected-script', label: '托管 · Test', kind: 'script' },
  ],
}))
vi.mock('@/utils/config', () => ({
  getConfig: mocks.getConfig,
  saveConfig: mocks.saveConfig,
}))
vi.mock('@/components/ui', () => {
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

function mountSettings(invoke: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('window', { electronAPI: { localRdp: invoke } })
  const view = testView(defineComponent(() => () => h(LocalRdpSettings, { active: true })))
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: {
        'zh-CN': {
          bootstrap: { localRdp: messages['zh-CN'], desktopSession: desktopMessages['zh-CN'] },
        },
      },
    })
  )
  view.stub({
    'a-segmented': 'segmented',
    'a-select': 'select',
    'a-button': 'button',
    'a-tag': 'tag',
    'a-alert': 'alert',
    'a-textarea': 'textarea',
  })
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
  return view
}

it('连接分辨率可选并随连接发送，连接后提供画面与仅断开预览按钮', async () => {
  mocks.getConfig.mockResolvedValue({ localRdpResolution: '1440p' })
  mocks.saveConfig.mockClear()
  let state: LocalRdpState = {
    supported: true,
    mode: 'local-rdp',
    busy: false,
    channels: [{ id: 'one', username: 'Test', sid: 'S-1-5-21', phase: 'idle' }],
  }
  const detection: LocalRdpDetection = {
    checks: [{ key: 'wrapper', status: 'ok', detail: '随包 RDP Wrapper 已部署' }],
    recoveryOwnership: 'auto-mas',
    deployedTransactionId: '12345678-1234-1234-1234-123456789abc',
  }
  const invoke = vi.fn(async (action: string, payload?: unknown) => {
    if (action === 'state') return state
    if (action === 'detect') return detection
    if (action === 'connect') {
      expect(payload).toEqual({ id: 'one', resolution: 'primary' })
      state = {
        ...state,
        channels: [
          {
            ...state.channels[0],
            phase: 'connected',
            controlMode: 'manual',
            previewState: 'attached',
          },
        ],
      }
      return state
    }
    if (action === 'show') {
      expect(payload).toEqual({ id: 'one' })
      return state
    }
    if (action === 'disconnect') {
      expect(payload).toEqual({ id: 'one' })
      state = {
        ...state,
        channels: [
          { ...state.channels[0], phase: 'idle', controlMode: undefined, previewState: 'none' },
        ],
      }
      return state
    }
    throw new Error(`unexpected ${action}`)
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('select')?.props.value).toBe('1440p'))
    await vi.waitFor(() => expect(view.find('button', '连接')).toBeDefined())
    const select = view.all().find(el => el.props['aria-label'] === '连接分辨率')!
    expect(select).toBeDefined()
    await fire(select, 'onChange', 'primary')
    expect(mocks.saveConfig).toHaveBeenCalledWith({ localRdpResolution: 'primary' })

    await fire(view.find('button', '连接')!, 'onClick')
    await vi.waitFor(() => expect(view.find('button', '仅断开预览')).toBeDefined())
    const labels = view
      .all()
      .filter(el => el.tag === 'button')
      .map(el => view.text(el).trim())
    expect(labels.indexOf('画面')).toBeGreaterThanOrEqual(0)
    expect(labels.indexOf('画面')).toBeLessThan(labels.indexOf('仅断开预览'))

    await fire(view.find('button', '画面')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('show', { id: 'one' })
    await fire(view.find('button', '仅断开预览')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('disconnect', { id: 'one' })
    await vi.waitFor(() => expect(view.find('button', '连接')).toBeDefined())
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('随包 RDP 已部署时显示卸载按钮，确认后卸载并恢复解锁入口', async () => {
  mocks.getConfig.mockResolvedValue({})
  mocks.message.success.mockClear()
  const transactionId = '12345678-1234-1234-1234-123456789abc'
  const state: LocalRdpState = { supported: true, mode: 'local-rdp', busy: false, channels: [] }
  let detection: LocalRdpDetection = {
    checks: [{ key: 'wrapper', status: 'ok', detail: '随包 RDP Wrapper 已部署' }],
    recoveryOwnership: 'auto-mas',
    deployedTransactionId: transactionId,
  }
  const restored: LocalRdpDetection = {
    checks: [{ key: 'wrapper', status: 'warning', detail: '未检测到已登记的 RDP Wrapper' }],
    recoveryOwnership: 'windows',
    deployedTransactionId: null,
  }
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state') return state
    if (action === 'detect') return detection
    if (action === 'uninstall') {
      detection = restored
      return { state: 'rolled_back', transactionId, detection }
    }
    throw new Error(`unexpected ${action}`)
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('button', '卸载 RDP')?.props.disabled).toBe(false))
    const uninstall = view.find('button', '卸载 RDP')!
    expect(view.find('button', '启用 RDP')?.props.disabled).toBe(true)

    await fire(uninstall, 'onClick')
    const modalButtons = view
      .all()
      .filter(el => el.tag === 'button' && view.text(el).trim() === '卸载 RDP')
    expect(modalButtons).toHaveLength(2)
    await fire(modalButtons[1], 'onClick')
    await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith('uninstall'))
    await vi.waitFor(() =>
      expect(mocks.message.success).toHaveBeenCalledWith('RDP 已卸载并还原系统设置。')
    )
    expect(view.find('modal')).toBeUndefined()
    expect(view.find('button', '卸载 RDP')?.props.disabled).toBe(true)
    expect(view.find('button', '启用 RDP')?.props.disabled).toBe(false)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('不连接预览，用户确认后才将所选任务一次性发到该通道', async () => {
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state')
      return {
        supported: true,
        mode: 'local-rdp',
        busy: false,
        channels: [{ id: 'channel', username: 'Test', phase: 'idle' }],
      }
    if (action === 'detect') return { checks: [] }
    if (action === 'startTask') return { taskId: 'accepted' }
    throw new Error('unexpected')
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('button', '启动一次')?.props.disabled).toBe(false))
    await fire(view.find('button', '启动一次')!, 'onClick')
    const select = () => view.all().find(el => el.props['aria-label'] === '选择队列或托管任务')
    await vi.waitFor(() => expect(select()?.props.options).toHaveLength(1))
    await fire(select()!, 'onUpdate:value', 'selected-script')
    expect(invoke).not.toHaveBeenCalledWith('startTask', expect.anything())
    const confirm = view.all(view.find('modal')).find(el => el.tag === 'button')!
    await fire(confirm, 'onClick')
    expect(invoke).toHaveBeenCalledWith('startTask', { id: 'channel', target: 'selected-script' })
    expect(invoke).not.toHaveBeenCalledWith('connect', expect.anything())
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('后台会话打开画面后才提供切换接管与断开预览', async () => {
  const state: LocalRdpState = {
    supported: true,
    mode: 'local-rdp',
    busy: true,
    channels: [
      {
        id: 'channel',
        username: 'Test',
        sid: 'S-1-5-21',
        phase: 'connected',
        controlMode: 'mas',
        previewState: 'none',
      },
    ],
  }
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state') return state
    if (action === 'detect') return { checks: [] }
    if (action === 'show')
      return {
        ...state,
        channels: [{ ...state.channels[0], previewState: 'attached' }],
      }
    throw new Error('unexpected')
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('button', '画面')?.props.disabled).toBe(false))
    expect(view.text()).toContain('切换接管方式前，请先打开画面。')
    expect(view.find('button', '切换到手动管理')).toBeUndefined()
    expect(view.find('button', '仅断开预览')).toBeUndefined()
    await fire(view.find('button', '画面')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('show', { id: 'channel' })
    expect(view.find('button', '切换到手动管理')?.props.disabled).toBe(false)
    expect(view.find('button', '仅断开预览')?.props.disabled).toBe(false)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('会话收尾未确认时不提供无效的连接或断开入口', async () => {
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state')
      return {
        supported: true,
        mode: 'local-rdp',
        busy: true,
        channels: [
          { id: 'channel', username: 'Test', phase: 'disconnecting', previewState: 'none' },
        ],
      }
    if (action === 'detect') return { checks: [] }
    throw new Error('unexpected')
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() =>
      expect(view.text()).toContain('正在等待确认通道已安全断开，暂不能操作。')
    )
    for (const label of ['画面', '连接', '仅断开预览', '切换到手动管理']) {
      expect(view.find('button', label)).toBeUndefined()
    }
    expect(view.find('button', '启动一次')?.props.disabled).toBe(true)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('列表与现有账户选项均隐藏内置身份，不依据名称、禁用状态或当前登录隐藏普通账户', async () => {
  const accounts = [
    {
      username: 'RenamedAdmin',
      sid: 'S-1-5-21-5-500',
      builtIn: true,
      usable: false,
      enabled: true,
      current: false,
    },
    {
      username: 'defaultuser0',
      sid: 'S-1-5-21-5-1001',
      builtIn: false,
      usable: false,
      enabled: false,
      current: false,
    },
    {
      username: 'Primary',
      sid: 'S-1-5-21-5-1002',
      builtIn: false,
      usable: false,
      enabled: true,
      current: true,
    },
    {
      username: 'Ordinary',
      sid: 'S-1-5-21-5-1003',
      builtIn: false,
      usable: true,
      enabled: true,
      current: false,
    },
  ]
  const invoke = vi.fn(async (action: string) =>
    action === 'state'
      ? { supported: true, mode: 'local-rdp', busy: false, channels: [] }
      : action === 'scan'
        ? { accounts }
        : { checks: [] }
  )
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('button', '扫描本机账户')?.props.disabled).toBe(false))
    await fire(view.find('button', '扫描本机账户')!, 'onClick')
    await vi.waitFor(() => expect(view.text()).toContain('Ordinary'))
    expect(view.text()).not.toContain('RenamedAdmin')
    expect(view.text()).toContain('defaultuser0')
    expect(view.text()).toContain('Primary')
    await fire(view.find('button', '添加通道用户')!, 'onClick')
    await vi.waitFor(() => expect(view.find('modal')).toBeDefined())
    const options = view.all().find(el => el.tag === 'select' && el.props.placeholder)
      ?.props.options
    expect(options).toEqual(
      accounts
        .slice(1)
        .map(user => expect.objectContaining({ value: user.sid, disabled: !user.usable }))
    )
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
