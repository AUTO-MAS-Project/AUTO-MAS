// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import type { PluginPanelContext, PluginUiChange, PluginUiSaveResult } from './usePluginUiRuntime'
import { deferred, fire, testView } from '../../tests/vueRenderer'
import { installPluginHostRuntime } from './installHostRuntime'
import { registerPanelWriter } from './panelWriter'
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
    .fn<(changes: PluginUiChange[], phase?: 'draft' | 'commit') => Promise<PluginUiSaveResult>>()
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
  registerPanelWriter(panel, saveConfig)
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

  it('回归 Blocker #4：草稿请求挂起期间配置刷新为新值时，排队中的旧 commit 必须丢弃且不得覆盖新值', async () => {
    const bridge: { emitUpdate?: (val: unknown) => void; emitCommit?: (val?: unknown) => void } = {}
    const Inner = defineComponent({
      props: {
        modelValue: { type: [String, Number, Boolean, Array, Object], default: undefined },
        disabled: { type: Boolean, default: false },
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

    const { panel, values, configRevision, saveConfig } = createMockPanel()
    const draftGate = deferred<{ ok: true }>()
    const recorded: Array<{ changes: PluginUiChange[]; phase?: string }> = []
    const savedEvents: Array<{ ok: boolean; code?: string }> = []
    saveConfig.mockImplementation((changes, phase) => {
      recorded.push({ changes, phase })
      if (phase === 'draft') return draftGate.promise
      values.value = { General: { ...values.value.General, Stage: changes[0].value } }
      return Promise.resolve({ ok: true })
    })

    const view = testView(
      defineComponent(
        () => () =>
          h(Wrapped, {
            panel,
            group: 'General',
            field: 'Stage',
            onSaved: (res: { ok: boolean; code?: string }) => savedEvents.push(res),
          })
      )
    )
    view.mount()
    try {
      expect(view.text()).toBe('1-7')

      // 1. 发起草稿（挂起）并立即排队提交
      bridge.emitUpdate?.('draft-old')
      bridge.emitCommit?.()
      await nextTick()
      expect(recorded).toHaveLength(1)

      // 2. 草稿尚未返回前，后端/宿主刷新配置为新值并推进 configRevision
      values.value = { General: { ...values.value.General, Stage: 'server-new' } }
      configRevision.value = 2
      await nextTick()
      expect(view.text()).toBe('server-new')

      // 3. 旧草稿请求返回：排队中的旧 commit 必须被宿主队列丢弃，绝不可写回 draft-old
      draftGate.resolve({ ok: true })
      await vi.waitFor(() => expect(savedEvents).toHaveLength(2))
      expect(recorded).toHaveLength(1)
      expect(savedEvents[1]).toMatchObject({ ok: false, code: 'stale_write_discarded' })
      expect(values.value.General.Stage).toBe('server-new')
      expect(view.text()).toBe('server-new')
    } finally {
      view.app.unmount()
    }
  })

  it('回归 Blocker #4：排队等待期间切换绑定字段或锁定面板，旧写入在执行前重验并丢弃/拒绝', async () => {
    const bridge: { emitUpdate?: (val: unknown) => void; emitCommit?: (val?: unknown) => void } = {}
    const Inner = defineComponent({
      props: {
        modelValue: { type: [String, Number, Boolean, Array, Object], default: undefined },
        disabled: { type: Boolean, default: false },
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

    const { panel, locked, saveConfig } = createMockPanel()
    const draftGate = deferred<{ ok: true }>()
    const recorded: Array<{ changes: PluginUiChange[]; phase?: string }> = []
    const savedEvents: Array<{ ok: boolean; code?: string }> = []
    saveConfig.mockImplementation((changes, phase) => {
      recorded.push({ changes, phase })
      return phase === 'draft' ? draftGate.promise : Promise.resolve({ ok: true })
    })

    const view = testView(
      defineComponent(
        () => () =>
          h(Wrapped, {
            panel,
            group: 'General',
            field: 'Stage',
            onSaved: (res: { ok: boolean; code?: string }) => savedEvents.push(res),
          })
      )
    )
    view.mount()
    try {
      bridge.emitUpdate?.('CE-6')
      bridge.emitCommit?.()
      await nextTick()
      // 草稿在途期间面板变为锁定，排队的 commit 真正写入前必须重验并拒绝
      locked.value = true
      draftGate.resolve({ ok: true })
      await vi.waitFor(() => expect(savedEvents).toHaveLength(2))
      expect(recorded).toHaveLength(1)
      expect(savedEvents[1]).toMatchObject({ ok: false, code: 'UI_CONTROL_FIELD_READ_ONLY' })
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

  it.each([
    { source: '首笔自身回读', external: false, ownReadback: true },
    { source: '外部刷新', external: true, ownReadback: false },
    { source: '首笔回读后又有外部刷新', external: true, ownReadback: true },
  ])('连续两次 commit 时根据 $source 决定是否丢弃第二笔', async ({ external, ownReadback }) => {
    const bridge: { emitCommit?: (val?: unknown) => void } = {}
    const Inner = defineComponent({
      props: { modelValue: { type: String, default: '' } },
      emits: ['update:modelValue', 'commit'],
      setup(props, { emit }) {
        bridge.emitCommit = (val?: unknown) => emit('commit', val)
        return () => h('span', props.modelValue)
      },
    })
    const Wrapped = createCustomControl({
      name: 'rapid_commit_picker',
      component: Inner,
      valueType: 'string',
    })

    const savedEvents: PluginUiSaveResult[] = []
    const persisted: unknown[] = []
    const firstGate = deferred<void>()
    const { panel, configRevision, values, saveConfig } = createMockPanel()
    const refresh = (stage: unknown) => {
      values.value = { General: { ...values.value.General, Stage: stage } }
      return ++configRevision.value
    }
    saveConfig
      .mockImplementationOnce(async ([change]) => {
        persisted.push(change.value)
        const readbackRevision = ownReadback ? refresh(change.value) : undefined
        await firstGate.promise
        return readbackRevision === undefined ? { ok: true } : { ok: true, readbackRevision }
      })
      .mockImplementation(async ([change]) => {
        persisted.push(change.value)
        return { ok: true, readbackRevision: refresh(change.value) }
      })

    const view = testView(
      defineComponent(
        () => () =>
          h(Wrapped, {
            panel,
            group: 'General',
            field: 'Stage',
            onSaved: (res: PluginUiSaveResult) => savedEvents.push(res),
          })
      )
    )
    view.mount()
    try {
      bridge.emitCommit?.('A')
      bridge.emitCommit?.('B')
      await vi.waitFor(() => expect(saveConfig).toHaveBeenCalledOnce())
      if (external) refresh('external')
      firstGate.resolve()
      await vi.waitFor(() => expect(savedEvents).toHaveLength(2))
      expect(savedEvents[0]).toMatchObject({ ok: true })
      expect(savedEvents[1]).toMatchObject(
        external ? { ok: false, code: 'stale_write_discarded' } : { ok: true }
      )
      expect(persisted).toEqual(external ? ['A'] : ['A', 'B'])
      expect(values.value.General?.Stage).toBe(external ? 'external' : 'B')
    } finally {
      view.app.unmount()
    }
  })

  it.each([
    { source: '首笔自身回读', external: false },
    { source: '外部刷新', external: true },
  ])('同一面板的两个控件提交时根据 $source 决定是否保留第二笔', async ({ external }) => {
    const Inner = defineComponent({
      props: { modelValue: [String, Number], submitValue: [String, Number] },
      emits: ['commit'],
      setup(props, { emit }) {
        return () =>
          h('button', { onClick: () => emit('commit', props.submitValue) }, props.modelValue)
      },
    })
    const Wrapped = createCustomControl({
      name: 'field_picker',
      component: Inner,
      valueType: 'any',
    })
    const { panel, configRevision, values, saveConfig } = createMockPanel()
    const firstReadback = deferred<void>()
    const persisted = { ...values.value.General }
    saveConfig.mockImplementation(async ([change]) => {
      persisted[change.field] = change.value
      if (change.field === 'Stage') await firstReadback.promise

      if (external) {
        values.value = { General: { ...persisted, Count: 8 } }
        configRevision.value++
        return { ok: true }
      }
      values.value = { General: { ...persisted } }
      return { ok: true, readbackRevision: ++configRevision.value }
    })

    const stageSaved = vi.fn<(result: PluginUiSaveResult) => void>()
    const countSaved = vi.fn<(result: PluginUiSaveResult) => void>()
    const view = testView(
      defineComponent(
        () => () =>
          h('div', [
            h(Wrapped, {
              panel,
              group: 'General',
              field: 'Stage',
              controlProps: { submitValue: 'CE-6' },
              onSaved: stageSaved,
            }),
            h(Wrapped, {
              panel,
              group: 'General',
              field: 'Count',
              controlProps: { submitValue: 5 },
              onSaved: countSaved,
            }),
          ])
      )
    )
    view.mount()
    try {
      await fire(view.find('button', '1-7')!, 'onClick')
      await fire(view.find('button', '3')!, 'onClick')
      expect(view.find('button', '5')).toBeDefined()
      expect(persisted).toMatchObject({ Stage: 'CE-6', Count: 3 })
      expect(stageSaved).not.toHaveBeenCalled()

      firstReadback.resolve()
      await vi.waitFor(() => expect(countSaved).toHaveBeenCalledOnce())
      expect(stageSaved).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ ok: true }))
      expect(countSaved).toHaveBeenCalledWith(
        expect.objectContaining(
          external ? { ok: false, code: 'stale_write_discarded' } : { ok: true }
        )
      )
      expect(persisted).toMatchObject({ Stage: 'CE-6', Count: external ? 3 : 5 })
      expect(values.value.General).toMatchObject({ Stage: 'CE-6', Count: external ? 8 : 5 })
    } finally {
      firstReadback.resolve()
      view.app.unmount()
    }
  })

  it('提交数组与对象成功后清除旧草稿展示宿主规范化结果，且早完成请求不误清较新草稿', async () => {
    for (const scenario of [
      {
        name: 'array_readback_control',
        valueType: 'array' as const,
        initial: ['init'],
        draftVal: [' draft '],
        canonical: ['canonical'],
        newerDraft: [' newer '],
      },
      {
        name: 'object_readback_control',
        valueType: 'object' as const,
        initial: { value: 'init' },
        draftVal: { value: ' draft ' },
        canonical: { value: 'canonical' },
        newerDraft: { value: ' newer ' },
      },
    ]) {
      const bridge: {
        emitUpdate?: (val: unknown) => void
        emitCommit?: (val?: unknown) => void
      } = {}
      const Inner = defineComponent({
        props: { modelValue: { type: [Array, Object], default: undefined } },
        emits: ['update:modelValue', 'commit'],
        setup(props, { emit }) {
          bridge.emitUpdate = (val: unknown) => emit('update:modelValue', val)
          bridge.emitCommit = (val?: unknown) => emit('commit', val)
          return () => h('span', JSON.stringify(props.modelValue))
        },
      })
      const Wrapped = createCustomControl({
        name: scenario.name,
        component: Inner,
        valueType: scenario.valueType,
      })

      const savedEvents: PluginUiSaveResult[] = []
      const firstCommitGate = deferred<void>()
      const secondDraftGate = deferred<void>()
      const { panel, configRevision, values, saveConfig } = createMockPanel()
      values.value = { General: { ...values.value.General, Stage: scenario.initial } }
      saveConfig
        .mockImplementationOnce(async () => {
          values.value = { General: { ...values.value.General, Stage: scenario.canonical } }
          return { ok: true, readbackRevision: ++configRevision.value }
        })
        .mockImplementationOnce(async () => {
          await firstCommitGate.promise
          values.value = { General: { ...values.value.General, Stage: scenario.canonical } }
          return { ok: true, readbackRevision: ++configRevision.value }
        })
        .mockImplementationOnce(async () => {
          await secondDraftGate.promise
          return { ok: true }
        })

      const view = testView(
        defineComponent(
          () => () =>
            h(Wrapped, {
              panel,
              group: 'General',
              field: 'Stage',
              onSaved: (res: PluginUiSaveResult) => savedEvents.push(res),
            })
        )
      )
      view.mount()
      try {
        // 1. 单次数组/对象 commit 成功后，必须清掉 Vue Proxy 草稿并展示宿主规范化回读值。
        bridge.emitCommit?.(scenario.draftVal)
        await vi.waitFor(() => expect(savedEvents).toHaveLength(1))
        expect(savedEvents[0]).toMatchObject({ ok: true })
        await vi.waitFor(() => expect(view.text()).toBe(JSON.stringify(scenario.canonical)))

        // 2. 较早的 commit 在途期间又有较新 draft 入队，较早请求完成后必须保留较新草稿。
        bridge.emitCommit?.(scenario.draftVal)
        await vi.waitFor(() => expect(saveConfig).toHaveBeenCalledTimes(2))
        bridge.emitUpdate?.(scenario.newerDraft)
        await vi.waitFor(() => expect(view.text()).toBe(JSON.stringify(scenario.newerDraft)))
        firstCommitGate.resolve()
        await vi.waitFor(() => expect(savedEvents).toHaveLength(2))
        expect(view.text()).toBe(JSON.stringify(scenario.newerDraft))

        secondDraftGate.resolve()
        await vi.waitFor(() => expect(savedEvents).toHaveLength(3))
        expect(view.text()).toBe(JSON.stringify(scenario.newerDraft))
      } finally {
        view.app.unmount()
      }
    }
  })

  it('resolvePluginPopupContainer 优先锚定插件面板容器以防滚动漂移', () => {
    const fakePanel = {} as HTMLElement
    const fakeTrigger = {
      closest: vi.fn((selector: string) =>
        selector.includes('.mas-plugin-root[data-plugin-id]') ? fakePanel : null
      ),
      parentElement: null,
    } as unknown as HTMLElement
    expect(resolvePluginPopupContainer(fakeTrigger)).toBe(fakePanel)
  })
})
