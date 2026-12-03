// @vitest-environment vue-client
import { describe, expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, ref } from 'vue'
import type {
  PluginPanelContext,
  PluginUiChange,
  PluginUiSaveResult,
} from '@/host/usePluginUiRuntime'
import { fire, testView } from '../../../tests/vueRenderer'
import ConfigSourceBlock from './ConfigSourceBlock.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

vi.mock('@/views/EditView/User/GeneralConfigModeSelector.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'GeneralConfigModeSelector',
      props: {
        modelValue: { type: [Boolean, String], default: undefined },
        options: { type: Array, default: () => [] },
        disabled: { type: Boolean, default: false },
        saving: { type: Boolean, default: false },
        // 不能声明为 Boolean，否则缺省会被转成 false，测不出「未绑定则不显示」。
        quickConfig: { default: undefined },
        quickConfigDisabled: { type: Boolean, default: false },
        quickConfigReadonly: { default: undefined },
        compact: { type: Boolean, default: false },
        alertMessage: { type: String, default: undefined },
        showGuiHint: { type: Boolean, default: false },
      },
      emits: ['change', 'quickConfigChange'],
      setup(props, { emit }) {
        return () =>
          h('div', { class: 'mode-selector-stub' }, [
            h('span', { class: 'model-value' }, String(props.modelValue ?? '')),
            h(
              'span',
              { class: 'quick-config' },
              props.quickConfig === undefined ? 'none' : String(props.quickConfig)
            ),
            h(
              'button',
              { class: 'emit-change', onClick: () => emit('change', 'independent') },
              'change'
            ),
            h(
              'button',
              {
                class: 'emit-quick-config-change',
                onClick: () => emit('quickConfigChange', true),
              },
              'quick'
            ),
          ])
      },
    }),
  }
})

vi.mock('@/views/EditView/User/ConfigActionsSection.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'ConfigActionsSection',
      setup: () => () => h('div', { class: 'config-actions-stub' }),
    }),
  }
})

vi.mock('@/components/ui', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    SectionCard: defineComponent({
      name: 'SectionCard',
      setup:
        (_, { slots }) =>
        () =>
          h('section', { class: 'section-card-stub' }, slots.default?.()),
    }),
  }
})

interface MockPanelGroup {
  name: string
  hints: Array<{ field: string; editable?: boolean }>
}

function createMockPanel(initial: {
  values?: Record<string, Record<string, unknown>>
  groups?: MockPanelGroup[]
}) {
  const locked = ref(false)
  const busy = ref(false)
  const values = ref<Record<string, Record<string, unknown>>>(initial.values ?? {})
  const groups = ref<MockPanelGroup[]>(initial.groups ?? [])
  const saveConfig = vi
    .fn<(changes: PluginUiChange[], phase?: 'draft' | 'commit') => Promise<PluginUiSaveResult>>()
    .mockResolvedValue({ ok: true })
  const panel = {
    mount: {
      pageId: 'user',
      entry: 'user.js',
      revision: 'rev1',
      activationId: 'act1',
      pluginName: 'demo',
      artifacts: { web: { entry: 'user.js', panelApi: 2, styles: [] } },
    },
    target: {
      kind: 'user',
      configUid: 'uid1',
      planId: null,
      scriptId: 's1',
      userId: 'u1',
    },
    surface: 'user',
    locale: computed(() => 'zh-CN'),
    locked: computed(() => locked.value),
    busy: computed(() => busy.value),
    values: computed(() => values.value),
    fieldErrors: computed(() => ({})),
    groups: computed(() => groups.value),
    configRevision: computed(() => 1),
    scriptType: computed(() => 'demo'),
    nativeSessionActive: computed(() => false),
    nativeSessionLoading: computed(() => false),
    translate: vi.fn(),
    t: vi.fn((k: string) => k),
    request: vi.fn(),
    saveConfig,
    runAction: vi.fn(),
    pickPath: vi.fn(),
    confirm: vi.fn(),
    notify: vi.fn(),
    onConfigReloaded: vi.fn(() => () => undefined),
    startNativeSession: vi.fn(),
    openScriptSettings: vi.fn(),
  } as unknown as PluginPanelContext
  return { panel, values, groups, saveConfig, locked, busy }
}

type Props = InstanceType<typeof ConfigSourceBlock>['$props']

function mountBlock(props: Props) {
  const view = testView(
    defineComponent({
      setup: () => () => h(ConfigSourceBlock, props),
    })
  )
  view.app.component(
    'AForm',
    defineComponent({
      setup:
        (_, { slots }) =>
        () =>
          h('form', slots.default?.()),
    })
  )
  view.mount()
  return view
}

function selector(view: ReturnType<typeof mountBlock>) {
  const node = view.all().find(el => el.props.class === 'mode-selector-stub')
  expect(node, 'mode selector stub').toBeDefined()
  return node!
}

describe('ConfigSourceBlock 绑定驱动的字段读写', () => {
  it('a) 绑定到非默认 group/field：change 后按绑定调用 saveConfig commit', async () => {
    const { panel, saveConfig } = createMockPanel({
      values: { Settings: { Mode: 'shared', Overlay: false } },
      groups: [{ name: 'Settings', hints: [{ field: 'Mode' }, { field: 'Overlay' }] }],
    })
    const view = mountBlock({
      panel,
      baseBinding: { group: 'Settings', field: 'Mode' },
      quickConfigBinding: { group: 'Settings', field: 'Overlay' },
    })
    const node = selector(view)
    expect(view.text(view.all().find(el => el.props.class === 'model-value')!)).toBe('shared')
    expect(view.text(view.all().find(el => el.props.class === 'quick-config')!)).toBe('false')

    await fire(
      node.children.find(child => child.props.class === 'emit-change')!,
      'onClick'
    )
    expect(saveConfig).toHaveBeenCalledTimes(1)
    expect(saveConfig).toHaveBeenCalledWith(
      [{ group: 'Settings', field: 'Mode', value: 'independent' }],
      'commit'
    )
  })

  it('b) 不传绑定：即使存在旧字段也不读取、不写入、不显示快速配置', async () => {
    const { panel, saveConfig } = createMockPanel({
      values: { Info: { Base: 'native', IfQuickConfig: true } },
      groups: [{ name: 'Info', hints: [{ field: 'IfQuickConfig' }] }],
    })
    const view = mountBlock({ panel })
    const node = selector(view)
    const modelValue = view.text(view.all().find(el => el.props.class === 'model-value')!)
    expect(modelValue).not.toBe('native')
    expect(modelValue).not.toBe('shared')
    expect(view.text(view.all().find(el => el.props.class === 'quick-config')!)).toBe('none')

    await fire(
      node.children.find(child => child.props.class === 'emit-change')!,
      'onClick'
    )
    await fire(
      node.children.find(child => child.props.class === 'emit-quick-config-change')!,
      'onClick'
    )
    expect(saveConfig).not.toHaveBeenCalled()
  })

  it('c) 传入绑定：读取现有值、按 hints 显示快速配置、写入走 commit', async () => {
    const { panel, saveConfig } = createMockPanel({
      values: { Info: { Base: 'independent', IfQuickConfig: true } },
      groups: [{ name: 'Info', hints: [{ field: 'IfQuickConfig' }] }],
    })
    const view = mountBlock({
      panel,
      baseBinding: { group: 'Info', field: 'Base' },
      quickConfigBinding: { group: 'Info', field: 'IfQuickConfig' },
    })
    const node = selector(view)
    expect(view.text(view.all().find(el => el.props.class === 'model-value')!)).toBe('independent')
    expect(view.text(view.all().find(el => el.props.class === 'quick-config')!)).toBe('true')

    await fire(
      node.children.find(child => child.props.class === 'emit-change')!,
      'onClick'
    )
    expect(saveConfig).toHaveBeenCalledWith(
      [{ group: 'Info', field: 'Base', value: 'independent' }],
      'commit'
    )

    await fire(
      node.children.find(child => child.props.class === 'emit-quick-config-change')!,
      'onClick'
    )
    expect(saveConfig).toHaveBeenCalledWith(
      [{ group: 'Info', field: 'IfQuickConfig', value: true }],
      'commit'
    )
  })

  it('d) 有 quickConfigBinding 但字段既不在 values 也不在 hints：不显示快速配置', () => {
    const { panel } = createMockPanel({
      values: { Info: { Base: 'shared' } },
      groups: [{ name: 'Info', hints: [{ field: 'Other' }] }],
    })
    const view = mountBlock({
      panel,
      baseBinding: { group: 'Info', field: 'Base' },
      quickConfigBinding: { group: 'Info', field: 'IfQuickConfig' },
    })
    expect(view.text(view.all().find(el => el.props.class === 'quick-config')!)).toBe('none')
  })
})
