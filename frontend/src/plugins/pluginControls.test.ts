// @vitest-environment vue-client
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import type { PluginPanelContext } from '@/composables/usePluginUiRuntime'
import { testView } from '../../tests/vueRenderer'
import { installPluginHostRuntime } from './installHostRuntime'
import {
  DEFAULT_DROPDOWN_LIST_HEIGHT,
  PluginControlContractError,
  createCustomControl,
  resolvePluginPopupContainer,
} from './pluginControls'

function createMockPanel(): {
  panel: PluginPanelContext
  saveConfig: ReturnType<typeof vi.fn>
} {
  const locked = ref(false)
  const busy = ref(false)
  const values = ref<Record<string, Record<string, unknown>>>({
    General: { Stage: '1-7', Count: 3 },
  })
  const saveConfig = vi.fn().mockResolvedValue({ ok: true })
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
        ],
      },
    ]),
    configRevision: computed(() => 1),
    translate: vi.fn(),
    t: vi.fn((k: string) => k),
    request: vi.fn(),
    saveConfig,
    runAction: vi.fn(),
    pickPath: vi.fn(),
    confirm: vi.fn(),
    notify: vi.fn(),
    onConfigReloaded: vi.fn(() => () => undefined),
  } as unknown as PluginPanelContext
  return { panel, saveConfig }
}

afterEach(() => {
  delete (globalThis as { __AUTO_MAS_HOST__?: unknown }).__AUTO_MAS_HOST__
})

describe('pluginControls 自定义控件与下拉锚点契约', () => {
  it('installPluginHostRuntime 暴露统一的 controls 命名空间', () => {
    installPluginHostRuntime()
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

  it('包裹自定义控件、透传下拉上限与容器，并严格校验保存输出类型', async () => {
    const bridge: { emitUpdate?: (val: unknown) => void } = {}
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
        return () => h('span', { 'data-inner': '1' }, String(props.modelValue ?? ''))
      },
    })
    const Wrapped = createCustomControl({
      name: 'stage_picker',
      component: Inner,
      valueType: 'string',
      validateValue: value => typeof value === 'string' && value.length > 0,
    })

    const { panel, saveConfig } = createMockPanel()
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
      const wrapper = view.find('div')
      expect(wrapper?.props['data-mas-plugin-control']).toBe('stage_picker')
      expect(receivedListHeight).toBe(DEFAULT_DROPDOWN_LIST_HEIGHT)
      expect(view.text()).toBe('1-7')

      bridge.emitUpdate?.('CE-6')
      await nextTick()
      expect(saveConfig).toHaveBeenCalledWith(
        [{ group: 'General', field: 'Stage', value: 'CE-6' }],
        'draft'
      )

      bridge.emitUpdate?.(12345)
      await nextTick()
      expect(contractErrors.at(-1)?.code).toBe('UI_CONTROL_VALUE_TYPE_MISMATCH')
      expect(saveConfig).toHaveBeenCalledTimes(1)

      bridge.emitUpdate?.('')
      await nextTick()
      expect(contractErrors.at(-1)?.code).toBe('UI_CONTROL_VALIDATION_FAILED')
      expect(saveConfig).toHaveBeenCalledTimes(1)
    } finally {
      view.app.unmount()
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
