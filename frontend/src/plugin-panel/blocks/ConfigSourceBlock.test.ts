// @vitest-environment vue-client
import { describe, expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, ref } from 'vue'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import type { ComponentHint } from '@/api'
import type {
  PluginPanelContext,
  PluginUiChange,
  PluginUiSaveResult,
} from '@/plugin-panel/runtime/usePluginUiRuntime'
import { fire, testView } from '../../../tests/vueRenderer'
import ConfigSourceBlock from './ConfigSourceBlock.vue'

vi.mock('vue-i18n', async () => {
  const { ref } = await import('vue')
  return { useI18n: () => ({ t: (key: string) => key, locale: ref('zh-CN') }) }
})

vi.mock('@/plugin-panel/widgets/GeneralConfigModeSelector.vue', async () => {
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

vi.mock('@/shared/ui', async () => {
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
  hints: ComponentHint[]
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
  view.app.use(VueQueryPlugin, { queryClient: new QueryClient() })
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
      values: { Settings: { mode: 'shared', Overlay: false } },
      groups: [
        {
          name: 'Settings',
          hints: [
            {
              field: 'mode',
              component: 'select',
              options: [{ value: 'shared' }, { value: 'independent' }],
            },
            { field: 'Overlay', component: 'switch' },
          ],
        },
      ],
    })
    const view = mountBlock({
      panel,
      baseBinding: { group: 'Settings', field: 'mode' },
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
      [{ group: 'Settings', field: 'mode', value: 'independent' }],
      'commit'
    )
  })

  it('b) 不传绑定：即使存在旧字段也不读取、不写入、不显示快速配置', async () => {
    const { panel, saveConfig } = createMockPanel({
      values: { info: { mode: 'native', if_quick_config: true } },
      groups: [{ name: 'info', hints: [{ field: 'if_quick_config' }] }],
    })
    const view = mountBlock({ panel })
    expect(view.all().find(el => el.props.class === 'mode-selector-stub')).toBeUndefined()
    expect(saveConfig).not.toHaveBeenCalled()
  })

  it('即时切换来源失败时显示返回的原因', async () => {
    const { panel, saveConfig } = createMockPanel({
      values: { info: { mode: 'shared' } },
      groups: [
        {
          name: 'info',
          hints: [
            {
              field: 'mode',
              component: 'select',
              options: [{ value: 'shared' }, { value: 'independent' }],
            },
          ],
        },
      ],
    })
    saveConfig.mockResolvedValueOnce({ ok: false, code: 'stale_config', message: '配置已刷新' })
    const view = mountBlock({ panel, baseBinding: { group: 'info', field: 'mode' } })
    try {
      await fire(
        selector(view).children.find(child => child.props.class === 'emit-change')!,
        'onClick'
      )
      expect(panel.notify).toHaveBeenCalledExactlyOnceWith('error', '配置已刷新')
    } finally {
      view.app.unmount()
    }
  })
})
