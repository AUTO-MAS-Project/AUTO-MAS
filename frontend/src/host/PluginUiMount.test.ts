// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, shallowRef, type Component, type PropType } from 'vue'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { OpenAPI, TriggerUiState } from '@/api'
import { useSaveQueue } from '@/composables/useSaveQueue'
import BasicInfoBlock from '@/components/blocks/BasicInfoBlock.vue'
import NotifyBlock from '@/components/blocks/NotifyBlock.vue'
import ScriptHooksBlock from '@/components/blocks/ScriptHooksBlock.vue'
import type {
  PluginPanelContext,
  PluginUiEditor,
  PluginUiTarget,
  WheelMount,
} from '@/host/usePluginUiRuntime'
import { deferred, fire, testView } from '../../tests/vueRenderer'
import { installPluginHostRuntime } from './installHostRuntime'
import { createCustomControl } from './pluginControls'
import PluginUiMount from './PluginUiMount.vue'

vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))

const socket = vi.hoisted(() => ({
  disconnected: vi.fn(),
  capabilities: vi.fn(),
  unsubscribe: vi.fn(),
}))
const runtimeLoader = vi.hoisted(() => ({
  load: vi.fn<(scriptUrl: string) => Promise<Component>>(),
  acquireStyles: vi.fn(() => vi.fn()),
}))

const analytics = vi.hoisted(() => {
  const finish = vi.fn()
  return {
    finish,
    beginAnalyticsOperation: vi.fn(() => ({ finish })),
  }
})
vi.mock('@/services/websocket/connection', () => ({
  connectionState: () => ({ value: 'open' }),
  onConnected: () => () => {},
  onDisconnected: socket.disconnected,
}))
vi.mock('@/services/websocket/subscriptions', () => ({
  subscribe: socket.capabilities,
  unsubscribe: socket.unsubscribe,
}))
vi.mock('@/host/hostRuntime', () => ({
  loadPluginPanelComponent: runtimeLoader.load,
  acquirePluginStyles: runtimeLoader.acquireStyles,
}))
// 宿主整块组件依赖 Electron，挂载探针只使用插件上下文。
vi.mock('@/components/blocks', () => ({}))
const confirm = vi.hoisted(() => vi.fn())
vi.mock('@/composables/useConfirm', () => ({ useConfirm: () => ({ confirm }) }))

vi.mock('@/utils/analytics', async importOriginal => ({
  ...(await importOriginal<typeof import('@/utils/analytics')>()),
  beginAnalyticsOperation: analytics.beginAnalyticsOperation,
}))

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

function createProbeComponent(
  onContext: (panel: PluginPanelContext) => void,
  beforeRender?: () => void
) {
  return defineComponent({
    name: 'ProbePanel',
    props: {
      panel: { type: Object as PropType<PluginPanelContext>, required: true },
    },
    setup(props) {
      onContext(props.panel)
      return () => {
        beforeRender?.()
        return h(
          'section',
          { 'data-probe': 'panel' },
          String(props.panel.values.value.Second?.Count ?? '')
        )
      }
    },
  })
}

function mountWheel(options?: {
  onLoad?: (scriptUrl: string) => Promise<Component>
  initialMount?: Partial<WheelMount>
  registerBeforeLeave?: PluginUiEditor['registerBeforeLeave']
  beforeRender?: () => void
}) {
  vi.stubGlobal('window', new EventTarget())
  socket.disconnected.mockReturnValue(() => {})
  let capturedPanel: PluginPanelContext | null = null
  const defaultComponent = createProbeComponent(panel => {
    capturedPanel = panel
  }, options?.beforeRender)
  runtimeLoader.load.mockImplementation(options?.onLoad ?? (async () => defaultComponent))

  const target = shallowRef<PluginUiTarget>({
    kind: 'plan',
    configUid: 'uid',
    planId: 'p',
    scriptId: null,
    userId: null,
  })
  const editor = shallowRef<PluginUiEditor>({
    locale: 'en-US',
    locked: false,
    busy: false,
    groups: [
      {
        name: 'Second',
        hints: [
          { field: 'Count', editable: true },
          { field: 'Password', editable: true, secret: true },
          { field: 'Masked', editable: true, masked: true },
          { field: 'Run', editable: true, component: 'button', state: TriggerUiState.IDLE },
        ],
      },
    ],
    values: { Second: { Count: 3, Hidden: 'hi', Password: 'secret', Masked: 'masked' } },
    configRevision: 0,
    registerBeforeLeave: options?.registerBeforeLeave,
    save: vi.fn().mockResolvedValue({ ok: true }),
    runAction: vi.fn().mockResolvedValue('success'),
    notify: vi.fn(),
  })
  const mount = shallowRef<WheelMount>({
    pageId: 'plan',
    artifacts: { web: { entry: 'plans/main.js', panelApi: 2, styles: ['plans/main.css'] } },
    entry: 'plans/main.js',
    styles: ['plans/main.css'],
    revision: 'rev',
    activationId: 'active',
    pluginName: 'demo15',
    ...options?.initialMount,
  })
  const refresh = vi.fn().mockResolvedValue(true)
  const view = testView(
    defineComponent(
      () => () =>
        h(
          PluginUiMount,
          { target: target.value, mount: mount.value, editor: editor.value, refresh },
          { fallback: () => h('div', { 'data-fallback': '1' }, 'fallback-ui') }
        )
    )
  )
  view.stub({ ASpin: 'div', AAlert: 'aside' })
  view.app.use(VueQueryPlugin, {
    queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  })
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'en-US',
      missingWarn: false,
      messages: {
        'en-US': {
          'plugins.demo15.panel.welcome': 'Hello, {name}',
          'plugins.demo15.panel.rotationDay': 'Day {number}',
          'plugins.demo15.plan.config.Stage.Relic.options.rare': 'Rare relic',
        },
      },
    })
  )
  view.mount()
  return {
    view,
    target,
    editor,
    mount,
    refresh,
    getPanel: () => capturedPanel,
  }
}

describe('PluginUiMount 原生 Vue 挂载', () => {
  it('面板事件只来自本次启用的所属插件和当前目标，切换与卸载均释放监听', async () => {
    const { view, target, getPanel } = mountWheel()
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const panel = getPanel()!
      const listen = vi.fn()
      socket.capabilities.mockReturnValueOnce('event-1')
      const off = panel.onEvent('progress', listen)
      const [key, deliver] = socket.capabilities.mock.calls.at(-1)!
      expect(key).toEqual({ id: 'Plugin', type: 'plugin.event' })
      const data = {
        pluginName: 'demo15',
        activationId: 'active',
        configUid: 'uid',
        event: 'progress',
        payload: { percent: 42 },
      }
      for (const change of [
        { pluginName: 'foreign' },
        { activationId: 'old' },
        { configUid: 'another' },
        { event: 'other' },
      ]) {
        deliver({ data: { ...data, ...change } })
      }
      expect(listen).not.toHaveBeenCalled()
      deliver({ data })
      deliver({ data: { ...data, configUid: null } })
      expect(listen).toHaveBeenCalledTimes(2)
      expect(listen).toHaveBeenCalledWith(data.payload)
      target.value = { ...target.value, configUid: 'next' }
      await vi.waitFor(() => expect(getPanel()).not.toBe(panel))
      expect(socket.unsubscribe).toHaveBeenCalledWith('event-1')
      deliver({ data })
      expect(listen).toHaveBeenCalledTimes(2)
      off()
      off()
      socket.capabilities.mockReturnValueOnce('event-2')
      getPanel()!.onEvent('other', listen)
    } finally {
      view.app.unmount()
    }
    expect(socket.unsubscribe).toHaveBeenCalledWith('event-2')
  })

  it('旧编辑器不提供离页守卫能力', async () => {
    const { view, getPanel } = mountWheel()
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      expect(getPanel()!.registerBeforeLeave).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  function leaveHooks() {
    const hooks = new Set<(deadline?: number, signal?: AbortSignal) => Promise<boolean>>()
    const registerBeforeLeave: NonNullable<PluginUiEditor['registerBeforeLeave']> = guard => {
      hooks.add(guard)
      return () => {
        hooks.delete(guard)
      }
    }
    return { hooks, registerBeforeLeave }
  }

  it('守卫可在卸载前请求，并随注销、重挂载、崩溃回退和卸载清理', async () => {
    const { hooks, registerBeforeLeave } = leaveHooks()
    const crash = shallowRef(false)
    const { view, getPanel, mount } = mountWheel({
      registerBeforeLeave,
      beforeRender: () => {
        if (crash.value) throw new Error('panel crashed')
      },
    })
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({}))
    vi.stubGlobal('fetch', fetch)
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const hostGuard = () => [...hooks][0]!
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const panel = getPanel()!
      const unregister = panel.registerBeforeLeave!(async () => {
        await panel.request('GET', '/probe')
        expect(fetch.mock.lastCall?.[1]?.signal?.aborted).toBe(false)
        return false
      })
      const nextGuard = vi.fn(() => true)
      panel.registerBeforeLeave!(nextGuard)
      await expect(hostGuard()()).resolves.toBe(false)
      expect(nextGuard).not.toHaveBeenCalled()
      unregister()
      unregister()
      await expect(hostGuard()()).resolves.toBe(true)
      expect(nextGuard).toHaveBeenCalledOnce()

      const hanging = vi.fn(() => deferred<boolean>().promise)
      panel.registerBeforeLeave!(hanging)
      const oldGuard = hostGuard()
      const pending = oldGuard()
      await vi.waitFor(() => expect(hanging).toHaveBeenCalledOnce())
      mount.value = { ...mount.value, revision: 'rev2' }
      // 重挂载终止旧守卫，不能将尚未收齐的编辑当作已就绪。
      await expect(pending).resolves.toBe(false)
      expect(hooks.has(oldGuard)).toBe(false)
      expect(fetch.mock.lastCall?.[1]?.signal?.aborted).toBe(true)
      await vi.waitFor(() => expect(getPanel()?.mount.revision).toBe('rev2'))
      await expect(hostGuard()()).resolves.toBe(true)
      expect(nextGuard).toHaveBeenCalledTimes(2)

      crash.value = true
      await nextTick()
      expect(view.text()).toContain('fallback-ui')
      expect(hooks.size).toBe(0)

      crash.value = false
      mount.value = { ...mount.value, revision: 'rev3' }
      await vi.waitFor(() => expect(getPanel()?.mount.revision).toBe('rev3'))
      expect(hooks.size).toBe(1)
    } finally {
      view.app.unmount()
      error.mockRestore()
    }
    expect(hooks.size).toBe(0)
  })

  it('单个守卫抛错、拒绝或超时均阻止离开，并清除定时器', async () => {
    const { hooks, registerBeforeLeave } = leaveHooks()
    const { view, getPanel, editor } = mountWheel({ registerBeforeLeave })
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      vi.useFakeTimers()
      const register = getPanel()!.registerBeforeLeave!
      const cancel = register(() => false)
      await expect([...hooks][0]!()).resolves.toBe(false)
      expect(editor.value.notify).not.toHaveBeenCalled()
      cancel()
      const offSync = register(() => {
        throw new Error('sync')
      })
      await expect([...hooks][0]!()).resolves.toBe(false)
      expect(editor.value.notify).toHaveBeenCalledWith('error', 'core.plugins.editorGuardFailed')
      offSync()
      const offAsync = register(() => Promise.reject(new Error('async')))
      await expect([...hooks][0]!()).resolves.toBe(false)
      offAsync()
      const hanging = vi.fn(() => deferred<boolean>().promise)
      register(hanging)
      const run = [...hooks][0]!()
      await vi.advanceTimersByTimeAsync(0)
      expect(hanging).toHaveBeenCalledOnce()
      expect(vi.getTimerCount()).toBe(1)
      await vi.advanceTimersByTimeAsync(9_999)
      expect(error).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(1)
      await expect(run).resolves.toBe(false)
      expect(error).toHaveBeenCalledTimes(3)
      expect(editor.value.notify).toHaveBeenCalledTimes(3)
      expect(editor.value.notify).toHaveBeenLastCalledWith(
        'error',
        'core.plugins.editorGuardTimeout'
      )
      expect(error).toHaveBeenLastCalledWith(
        expect.any(String),
        'demo15',
        'plan',
        expect.any(Error)
      )
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      view.app.unmount()
      vi.useRealTimers()
      error.mockRestore()
    }
  })

  it('子组件单独卸载通过作用域自动注销守卫，守卫内确认会拉起窗口并在超时后中止弹窗', async () => {
    const { hooks, registerBeforeLeave } = leaveHooks()
    const showChild = shallowRef(true)
    const parentGuard = vi.fn(() => true)
    const childGuard = vi.fn(() => false)
    const ChildSection = defineComponent({
      props: { panel: { type: Object as PropType<PluginPanelContext>, required: true } },
      setup(props) {
        props.panel.registerBeforeLeave!(childGuard)
        return () => h('div', { 'data-child': '1' }, 'child')
      },
    })
    let mountedPanel: PluginPanelContext | null = null
    const ParentPanel = defineComponent({
      props: { panel: { type: Object as PropType<PluginPanelContext>, required: true } },
      setup(props) {
        mountedPanel = props.panel
        props.panel.registerBeforeLeave!(parentGuard)
        return () =>
          showChild.value ? h(ChildSection, { panel: props.panel }) : h('div', 'parent')
      },
    })
    const { view } = mountWheel({
      registerBeforeLeave,
      onLoad: async () => ParentPanel,
    })
    const windowFocus = vi.fn().mockResolvedValue(undefined)
    Object.assign(window, { electronAPI: { windowFocus } })
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      await vi.waitFor(() => expect(mountedPanel).not.toBeNull())
      const runHostGuard = () => [...hooks][0]!()
      await expect(runHostGuard()).resolves.toBe(false)
      expect(parentGuard).toHaveBeenCalledOnce()
      expect(childGuard).toHaveBeenCalledOnce()

      showChild.value = false
      await nextTick()
      await expect(runHostGuard()).resolves.toBe(true)
      expect(parentGuard).toHaveBeenCalledTimes(2)
      expect(childGuard).toHaveBeenCalledOnce()

      vi.useFakeTimers()
      let confirmSignal: AbortSignal | undefined
      confirm.mockImplementationOnce(
        (options: { signal?: AbortSignal }) =>
          new Promise<boolean>(resolve => {
            confirmSignal = options.signal
            options.signal?.addEventListener('abort', () => resolve(false), { once: true })
          })
      )
      let staleConfirm!: PluginPanelContext['confirm']
      mountedPanel!.registerBeforeLeave!(async ({ confirm: confirmLeave }) => {
        staleConfirm = confirmLeave
        const result = await confirmLeave({ message: 'confirm leave' })
        return result.confirmed
      })
      const secondGuard = vi.fn(() => false)
      mountedPanel!.registerBeforeLeave!(secondGuard)
      const pending = runHostGuard()
      await vi.advanceTimersByTimeAsync(0)
      expect(windowFocus).toHaveBeenCalledOnce()
      expect(confirm).toHaveBeenCalledOnce()
      expect(windowFocus).toHaveBeenCalledBefore(confirm)
      expect(confirmSignal?.aborted).toBe(false)

      await vi.advanceTimersByTimeAsync(10_000)
      await expect(pending).resolves.toBe(false)
      expect(confirmSignal?.aborted).toBe(true)
      expect(secondGuard).not.toHaveBeenCalled()
      expect(vi.getTimerCount()).toBe(0)

      await expect(staleConfirm({ message: 'late confirm' })).resolves.toEqual({ confirmed: false })
      expect(windowFocus).toHaveBeenCalledOnce()
      expect(confirm).toHaveBeenCalledOnce()

      confirm.mockResolvedValueOnce(true)
      await expect(mountedPanel!.confirm({ message: 'normal confirm' })).resolves.toEqual({
        confirmed: true,
      })
      expect(confirm).toHaveBeenCalledTimes(2)
      expect(windowFocus).toHaveBeenCalledOnce()
    } finally {
      view.app.unmount()
      vi.useRealTimers()
      error.mockRestore()
    }
  })

  it('同面板多个慢守卫共用 10 秒总超时预算，耗尽后跳过剩余守卫', async () => {
    const { hooks, registerBeforeLeave } = leaveHooks()
    const { view, getPanel } = mountWheel({ registerBeforeLeave })
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      vi.useFakeTimers()
      const register = getPanel()!.registerBeforeLeave!
      const slow = vi.fn(
        () =>
          new Promise<boolean>(resolve => {
            setTimeout(() => resolve(true), 6_000)
          })
      )
      const hanging = vi.fn(() => deferred<boolean>().promise)
      const skipped = vi.fn(() => false)
      register(slow)
      register(hanging)
      register(skipped)

      const run = [...hooks][0]!()
      await vi.advanceTimersByTimeAsync(6_000)
      expect(slow).toHaveBeenCalledOnce()
      expect(hanging).toHaveBeenCalledOnce()
      expect(skipped).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(3_999)
      expect(error).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      await expect(run).resolves.toBe(false)
      expect(error).toHaveBeenCalledOnce()
      expect(skipped).not.toHaveBeenCalled()
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      view.app.unmount()
      vi.useRealTimers()
      error.mockRestore()
    }
  })

  it('账号基本信息块保留原提交并按声明展示标题、标签、提示和列宽', async () => {
    const page = defineComponent({
      props: { panel: { type: Object as PropType<PluginPanelContext>, required: true } },
      setup: props => () =>
        h(BasicInfoBlock, {
          panel: props.panel,
          heading: { isEdit: true, logoSrc: '/icon.png', saveStatus: 'saved' },
          extraFields: [
            'id',
            {
              field: 'status_badges',
              type: 'tag',
              tooltip: ['Current status', 'Updated automatically'],
              grid: { startRow: true, md: 8 },
            },
          ],
        }),
    })
    const { view, editor, target } = mountWheel({ onLoad: async () => page })
    target.value = {
      kind: 'user',
      configUid: 'user',
      scriptId: 'script',
      userId: 'user',
      planId: null,
    }
    view.stub({
      AForm: 'form',
      ARow: 'row',
      ACol: 'col',
      ASpace: 'div',
      ATag: 'tag',
      AInput: 'input',
      AInputPassword: 'input',
      ASelect: 'select',
      AInputNumber: 'input',
      ATextarea: 'textarea',
    })
    view.app.component(
      'AFormItem',
      defineComponent(
        (_, { slots }) =>
          () =>
            h('div', [slots.label?.(), slots.default?.()])
      )
    )
    view.app.component(
      'ATooltip',
      defineComponent(
        (_, { slots }) =>
          () =>
            h('div', [slots.default?.(), slots.title?.()])
      )
    )
    const save = vi.fn<PluginUiEditor['save']>().mockResolvedValue({ ok: true })
    editor.value = {
      ...editor.value,
      groups: [
        {
          name: 'info',
          hints: [
            { field: 'name', editable: true },
            { field: 'id', editable: true },
          ],
        },
      ],
      values: {
        info: {
          name: 'Test Account',
          id: 'old-id',
          status_badges: [{ text: 'Ready', color: 'green' }],
        },
      },
      save,
    }

    try {
      await vi.waitFor(() => expect(view.find('h1', 'Test Account')).toBeDefined())
      expect(view.find('img')?.props.src).toBe('/icon.png')
      expect(view.text()).toMatch(/Test Account.*core\.edit\.autoSaved.*core\.edit\.basicInfo/s)
      expect(view.text()).toContain('Current status\nUpdated automatically')
      const rows = view.all().filter(el => el.tag === 'row')
      expect(rows).toHaveLength(3)
      expect(view.all(rows[1]).find(el => el.tag === 'col')?.props).toMatchObject({
        xs: 24,
        md: 12,
      })
      expect(view.all(rows[2]).find(el => el.tag === 'col')?.props).toMatchObject({ xs: 24, md: 8 })
      expect(view.all(rows[2]).some(el => el.tag === 'input')).toBe(false)
      expect(view.find('tag', 'Ready')?.props.color).toBe('green')
      expect(save).not.toHaveBeenCalled()

      const input = view.all(rows[1]).find(el => el.tag === 'input')
      if (!input) throw new Error('Expected an editable account ID')
      await fire(input, 'onUpdate:value', 'new-id')
      await fire(input, 'onBlur')
      await vi.waitFor(() =>
        expect(save).toHaveBeenCalledWith([{ group: 'info', field: 'id', value: 'new-id' }], true)
      )
      editor.value = {
        ...editor.value,
        values: { info: { ...editor.value.values.info, status_badges: [] } },
      }
      await nextTick()
      expect(view.find('tag', '-')?.props.color).toBe('default')

      save.mockResolvedValueOnce({ ok: false, code: '422', message: '账号 ID 无效' })
      await fire(input, 'onUpdate:value', 'invalid-id')
      await fire(input, 'onBlur')
      await vi.waitFor(() =>
        expect(editor.value.notify).toHaveBeenCalledWith('error', '账号 ID 无效')
      )
      expect(input.props.value).toBe('invalid-id')
    } finally {
      view.app.unmount()
    }
  })

  it('账号仍声明大写 Info / Notify 时，宿主区块按原字段读写', async () => {
    const page = defineComponent({
      props: { panel: { type: Object as PropType<PluginPanelContext>, required: true } },
      setup:
        ({ panel }) =>
        () => [
          h(BasicInfoBlock, {
            panel,
            extraFields: [
              { field: 'Id', type: 'text' },
              { field: 'Password', type: 'password' },
            ],
          }),
          h(ScriptHooksBlock, { panel }),
          h(NotifyBlock, { panel }),
        ],
    })
    const { view, editor, target } = mountWheel({ onLoad: async () => page })
    target.value = {
      kind: 'user',
      configUid: 'user',
      scriptId: 'script',
      userId: 'user',
      planId: null,
    }
    view.stub({
      AForm: 'form',
      ARow: 'row',
      ACol: 'col',
      AInput: 'input',
      AInputPassword: 'password',
      AInputNumber: 'number',
      ATextarea: 'textarea',
      AButton: 'button',
      ASpaceCompact: 'div',
    })
    view.app.component(
      'AFormItem',
      defineComponent(
        (_, { slots }) =>
          () =>
            h('div', [slots.label?.(), slots.default?.()])
      )
    )
    const save = vi.fn<PluginUiEditor['save']>().mockResolvedValue({ ok: true })
    const text = (field: string, description: string) => ({
      field,
      description,
      component: 'input',
      editable: true,
    })
    const toggle = (field: string) => ({ field, component: 'switch', editable: true })
    const path = (field: string) => ({
      field,
      component: 'path',
      path_kind: 'file' as const,
      editable: true,
    })
    const secret = { component: 'input', secret: true, format: 'password' }
    editor.value = {
      ...editor.value,
      groups: [
        {
          name: 'info',
          hints: [
            { field: 'mode', component: 'select', editable: true, options: [{ value: 'shared' }] },
            { field: 'id', ...secret, editable: false },
            { field: 'password', ...secret, editable: false },
            { field: 'name', component: 'input', editable: false },
            { field: 'enabled', component: 'switch', editable: false },
          ],
        },
        { name: 'notify', hints: [toggle('enabled'), toggle('if_send_mail')] },
        {
          name: 'Info',
          hints: [
            toggle('IfScriptAfterTask'),
            toggle('IfScriptBeforeTask'),
            path('ScriptAfterTask'),
            path('ScriptBeforeTask'),
            text('Name', '账号名称'),
            text('Notes', '备注'),
            { ...text('RemainedDay', '剩余天数'), component: 'number', min: -1, max: 9999 },
            toggle('Status'),
            { ...text('Id', '开发备注'), ...secret },
            { ...text('Password', '开发备注'), ...secret },
          ],
        },
        {
          name: 'Notify',
          hints: [
            toggle('Enabled'),
            toggle('IfSendMail'),
            toggle('IfSendStatistic'),
            toggle('IfServerChan'),
            text('ServerChanKey', 'Server 酱密钥'),
            text('ToAddress', '收件地址'),
          ],
        },
      ],
      values: {
        info: { mode: 'shared', id: 'account', password: 'pw', name: '夜间', enabled: true },
        notify: { enabled: true, if_send_mail: true },
        Info: {
          Name: '夜间',
          Status: true,
          RemainedDay: 30,
          Notes: '备注内容',
          Id: 'account',
          Password: 'pw',
          IfScriptBeforeTask: false,
          ScriptBeforeTask: null,
          IfScriptAfterTask: false,
          ScriptAfterTask: null,
        },
        Notify: {
          Enabled: false,
          IfSendMail: false,
          IfSendStatistic: false,
          IfServerChan: false,
          ServerChanKey: '',
          ToAddress: '',
        },
      },
      save,
    }
    const field = (label: string) =>
      view.all().find(el => el.props['aria-label'] === label && el.tag !== 'button')!
    const control = (label: string, tag: string) =>
      view.all(field(label)).find(el => el.tag === tag)!
    const channel = (label: string) =>
      view.all().find(el => el.tag === 'button' && el.props['aria-label'] === label)!

    try {
      await vi.waitFor(() => expect(view.all().some(el => el.tag === 'textarea')).toBe(true))
      expect(view.text()).not.toContain('开发备注')
      expect(view.all().filter(el => el.tag === 'textarea')[0]!.props.value).toBe('备注内容')
      expect(view.text()).toContain('remained_day')
      expect(view.text()).toContain('if_script_before_task')

      const name = control('name', 'input')
      expect(name.props).toMatchObject({ value: '夜间', disabled: false })
      await fire(name, 'onUpdate:value', '白天')
      await fire(name, 'onBlur')
      await vi.waitFor(() =>
        expect(save).toHaveBeenLastCalledWith(
          [{ group: 'Info', field: 'Name', value: '白天' }],
          true
        )
      )
      const account = view.all().find(el => el.tag === 'input' && el.props.value === 'account')!
      expect(account.props.disabled).toBe(false)
      const password = view.all().find(el => el.tag === 'password' && el.props.value === 'pw')!
      save.mockResolvedValueOnce({
        ok: false,
        code: '422',
        message: '密码无效',
        fieldErrors: { 'Info.Password': '密码无效' },
      })
      await fire(password, 'onUpdate:value', 'new-pw')
      await fire(password, 'onBlur')
      await vi.waitFor(() => expect(editor.value.notify).toHaveBeenCalledWith('error', '密码无效'))
      expect(save).toHaveBeenLastCalledWith(
        [{ group: 'Info', field: 'Password', value: 'new-pw' }],
        true
      )

      // 总开关关着时渠道不可改；打开后按编辑中的值立即放开。
      expect(channel('if_send_mail').props.disabled).toBe(true)
      const enabled = view
        .all()
        .filter(el => el.tag === 'button' && el.props['aria-label'] === 'enabled')
      expect(enabled).toHaveLength(2)
      await fire(enabled[1]!, 'onClick')
      await vi.waitFor(() =>
        expect(save).toHaveBeenLastCalledWith(
          [{ group: 'Notify', field: 'Enabled', value: true }],
          true
        )
      )
      const { values } = editor.value
      editor.value = {
        ...editor.value,
        values: { ...values, Notify: { ...values.Notify, Enabled: true } },
      }
      await nextTick()
      expect(channel('if_send_mail').props.disabled).toBe(false)
    } finally {
      view.app.unmount()
    }
  })

  it('注入的 panel 和 usePanel 共用配置写队列，按序执行并发保存', async () => {
    vi.stubGlobal('__AUTO_MAS_HOST__', undefined)
    installPluginHostRuntime()
    const { view, editor, getPanel } = mountWheel({
      initialMount: { pluginName: 'host_contract_probe' },
    })
    const gate = deferred<void>()
    const firstWrite = deferred<void>()
    const hostWrite = deferred<void>()
    const queue = useSaveQueue()
    const order: string[] = []
    const save = vi.fn<PluginUiEditor['save']>(async ([change], commit) => {
      order.push(`${change!.value}:${commit}`)
      if (!commit) {
        editor.value = { ...editor.value, busy: true }
        await firstWrite.promise
        editor.value = { ...editor.value, busy: false, configRevision: 1 }
      }
      return { ok: true }
    })
    editor.value = { ...editor.value, save }

    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const injected = getPanel()!
      const panel = globalThis.__AUTO_MAS_HOST__!.host.usePanel(injected)
      expect(panel.values.value).toBe(injected.values.value)

      void queue.enqueue(() => gate.promise)
      const draft = injected.saveConfig([{ group: 'Second', field: 'Count', value: 4 }], 'draft')
      await nextTick()
      expect(save).not.toHaveBeenCalled()

      gate.resolve()
      await vi.waitFor(() => expect(panel.busy.value).toBe(true))
      void queue.enqueue(async () => {
        order.push('host')
        await hostWrite.promise
      })
      const commit = panel.saveConfig([{ group: 'Second', field: 'Count', value: 5 }])
      await nextTick()
      expect(order).toEqual(['4:false'])

      firstWrite.resolve()
      await expect(draft).resolves.toEqual({ ok: true })
      await nextTick()
      expect(order).toEqual(['4:false', 'host'])

      hostWrite.resolve()
      await expect(commit).resolves.toEqual({ ok: true })
      expect(order).toEqual(['4:false', 'host', '5:true'])
      expect(panel.configRevision.value).toBe(1)
    } finally {
      gate.resolve()
      firstWrite.resolve()
      hostWrite.resolve()
      view.app.unmount()
    }
  })

  it.each([false, true])('回读期间接收保存，按回读后的锁状态 %s 处理', async locked => {
    const { view, editor, getPanel } = mountWheel()
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const read = deferred<void>()
      const waitForRead = vi.fn(() => read.promise)
      editor.value = { ...editor.value, busy: true, waitForRead }
      await nextTick()

      const pending = getPanel()!.saveConfig([{ group: 'Second', field: 'Count', value: 5 }])
      await vi.waitFor(() => expect(waitForRead).toHaveBeenCalledOnce())
      expect(editor.value.save).not.toHaveBeenCalled()

      editor.value = { ...editor.value, busy: false, locked }
      await nextTick()
      read.resolve()

      const result = await pending
      expect(result).toMatchObject(locked ? { ok: false, code: 'read_only' } : { ok: true })
      expect(editor.value.save).toHaveBeenCalledTimes(locked ? 0 : 1)
    } finally {
      view.app.unmount()
    }
  })

  it('校验密钥字段与未声明字段，并拒绝写入锁定配置', async () => {
    const { view, editor, getPanel } = mountWheel()
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const panel = getPanel()!

      expect(
        await panel.saveConfig([{ group: 'Second', field: 'Password', value: 'new-pw' }])
      ).toEqual({
        ok: true,
      })
      expect(await panel.saveConfig([{ group: 'Second', field: 'Password', value: '' }])).toEqual({
        ok: true,
      })
      expect(
        await panel.saveConfig([{ group: 'Second', field: 'Password', value: 123 }])
      ).toMatchObject({
        ok: false,
        code: 'invalid_changes',
      })
      expect(
        await panel.saveConfig([{ group: 'Second', field: 'Masked', value: 'x' }])
      ).toMatchObject({
        ok: false,
        code: 'invalid_changes',
      })
      expect(
        await panel.saveConfig([{ group: 'Second', field: 'Hidden', value: 'x' }])
      ).toMatchObject({
        ok: false,
        code: 'invalid_changes',
      })

      editor.value = { ...editor.value, locked: true }
      await nextTick()
      expect(await panel.saveConfig([{ group: 'Second', field: 'Count', value: 4 }])).toMatchObject(
        {
          ok: false,
          code: 'read_only',
        }
      )
    } finally {
      view.app.unmount()
    }
  })

  async function requestAsSetup(
    method: string,
    path: string,
    body: unknown,
    responseBody: unknown,
    options: { scriptType?: string | null; pageId?: string; status?: number } = {}
  ) {
    const previousBase = OpenAPI.BASE
    OpenAPI.BASE = 'http://mas.test/'
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(responseBody, { status: options.status }))
    vi.stubGlobal('fetch', fetch)
    const { view, editor, getPanel } = mountWheel(
      options.pageId ? { initialMount: { pageId: options.pageId } } : undefined
    )
    if (options.scriptType !== undefined) {
      editor.value = { ...editor.value, scriptType: options.scriptType ?? undefined }
    }
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      return await getPanel()!.request(method, path, body)
    } finally {
      view.app.unmount()
      OpenAPI.BASE = previousBase
    }
  }

  it('通用模板遥测按脚本类型上报成功与失败', async () => {
    await requestAsSetup(
      'POST',
      '/config/create-recommended',
      {},
      { code: 200 },
      { scriptType: 'BAAH' }
    )
    expect(analytics.beginAnalyticsOperation).toHaveBeenCalledWith('adapter_setup_finished')
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'BAAH',
      operation_kind: 'template',
      engine_kind: 'unknown',
      outcome: 'success',
    })

    await requestAsSetup(
      'POST',
      '/config/create-recommended',
      {},
      { code: 500 },
      { scriptType: 'BAAH', status: 500 }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'BAAH',
      operation_kind: 'template',
      engine_kind: 'unknown',
      outcome: 'failure',
    })

    await requestAsSetup(
      'POST',
      '/config/create-recommended',
      {},
      { code: 200 },
      { scriptType: null }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'unknown',
      operation_kind: 'template',
      engine_kind: 'unknown',
      outcome: 'success',
    })
  })

  it('发现路径遥测区分有结果、空数组与非 200', async () => {
    await requestAsSetup(
      'GET',
      '/discover?query=1',
      undefined,
      { code: 200, data: [1] },
      { scriptType: 'Okww' }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'Okww',
      operation_kind: 'discover_path',
      engine_kind: 'unknown',
      outcome: 'success',
    })

    await requestAsSetup(
      'GET',
      '/discover',
      undefined,
      { code: 200, data: [] },
      { scriptType: 'Okww' }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'Okww',
      operation_kind: 'discover_path',
      engine_kind: 'unknown',
      outcome: 'not_found',
    })

    await requestAsSetup(
      'GET',
      '/discover',
      undefined,
      { code: 500, data: [] },
      { scriptType: 'Okww', status: 500 }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'Okww',
      operation_kind: 'discover_path',
      engine_kind: 'unknown',
      outcome: 'unknown',
    })
  })

  it('登录遥测区分成功失败且引擎未知', async () => {
    await requestAsSetup(
      'POST',
      '/cloud-login',
      {},
      { code: 200, data: { logged_in: true } },
      { scriptType: 'HSR', pageId: 'account' }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'HSR',
      operation_kind: 'login',
      engine_kind: 'unknown',
      outcome: 'success',
    })

    await requestAsSetup(
      'POST',
      '/cloud-login',
      {},
      { code: 200, data: { logged_in: false } },
      { scriptType: 'HSR', pageId: 'account' }
    )
    expect(analytics.finish).toHaveBeenLastCalledWith({
      script_type: 'HSR',
      operation_kind: 'login',
      engine_kind: 'unknown',
      outcome: 'failure',
    })
  })

  it('普通请求不触发 adapter_setup_finished 且保持返回值', async () => {
    const data = [{ id: '1-7' }]
    await expect(requestAsSetup('POST', '/stages', { server: 'Official' }, data)).resolves.toEqual({
      ok: true,
      status: 200,
      data,
    })
    expect(analytics.beginAnalyticsOperation).not.toHaveBeenCalledWith('adapter_setup_finished')
  })

  it('转发插件 API 请求并拦截非法方法与路径', async () => {
    const previousBase = OpenAPI.BASE
    OpenAPI.BASE = 'http://mas.test/'
    const data = [{ id: '1-7' }]
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(data))
    vi.stubGlobal('fetch', fetch)
    const { view, editor, getPanel } = mountWheel()
    editor.value = { ...editor.value, locked: true }
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const panel = getPanel()!
      const body = { server: 'Official' }
      expect(await panel.request('POST', '/stages', body)).toEqual({
        ok: true,
        status: 200,
        data,
      })
      expect(fetch).toHaveBeenCalledExactlyOnceWith('http://mas.test/api/plugin/demo15/stages', {
        method: 'POST',
        redirect: 'error',
        signal: expect.any(AbortSignal),
        headers: {
          'Content-Type': 'application/json',
          'X-Plugin-Ui-Provider': 'demo15',
          'X-Plugin-Ui-Activation': 'active',
          'X-Plugin-Ui-Page': 'plan',
        },
        body: JSON.stringify(body),
      })

      for (const badPath of [
        '/../other_plugin/x',
        '/%2e%2e/other_plugin/x',
        'http://evil.com',
        '//other',
        '/ui',
        '/ui/a',
        '/%75i/a',
      ]) {
        await expect(panel.request('GET', badPath)).rejects.toThrow('invalid_params')
      }
      await expect(panel.request('OPTIONS', '/stages')).rejects.toThrow('invalid_params')
    } finally {
      view.app.unmount()
      OpenAPI.BASE = previousBase
    }
  })

  it('将网页和邮件链接交给系统处理，忽略其他协议', async () => {
    const { view, getPanel } = mountWheel()
    try {
      await vi.waitFor(() => expect(getPanel()).not.toBeNull())
      const panel = getPanel()!
      const openUrl = vi.fn().mockResolvedValue({ success: true })
      Object.assign(window, { electronAPI: { openUrl } })

      panel.openExternal('https://example.com/help')
      panel.openExternal('mailto:support@example.com?subject=Help')
      panel.openExternal('file:///example.txt')

      expect(openUrl.mock.calls).toEqual([
        ['https://example.com/help'],
        ['mailto:support@example.com?subject=Help'],
      ])
    } finally {
      view.app.unmount()
    }
  })

  it('脚本加载失败或组件渲染异常时回退到内置表单', async () => {
    const { view } = mountWheel({
      onLoad: async () => Promise.reject(new Error('load failed')),
    })
    try {
      await vi.waitFor(() => expect(view.text()).toContain('fallback-ui'))
      expect(view.find('section')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it('无关插件能力更新时不中断当前面板，版本变化时重新挂载', async () => {
    const { view, mount, refresh } = mountWheel()
    try {
      await vi.waitFor(() => expect(view.find('section')).toBeDefined())
      expect(runtimeLoader.load).toHaveBeenCalledTimes(1)

      await socket.capabilities.mock.lastCall![1]()
      await nextTick()
      expect(refresh).toHaveBeenCalledOnce()
      expect(runtimeLoader.load).toHaveBeenCalledTimes(1)

      mount.value = { ...mount.value, revision: 'rev2' }
      await nextTick()
      await vi.waitFor(() => expect(runtimeLoader.load).toHaveBeenCalledTimes(2))

      socket.disconnected.mock.lastCall![0]()
      await nextTick()
      expect(view.find('section')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it('自定义控件完整链路：能挂载 → 编辑并提交最新值 → 保存回读 → 停用后失效回退', async () => {
    const bridge: { emitUpdate?: (val: unknown) => void; emitCommit?: (val?: unknown) => void } = {}
    const InnerNumberControl = defineComponent({
      props: {
        modelValue: { type: Number, default: 0 },
        disabled: { type: Boolean, default: false },
      },
      emits: ['update:modelValue', 'commit'],
      setup(props, { emit }) {
        bridge.emitUpdate = (val: unknown) => emit('update:modelValue', val)
        bridge.emitCommit = (val?: unknown) => emit('commit', val)
        return () => h('output', { 'data-stage-count': '1' }, String(props.modelValue))
      },
    })
    const StageCountControl = createCustomControl({
      name: 'stage_count',
      component: InnerNumberControl,
      valueType: 'number',
    })
    const CustomPlanPanel = defineComponent({
      name: 'CustomPlanPanel',
      props: {
        panel: { type: Object as PropType<PluginPanelContext>, required: true },
      },
      setup(props) {
        return () =>
          h(StageCountControl, {
            panel: props.panel,
            group: 'Second',
            field: 'Count',
          })
      },
    })

    const { view, editor, refresh } = mountWheel({
      onLoad: async () => CustomPlanPanel,
    })
    const recorded: Array<{ changes: unknown[]; immediate: boolean }> = []
    editor.value = {
      ...editor.value,
      save: vi.fn((changes, immediate) => {
        recorded.push({ changes, immediate })
        if (immediate) {
          const nextCount = (changes as Array<{ value: number }>)[0].value
          editor.value = {
            ...editor.value,
            configRevision: editor.value.configRevision + 1,
            values: { Second: { ...editor.value.values.Second, Count: nextCount } },
          }
          return Promise.resolve({
            ok: true as const,
            readbackRevision: editor.value.configRevision,
          })
        }
        return Promise.resolve({ ok: true as const })
      }),
    }

    try {
      // 1. 能挂载，且宿主包上样式隔离容器 .mas-plugin-root[data-plugin-id]，正文与弹层宿主作为直接兄弟节点隔离
      await vi.waitFor(() => expect(view.find('output')).toBeDefined())
      const pluginRoot = view
        .all()
        .find(el => el.props.class === 'mas-plugin-root' && el.props['data-plugin-id'] === 'demo15')
      expect(pluginRoot).toBeDefined()
      const directChildren = (pluginRoot?.children ?? []).filter(
        child => child.tag !== '#text' && child.tag !== '#comment'
      )
      expect(directChildren.map(child => child.props.class)).toEqual([
        'mas-plugin-content',
        'mas-plugin-popup-host',
      ])
      expect(
        Object.prototype.hasOwnProperty.call(directChildren[1]!.props, 'data-mas-popup-host')
      ).toBe(true)
      expect(view.text(view.find('output'))).toBe('3')

      // 2. 自定义控件的草稿和提交按调用顺序与编辑器保存共用同一队列。
      bridge.emitUpdate?.(9)
      const editorSave = useSaveQueue().enqueue(() =>
        editor.value.save([{ group: 'Second', field: 'Count', value: 8 }], false)
      )
      bridge.emitCommit?.()
      bridge.emitCommit?.(10)
      await editorSave
      await vi.waitFor(() => expect(recorded).toHaveLength(4))
      expect(recorded).toEqual([
        { changes: [{ group: 'Second', field: 'Count', value: 9 }], immediate: false },
        { changes: [{ group: 'Second', field: 'Count', value: 8 }], immediate: false },
        { changes: [{ group: 'Second', field: 'Count', value: 9 }], immediate: true },
        { changes: [{ group: 'Second', field: 'Count', value: 10 }], immediate: true },
      ])

      // 3. 保存回读生效
      await nextTick()
      expect(editor.value.values.Second.Count).toBe(10)
      expect(view.text(view.find('output'))).toBe('10')

      // 4. 插件停用后能力刷新返回 false，面板立即失效并回退到内置表单
      refresh.mockResolvedValueOnce(false)
      await socket.capabilities.mock.lastCall![1]()
      await vi.waitFor(() => expect(view.text()).toContain('fallback-ui'))
      expect(view.find('output')).toBeUndefined()
    } finally {
      view.app.unmount()
    }
  })

  it('已进入宿主 saveConfig 且等待 waitForRead 期间配置刷新时，复验版本并放弃过期保存', async () => {
    const bridge: { emitCommit?: (val?: unknown) => void } = {}
    const InnerNumberControl = defineComponent({
      props: {
        modelValue: { type: Number, default: 0 },
      },
      emits: ['update:modelValue', 'commit'],
      setup(props, { emit }) {
        bridge.emitCommit = (val?: unknown) => emit('commit', val)
        return () => h('output', { 'data-stage-count': '1' }, String(props.modelValue))
      },
    })
    const StageCountControl = createCustomControl({
      name: 'stage_count_wait_read',
      component: InnerNumberControl,
      valueType: 'number',
    })
    const savedEvents: Array<{ ok: boolean; code?: string }> = []
    const CustomPlanPanel = defineComponent({
      name: 'CustomPlanPanelWaitRead',
      props: {
        panel: { type: Object as PropType<PluginPanelContext>, required: true },
      },
      setup(props) {
        return () =>
          h(StageCountControl, {
            panel: props.panel,
            group: 'Second',
            field: 'Count',
            onSaved: (res: { ok: boolean; code?: string }) => savedEvents.push(res),
          })
      },
    })

    const { view, editor } = mountWheel({
      onLoad: async () => CustomPlanPanel,
    })
    const read = deferred<void>()
    const waitForRead = vi.fn(() => read.promise)
    const saveSpy = vi.fn().mockResolvedValue({ ok: true as const })
    editor.value = {
      ...editor.value,
      waitForRead,
      save: saveSpy,
    }

    try {
      await vi.waitFor(() => expect(view.find('output')).toBeDefined())
      expect(view.text(view.find('output'))).toBe('3')

      // 1. 自定义控件提交旧编辑值 8，已进入宿主 saveConfig 并停在 await waitForRead()
      bridge.emitCommit?.(8)
      await vi.waitFor(() => expect(waitForRead).toHaveBeenCalledOnce())
      expect(saveSpy).not.toHaveBeenCalled()

      // 2. 等待回读期间配置刷新为新值 99 并推进 configRevision
      editor.value = {
        ...editor.value,
        configRevision: 1,
        values: { Second: { ...editor.value.values.Second, Count: 99 } },
      }
      await nextTick()
      read.resolve()

      // 3. 宿主 saveConfig 复验 configRevision 发现已刷新，拒绝落盘，保留新值 99
      await vi.waitFor(() => expect(savedEvents).toHaveLength(1))
      expect(savedEvents[0]).toMatchObject({ ok: false, code: 'stale_config' })
      expect(saveSpy).not.toHaveBeenCalled()
      expect(view.text(view.find('output'))).toBe('99')
    } finally {
      view.app.unmount()
    }
  })
})
