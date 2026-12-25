import { describe, expect, it, vi } from 'vite-plus/test'
import { computed, createSSRApp, defineComponent, h, ref } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import Antd from 'ant-design-vue'
import type { PluginPanelContext } from '../contract'
import { createCustomControl } from '../pluginControls'
import { registerPanelWriter } from '../runtime/panelWriter'
import DeclarativeGroup from '../blocks/DeclarativeGroup.vue'
import BlueprintRenderer from './BlueprintRenderer.vue'
import { createHostRegistry, createPanelRegistry } from './registry'

vi.mock('@/platform/ui/DocLink.vue', () => ({ default: { render: () => null } }))

function makePanel(values: Record<string, Record<string, unknown>>) {
  const state = ref(values)
  const revision = ref(1)
  const saveConfig = vi.fn(
    async (changes: Array<{ group: string; field: string; value: unknown }>) => {
      for (const c of changes) {
        state.value = {
          ...state.value,
          [c.group]: { ...(state.value[c.group] ?? {}), [c.field]: c.value },
        }
      }
      revision.value += 1
      return { ok: true as const }
    }
  )
  const panel: PluginPanelContext = {
    mount: {
      pageId: 'test',
      pluginName: 'demo',
      revision: '1',
      activationId: 'act-1',
      artifacts: {},
      entry: 'test.js',
    },
    target: {
      kind: 'user',
      scriptId: 's1',
      userId: 'u1',
      planId: null,
      configUid: 'cfg-1',
    },
    surface: 'user',
    locale: computed(() => 'zh-CN'),
    locked: computed(() => false),
    busy: computed(() => false),
    values: computed(() => state.value),
    fieldErrors: computed(() => ({})),
    groups: computed(() => [
      {
        name: 'stage',
        hints: [
          { field: 'enabled', component: 'switch', editable: true },
          { field: 'target', component: 'input', widget: 'demo:stage-picker', editable: true },
        ],
      },
    ]),
    configRevision: computed(() => revision.value),
    scriptName: computed(() => 'Demo'),
    scriptType: computed(() => 'Demo'),
    hasBackupTargets: computed(() => false),
    nativeSessionActive: computed(() => false),
    nativeSessionLoading: computed(() => false),
    translate: keys => ({
      locale: 'zh-CN',
      revision: 1,
      messages: Object.fromEntries(keys.map(k => (typeof k === 'string' ? [k, k] : [k.key, k.key]))),
    }),
    t: key => key,
    request: vi.fn(async () => ({ ok: true, status: 200, data: {} })),
    saveConfig,
    runAction: vi.fn(async () => 'success' as const),
    pickPath: vi.fn(async () => ({ cancelled: true, path: null })),
    confirm: vi.fn(async () => ({ confirmed: true })),
    notify: vi.fn(),
    openPage: vi.fn(),
    back: vi.fn(),
    openExternal: vi.fn(),
    openScriptSettings: vi.fn(),
    startNativeSession: vi.fn(async () => {}),
    openRestoreModal: vi.fn(),
    onEvent: () => () => {},
    onConfigReloaded: () => () => {},
  }
  registerPanelWriter(panel, saveConfig, run => run())
  return { panel, state, saveConfig }
}

async function renderApp(root: ReturnType<typeof defineComponent>) {
  const app = createSSRApp(root)
  app.use(Antd)
  app.use(VueQueryPlugin, { queryClient: new QueryClient() })
  app.use(createI18n({ legacy: false, locale: 'zh-CN', messages: { 'zh-CN': {} } }))
  return renderToString(app)
}

describe('组件池与蓝图统一拼装', () => {
  it('子注册表继承宿主组件且不污染父级', () => {
    const HostBlock = defineComponent({ render: () => h('div', 'host') })
    const PluginControl = defineComponent({ render: () => h('div', 'plugin') })
    const host = createHostRegistry({ 'basic-info': HostBlock })
    const child = host.extend()
    child.registerControl('demo:picker', PluginControl)

    expect(child.resolveBlock('basic-info')).toBe(HostBlock)
    expect(child.resolveControl('demo:picker')).toBe(PluginControl)
    expect(host.has('demo:picker')).toBe(false)
    expect(() => child.registerBlock('Bad Name!', PluginControl)).toThrow()
  })

  it('defaultHostRegistry 包含 config-restore 等全部 9 个宿主区块', async () => {
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn() }) },
    })
    try {
      const { defaultHostRegistry } = await import('./hostBlocks')
      expect(defaultHostRegistry.names().sort()).toEqual([
        'basic-info',
        'config-restore',
        'config-source',
        'declarative-group',
        'execution-session',
        'game-binding',
        'notify',
        'script-hooks',
        'webhooks',
      ])
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('BlueprintRenderer 同页混装宿主区块、插件控件并遵守 showWhen', async () => {
    const HostSection = defineComponent({
      props: { panel: { type: Object, required: true } },
      setup() {
        return () => h('section', { class: 'host-section' }, 'HOST_BLOCK')
      },
    })
    let capturedOnCommit: ((value: string) => void) | undefined
    const InnerPicker = defineComponent({
      props: {
        modelValue: { type: String, default: '' },
        disabled: { type: Boolean, default: false },
      },
      emits: ['commit'],
      setup(props, { emit }) {
        capturedOnCommit = value => emit('commit', value)
        return () =>
          h('button', { class: 'plugin-picker', disabled: props.disabled }, `PICK:${props.modelValue}`)
      },
    })
    const WrappedPicker = createCustomControl({
      name: 'demo-stage-picker',
      component: InnerPicker,
      valueType: 'string',
    })

    const registry = createHostRegistry({ 'host-section': HostSection })
    registry.registerControl('demo:stage-picker', WrappedPicker)

    const { panel, state, saveConfig } = makePanel({
      stage: { enabled: false, target: '0-1' },
    })

    const nodes = [
      { use: 'host-section' },
      {
        use: 'demo:stage-picker',
        group: 'stage',
        field: 'target',
        showWhen: { 'stage.enabled': [true] },
      },
      { use: 'missing:widget' },
    ]

    const hiddenHtml = await renderApp(
      defineComponent({ setup: () => () => h(BlueprintRenderer, { panel, registry, nodes }) })
    )
    expect(hiddenHtml).toContain('HOST_BLOCK')
    expect(hiddenHtml).not.toContain('PICK:')
    expect(hiddenHtml).toContain('missing:widget')

    state.value = { stage: { enabled: true, target: '0-1' } }
    const shownHtml = await renderApp(
      defineComponent({ setup: () => () => h(BlueprintRenderer, { panel, registry, nodes }) })
    )
    expect(shownHtml).toContain('PICK:0-1')

    capturedOnCommit?.('1-7')
    await Promise.resolve()
    expect(saveConfig).toHaveBeenCalledWith(
      [{ group: 'stage', field: 'target', value: '1-7' }],
      'commit'
    )
  })

  it('DeclarativeGroup 按 hint.widget 调度注册表中的自定义控件', async () => {
    const InnerPicker = defineComponent({
      props: { modelValue: { type: String, default: '' } },
      setup(props) {
        return () => h('span', { class: 'declarative-custom' }, `CUSTOM:${props.modelValue}`)
      },
    })
    const registry = createPanelRegistry()
    registry.registerControl(
      'demo:stage-picker',
      createCustomControl({
        name: 'demo-stage-picker',
        component: InnerPicker,
        valueType: 'string',
      })
    )

    const { panel } = makePanel({
      stage: { enabled: true, target: '1-7' },
    })
    const html = await renderApp(
      defineComponent({
        setup: () => () => h(DeclarativeGroup, { panel, groups: ['stage'], registry }),
      })
    )
    expect(html).toContain('CUSTOM:1-7')
  })
})
