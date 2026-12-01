// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import type { PluginPanelContext, PluginUiChange } from './usePluginUiRuntime'
import { deferred, testView } from '../../tests/vueRenderer'
import { installPluginHostRuntime } from './installHostRuntime'
import {
  DEFAULT_DROPDOWN_LIST_HEIGHT,
  PluginControlContractError,
  createCustomControl,
  resolvePluginPopupContainer,
} from './pluginControls'

vi.mock('@/components/blocks', () => ({
  BasicInfoBlock: {},
}))
vi.mock('@/services/websocket/connection', () => ({
  connectionState: () => ({ value: 'open' }),
  onConnected: () => () => {},
  onDisconnected: () => () => {},
}))
vi.mock('@/services/websocket/subscriptions', () => ({
  subscribe: vi.fn(),
  unsubscribe: vi.fn(),
}))

function createMockPanel() {
  const locked = ref(false)
  const busy = ref(false)
  const configRevision = ref(1)
  const values = ref<Record<string, Record<string, unknown>>>({
    General: { Stage: '1-7', Count: 3, ReadOnlyField: 'fixed' },
  })
  const saveConfig = vi
    .fn<(changes: PluginUiChange[], phase?: 'draft' | 'commit') => Promise<{ ok: true }>>()
    .mockResolvedValue({ ok: true })
  const notify = vi.fn()
  const panel = {
    mount: {
      pageId: 'plan',
      entry: 'plan.js',
      revision: 'rev1',
      activationId: 'act1',
      pluginName: 'demo',
      artifacts: { web: { entry: 'plan.js', panelApi: 2, styles: [] } },
    },
    target: {
      kind: 'plan',
      configUid: 'uid1',
      planId: 'p1',
      scriptId: null,
      userId: null,
    },
    surface: 'plan',
    locale: computed(() => 'zh-CN'),
    locked: computed(() => locked.value),
    busy: computed(() => busy.value),
    values: computed(() => values.value),
    fieldErrors: computed(() => ({})),
    groups: computed(() => [
      {
        name: 'General',
        hints: [
          { field: 'Stage', editable: true },
          { field: 'Count', editable: true },
          { field: 'ReadOnlyField', editable: false },
        ],
      },
    ]),
    configRevision: computed(() => configRevision.value),
    translate: vi.fn(),
    t: vi.fn((k: string) => k),
    request: vi.fn(),
    saveConfig,
    runAction: vi.fn(),
    pickPath: vi.fn(),
    confirm: vi.fn(),
    notify,
    onConfigReloaded: vi.fn(() => () => undefined),
  } as unknown as PluginPanelContext
  return { panel, locked, busy, values, configRevision, saveConfig, notify }
}

afterEach(() => {
  delete (globalThis as { __AUTO_MAS_HOST__?: unknown }).__AUTO_MAS_HOST__
})

describe('pluginControls 自定义控件与下拉锚点契约', () => {
  it('installPluginHostRuntime 同时暴露 blocks 与 controls 命名空间', () => {
    installPluginHostRuntime()
    expect(globalThis.__AUTO_MAS_HOST__?.blocks).toBeDefined()
    expect(globalThis.__AUTO_MAS_HOST__?.controls.createCustomControl).toBe(createCustomControl)
    expect(globalThis.__AUTO_MAS_HOST__?.controls.DEFAULT_DROPDOWN_LIST_HEIGHT).toBe(
      DEFAULT_DROPDOWN_LIST_HEIGHT
    )
  })

  it('注册非法自定义控件声明时立即抛 PluginControlContractError', () => {
    const Dummy = defineComponent(() => () => h('div'))
    expect(() =>
      createCustomControl({ name: 'Bad Name!', component: Dummy, valueType: 'string' })
    ).toThrow(PluginControlContractError)
    expect(() =>
      createCustomControl({
        name: 'good_control',
        component: null as never,
        valueType: 'string',
      })
    ).toThrow(PluginControlContractError)
  })

  it('回归 #11：先更新草稿再立即无参提交时，按顺序提交最新值 CE-6 而绝不提交旧值 1-7', async () => {
    const bridge: { emitUpdate?: (val: unknown) => void; emitCommit?: (val?: unknown) => void } = {}
    const Inner = defineComponent({
      props: {
        modelValue: { type: [String, Number, Boolean, Array, Object], default: undefined },
        disabled: { type: Boolean, default: false },
        listHeight: { type: Number, default: 0 },
      },
      emits: ['update:modelValue', 'commit'],
      setup(props, { emit }) {
        bridge.emitUpdate = (val: unknown) => emit('update:modelValue', val)
        bridge.emitCommit = (val?: unknown) => emit('commit', val)
        return () => h('span', String(props.modelValue ?? ''))
      },
    })
    const Wrapped = createCustomControl({
      name: 'stage_picker',
      component: Inner,
      valueType: 'string',
    })

    const { panel, values, saveConfig } = createMockPanel()
    const draftGate = deferred<{ ok: true }>()
    const recorded: Array<{ changes: PluginUiChange[]; phase?: string }> = []
    saveConfig.mockImplementation((changes, phase) => {
      recorded.push({ changes, phase })
      if (phase === 'draft') return draftGate.promise
      // 模拟提交落盘并回读生效
      values.value = { General: { ...values.value.General, Stage: changes[0].value } }
      return Promise.resolve({ ok: true })
    })

    const view = testView(
      defineComponent(() => () => h(Wrapped, { panel, group: 'General', field: 'Stage' }))
    )
    view.mount()
    try {
      expect(view.text()).toBe('1-7')

      // 草稿仍在挂起、panel.values 还是旧值 1-7 时立即无参 commit
      bridge.emitUpdate?.('CE-6')
      bridge.emitCommit?.()
      await nextTick()

      // UI 应立即反映最新草稿值，且 commit 排队在 draft 之后
      expect(view.text()).toBe('CE-6')
      expect(recorded).toEqual([
        { changes: [{ group: 'General', field: 'Stage', value: 'CE-6' }], phase: 'draft' },
      ])

      draftGate.resolve({ ok: true })
      await vi.waitFor(() => expect(recorded).toHaveLength(2))
      expect(recorded[1]).toEqual({
        changes: [{ group: 'General', field: 'Stage', value: 'CE-6' }],
        phase: 'commit',
      })
      expect(values.value.General.Stage).toBe('CE-6')
    } finally {
      view.app.unmount()
    }
  })

  it('校验可编辑性、输出类型与自定义校验器，不合规明确拒绝且不写入旧/脏值', async () => {
    const bridge: { emitUpdate?: (val: unknown) => void; emitCommit?: (val?: unknown) => void } = {}
    let receivedListHeight: number | undefined
    const Inner = defineComponent({
      props: {
        modelValue: { type: [String, Number, Boolean, Array, Object], default: undefined },
        disabled: { type: Boolean, default: false },
        listHeight: { type: Number, default: 0 },
      },
      emits: ['update:modelValue', 'commit'],
      setup(props, { emit }) {
        receivedListHeight = props.listHeight
        bridge.emitUpdate = (val: unknown) => emit('update:modelValue', val)
        bridge.emitCommit = (val?: unknown) => emit('commit', val)
        return () => h('span', String(props.modelValue ?? ''))
      },
    })
    const Wrapped = createCustomControl({
      name: 'stage_picker',
      component: Inner,
      valueType: 'string',
      validateValue: value => typeof value === 'string' && value.length > 0,
    })

    const { panel, saveConfig, notify } = createMockPanel()
    const contractErrors: PluginControlContractError[] = []
    const view = testView(
      defineComponent(
        () => () =>
          h(Wrapped, {
            panel,
            group: 'General',
            field: 'Stage',
            onContractError: (err: PluginControlContractError) => contractErrors.push(err),
          })
      )
    )
    view.mount()
    try {
      expect(view.find('div')?.props['data-mas-plugin-control']).toBe('stage_picker')
      expect(receivedListHeight).toBe(DEFAULT_DROPDOWN_LIST_HEIGHT)

      bridge.emitUpdate?.(12345)
      await nextTick()
      expect(contractErrors.at(-1)?.code).toBe('UI_CONTROL_VALUE_TYPE_MISMATCH')
      expect(saveConfig).not.toHaveBeenCalled()

      bridge.emitUpdate?.('')
      await nextTick()
      expect(contractErrors.at(-1)?.code).toBe('UI_CONTROL_VALIDATION_FAILED')
      expect(saveConfig).not.toHaveBeenCalled()
      expect(notify).toHaveBeenCalled()
    } finally {
      view.app.unmount()
    }

    // 绑定不可编辑字段时，任何写入尝试必须被明确拒绝
    const roErrors: PluginControlContractError[] = []
    const roView = testView(
      defineComponent(
        () => () =>
          h(Wrapped, {
            panel,
            group: 'General',
            field: 'ReadOnlyField',
            onContractError: (err: PluginControlContractError) => roErrors.push(err),
          })
      )
    )
    roView.mount()
    try {
      bridge.emitCommit?.('hacked')
      await nextTick()
      expect(roErrors.at(-1)?.code).toBe('UI_CONTROL_FIELD_READ_ONLY')
      expect(saveConfig).not.toHaveBeenCalled()
    } finally {
      roView.app.unmount()
    }
  })

  it('resolvePluginPopupContainer 优先锚定插件面板容器以防滚动漂移', () => {
    const fakePanel = {} as HTMLElement
    const fakeTrigger = {
      closest: vi.fn((selector: string) => (selector === '[data-plugin-ui]' ? fakePanel : null)),
      parentElement: null,
    } as unknown as HTMLElement
    expect(resolvePluginPopupContainer(fakeTrigger)).toBe(fakePanel)
  })
})
