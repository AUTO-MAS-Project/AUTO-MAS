// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../../electron/services/localRdpMessages.json'
import desktopMessages from '../../../../electron/services/desktopSessionMessages.json'
import type {
  LocalRdpAccount,
  LocalRdpDetection,
  LocalRdpState,
} from '../../../../electron/services/localRdpProtocol'
import { fire, testView } from '../../../../tests/vueRenderer'
import LocalRdpSettings from './LocalRdpSettings.vue'

const mocks = vi.hoisted(() => ({
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  getConfig: vi.fn(async () => ({}) as { localRdpResolution?: '1080p' | '1440p' | 'primary' }),
  saveConfig: vi.fn(async () => undefined),
}))

vi.mock('ant-design-vue', () => ({ message: mocks.message }))
vi.mock('@/core/tasks/useTaskOptions', () => ({
  fetchTaskTargets: async () => [
    { value: 'selected-script', label: '托管 · Test', kind: 'script' },
  ],
}))
vi.mock('@/core/config/config', () => ({
  getConfig: mocks.getConfig,
  saveConfig: mocks.saveConfig,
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
      footer: String,
    },
    emits: ['ok', 'cancel'],
    setup(props, { slots, emit }) {
      return () =>
        props.open
          ? h('modal', [
              h('modal-header', slots.header?.()),
              h('modal-body', slots.default?.()),
              props.footer === 'custom'
                ? h('modal-footer', slots.footer?.())
                : h(
                    'button',
                    {
                      disabled: props.okDisabled,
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
    'a-form': 'form',
    'a-form-item': 'field',
    'a-input': 'input',
    'a-input-password': 'password',
    'a-checkbox': 'checkbox',
    'a-space': 'space',
    'a-typography-text': 'text',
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

it('只隐藏明确的沙箱账号和内置账号，普通账号照常出现在列表与下拉框', async () => {
  const row = (username: string, overrides: Partial<LocalRdpAccount> = {}): LocalRdpAccount => ({
    username,
    sid: username,
    enabled: true,
    builtIn: false,
    current: false,
    usable: true,
    rdpAllowed: false,
    ...overrides,
  })
  const accounts = [
    row('CodexSandboxOffline'),
    row('cOdExSaNdBoXoNliNe', { rdpAllowed: true }),
    row('GuestBuiltIn', { builtIn: true }),
    row('CodexSandboxOnlineLab'),
    row('TeamSandboxOffline'),
    row('OrdinaryNoRdp'),
    row('OrdinaryDisabled', { enabled: false, usable: false }),
  ]
  const invoke = vi.fn(async (action: string) => {
    if (action === 'scan') return { accounts }
    if (action === 'detect') return { checks: [] }
    return { supported: true, mode: 'local-rdp', busy: false, channels: [] }
  })
  const view = mountSettings(invoke)
  try {
    const add = () => view.find('button', messages['zh-CN'].addAccount)!
    await vi.waitFor(() => expect(add()?.props.disabled).toBe(false))
    await fire(add(), 'onClick')
    await vi.waitFor(() => expect(view.find('modal')).toBeDefined())
    const names = accounts.slice(3).map(account => account.username)
    const listRows = view.all().filter(element => element.tag === 'item')
    expect(listRows).toHaveLength(names.length)
    for (const name of names) expect(listRows.some(row => view.text(row).includes(name))).toBe(true)
    const selector = view.all(view.find('modal')!).find(node => node.tag === 'select')
    const options = selector?.props.options as { value: string; disabled: boolean }[]
    expect(options.map(option => option.value)).toEqual(names)
    expect(options.at(-1)?.disabled).toBe(true)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it.each(['existing', 'create'])(
  '添加通道用户不显示授权选项并固定申请远程桌面登录权限（%s）',
  async kind => {
    const state = { supported: true, mode: 'local-rdp', busy: false, channels: [] }
    const invoke = vi.fn(async (action: string, _payload?: unknown) => {
      if (action === 'scan')
        return { accounts: [{ sid: 'one', username: 'Test', usable: true, rdpAllowed: true }] }
      if (action === 'detect') return { checks: [] }
      return state
    })
    const view = mountSettings(invoke)
    try {
      const add = () => view.find('button', messages['zh-CN'].addAccount)!
      await vi.waitFor(() => expect(add()?.props.disabled).toBe(false))
      await fire(add(), 'onClick')
      await vi.waitFor(() => expect(view.find('password')).toBeDefined())
      if (kind === 'create') {
        await fire(view.find('segmented')!, 'onChange', 'create')
        await fire(view.find('input')!, 'onUpdate:value', 'Test')
      } else {
        await fire(
          view.all(view.find('modal')!).find(node => node.tag === 'select')!,
          'onChange',
          'one'
        )
      }
      expect(view.find('checkbox')).toBeUndefined()
      const submit = () => view.all(view.find('modal')!).find(node => node.tag === 'button')!
      expect(submit().props.disabled).toBe(true)
      await fire(submit(), 'onClick')
      expect(invoke).not.toHaveBeenCalledWith('add', expect.anything())
      await fire(view.find('password')!, 'onUpdate:value', 'fixture')
      expect(submit().props.disabled).toBe(false)
      await fire(submit(), 'onClick')
      if (kind === 'create') {
        await vi.waitFor(() => expect(view.text()).toContain(messages['zh-CN'].adminWarningMessage))
        expect(invoke).not.toHaveBeenCalledWith('add', expect.anything())
        const grantBtn = view.find('button', messages['zh-CN'].grantAdminAndAdd)!
        await fire(grantBtn, 'onClick')
        expect(invoke).toHaveBeenCalledWith(
          'add',
          expect.objectContaining({ grantAccess: true, grantAdmin: true, create: true })
        )
      } else {
        expect(invoke).toHaveBeenCalledWith(
          'add',
          expect.objectContaining({ grantAccess: true, grantAdmin: false, create: false })
        )
      }
    } finally {
      view.app.unmount()
      vi.unstubAllGlobals()
    }
  }
)

it('连接分辨率可选并随连接发送，连接后提供画面与注销通道按钮', async () => {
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
    if (action === 'logoff') {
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
    await vi.waitFor(() => expect(view.find('button', '画面')).toBeDefined())
    const labels = view
      .all()
      .filter(el => el.tag === 'button')
      .map(el => view.text(el).trim())
    expect(labels.indexOf('画面')).toBeGreaterThanOrEqual(0)
    expect(labels.indexOf('注销通道')).toBeGreaterThan(labels.indexOf('画面'))
    expect(labels).not.toContain('关闭预览')
    expect(labels).not.toContain('运行任务')

    await fire(view.find('button', '画面')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('show', { id: 'one' })
    await fire(view.find('button', '注销通道')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('logoff', { id: 'one' })
    expect(invoke).not.toHaveBeenCalledWith('disconnect', { id: 'one' })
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
    await vi.waitFor(() => expect(view.find('button', '运行任务')?.props.disabled).toBe(false))
    await fire(view.find('button', '运行任务')!, 'onClick')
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
    expect(view.find('button', '关闭预览')).toBeUndefined()
    await fire(view.find('button', '画面')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('show', { id: 'channel' })
    expect(view.find('button', '切换到手动管理')).toBeUndefined()
    expect(view.find('button', '关闭预览')).toBeUndefined()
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
      expect(view.text()).toContain('正在等待确认通道已安全注销，暂不能操作。')
    )
    for (const label of ['画面', '连接', '关闭预览', '切换到手动管理']) {
      expect(view.find('button', label)).toBeUndefined()
    }
    expect(view.find('button', '运行任务')?.props.disabled).toBe(true)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('显式注销失败后仅开放注销通道重试入口', async () => {
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state')
      return {
        supported: true,
        mode: 'local-rdp',
        busy: true,
        channels: [
          {
            id: 'channel',
            username: 'Test',
            phase: 'disconnecting',
            previewState: 'none',
            canRetryLogoff: true,
          },
        ],
      }
    if (action === 'detect') return { checks: [] }
    if (action === 'logoff')
      return { supported: true, mode: 'local-rdp', busy: false, channels: [] }
    throw new Error('unexpected')
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('button', '注销通道')).toBeDefined())
    for (const label of ['画面', '连接', '关闭预览', '切换到手动管理']) {
      expect(view.find('button', label)).toBeUndefined()
    }
    expect(view.find('button', '运行任务')?.props.disabled).toBe(true)
    const logoff = view.find('button', '注销通道')!
    expect(logoff.props.disabled).toBe(false)
    await fire(logoff, 'onClick')
    expect(invoke).toHaveBeenCalledWith('logoff', { id: 'channel' })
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

it('需重启时保留卸载入口，复查失败不反复要求重启，复查通过后清除提示', async () => {
  const state = { supported: true, mode: 'local-rdp', channels: [], busy: false }
  let detection: LocalRdpDetection = {
    checks: [{ key: 'wrapper', status: 'warning', detail: '未部署' }],
  }
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state') return state
    if (action === 'detect') return detection
    if (action === 'unlock') {
      detection = {
        checks: [],
        rebootStatus: 'pending_reboot',
        recoveryOwnership: 'auto-mas',
        deployedTransactionId: '12345678-1234-1234-1234-123456789abc',
      }
      return { state: 'pending_reboot', detection }
    }
    throw new Error(action)
  })
  const view = mountSettings(invoke)
  const alerts = () =>
    view
      .all()
      .filter(n => n.tag === 'alert')
      .map(n => n.props.message)
  try {
    await vi.waitFor(() => expect(view.find('button', '启用 RDP')?.props.disabled).toBe(false))
    await fire(view.find('button', '启用 RDP')!, 'onClick')
    await fire(
      view.all(view.find('modal')!).find(n => n.tag === 'button')!,
      'onClick'
    )
    await vi.waitFor(() => expect(alerts()).toContain(messages['zh-CN'].restartRequired))
    expect(view.find('button', '卸载 RDP')?.props.disabled).toBe(false)
    detection = { ...detection, rebootStatus: 'reboot_recheck_failed' }
    await fire(view.find('button', '重新检测')!, 'onClick')
    await vi.waitFor(() => expect(alerts()).toContain(messages['zh-CN'].restartFailed))
    detection = { ...detection, rebootStatus: undefined }
    await fire(view.find('button', '重新检测')!, 'onClick')
    await vi.waitFor(() => expect(alerts()).not.toContain(messages['zh-CN'].restartFailed))
    expect(alerts()).not.toContain(messages['zh-CN'].restartRequired)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('绑定非管理员账户时弹出三个选项：取消、无管理员权限添加（不推荐）、授予管理员权限并添加', async () => {
  const invoke = vi.fn(async (action: string, _payload?: unknown) => {
    if (action === 'scan')
      return {
        accounts: [
          { sid: 'std', username: 'StdUser', usable: true, rdpAllowed: true, isAdmin: false },
        ],
      }
    if (action === 'detect') return { checks: [] }
    return { supported: true, mode: 'local-rdp', busy: false, channels: [] }
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() =>
      expect(view.find('button', messages['zh-CN'].addAccount)?.props.disabled).toBe(false)
    )
    await fire(view.find('button', messages['zh-CN'].addAccount)!, 'onClick')
    await vi.waitFor(() => expect(view.find('password')).toBeDefined())
    await fire(view.find('password')!, 'onUpdate:value', 'pw')
    const submitBtn = view.all(view.find('modal')!).find(node => node.tag === 'button')!
    await fire(submitBtn, 'onClick')

    await vi.waitFor(() => expect(view.text()).toContain(messages['zh-CN'].adminWarningMessage))
    expect(view.find('button', messages['zh-CN'].cancel)).toBeDefined()
    expect(view.find('button', messages['zh-CN'].addWithoutAdmin)).toBeDefined()
    expect(view.find('button', messages['zh-CN'].grantAdminAndAdd)).toBeDefined()

    // 取消：不发起 add，保持主弹窗打开
    await fire(view.find('button', messages['zh-CN'].cancel)!, 'onClick')
    expect(invoke).not.toHaveBeenCalledWith('add', expect.anything())
    expect(view.find('modal')).toBeDefined()

    // 无管理员权限添加（不推荐）
    await fire(submitBtn, 'onClick')
    await vi.waitFor(() =>
      expect(view.find('button', messages['zh-CN'].addWithoutAdmin)).toBeDefined()
    )
    await fire(view.find('button', messages['zh-CN'].addWithoutAdmin)!, 'onClick')
    await vi.waitFor(() =>
      expect(invoke).toHaveBeenCalledWith(
        'add',
        expect.objectContaining({ username: 'StdUser', grantAccess: true, grantAdmin: false })
      )
    )
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('未确认的隐藏画面在设置里提供只针对原请求的重试，不显示临时执行或注销', async () => {
  const row = {
    id: 'one',
    username: 'Test',
    sid: 'fixture',
    phase: 'connected' as const,
    activeTasks: true,
  }
  const state: LocalRdpState = {
    supported: true,
    mode: 'local-rdp',
    busy: true,
    channels: [{ ...row, previewState: 'unconfirmed', retryRequestId: 'exact-id' }],
  }
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state') return state
    if (action === 'detect') return { checks: [] }
    if (action === 'retryDetach') return { ...state, channels: [{ ...row, previewState: 'none' }] }
    throw new Error('unexpected')
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.text()).toContain('预览关闭未确认'))
    expect(view.find('button', '运行任务')).toBeUndefined()
    expect(view.find('button', '注销')).toBeUndefined()
    const retry = view.find('button', '重试关闭预览')!
    expect(retry.props.disabled).toBe(false)
    await fire(retry, 'onClick')
    expect(invoke).toHaveBeenCalledWith('retryDetach', { id: 'one', requestId: 'exact-id' })
    await vi.waitFor(() => expect(view.find('button', '重试关闭预览')).toBeUndefined())
    expect(invoke).not.toHaveBeenCalledWith('logoff', expect.anything())
    expect(invoke).not.toHaveBeenCalledWith('connect', expect.anything())
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('安装完成时若旧检测尚未返回，随后复检并显示新组件的检测结果', async () => {
  let finish!: (value: LocalRdpDetection) => void
  const pending = new Promise<LocalRdpDetection>(resolve => {
    finish = resolve
  })
  const ready = {
    status: 'ready',
    requiredVersion: 'v0.1.0',
    installedVersion: 'v0.1.0',
    filesReady: true,
    localRdpReady: true,
    rdpWrapperReady: true,
    devLocked: false,
    downloading: false,
  }
  const detect = vi
    .fn()
    .mockResolvedValue({
      checks: [{ key: 'version', status: 'ok', detail: '新组件已覆盖当前版本' }],
    })
    .mockReturnValueOnce(pending)
  const invoke = vi.fn(async (action: string) => {
    if (action === 'state') return { supported: true, mode: 'local-rdp', busy: false, channels: [] }
    if (action === 'detect') return detect()
    if (action === 'componentStatus' || action === 'downloadComponent') return ready
    throw new Error(action)
  })
  const view = mountSettings(invoke)
  try {
    await vi.waitFor(() => expect(view.find('button', '重新下载')?.props.disabled).toBe(false))
    await fire(view.find('button', '重新下载')!, 'onClick')
    expect(invoke).toHaveBeenCalledWith('downloadComponent')
    expect(detect).toHaveBeenCalledTimes(1)
    finish({ checks: [{ key: 'version', status: 'warning', detail: '旧组件未覆盖当前版本' }] })
    await vi.waitFor(() => expect(view.text()).toContain('新组件已覆盖当前版本'))
    expect(detect).toHaveBeenCalledTimes(2)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
