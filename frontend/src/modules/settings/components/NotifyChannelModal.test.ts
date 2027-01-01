// @vitest-environment vue-client
import { describe, expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, nextTick, reactive } from 'vue'
import type { NotifyChannelOut } from '@/api/models/NotifyChannelOut'
import { testView } from '../../../../tests/vueRenderer'
import type { ClawBindingState } from './ClawBinding.vue'
import NotifyChannelModal from './NotifyChannelModal.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: { value: 'zh-CN' } }),
}))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('@/core/runtime/openExternal', () => ({ handleExternalLink: vi.fn() }))
vi.mock('@/core/plugins/usePluginScriptTypes', () => ({
  usePluginRegistry: () => ({ data: { value: null }, refetch: vi.fn() }),
}))
vi.mock('@/core/plugins/pluginScriptTypes', () => ({
  compatibleWheel: () => null,
  indexPluginScriptTypes: () => ({ notificationPanels: new Map() }),
}))
vi.mock('@/core/plugins/usePluginSettingsDraft', () => ({
  usePluginSettingsDraft: () => ({
    values: { Notify: {} },
    reset: vi.fn(),
    update: vi.fn(),
    snapshot: () => ({ Notify: {} }),
    patch: () => ({ Notify: {} }),
    commit: vi.fn(),
    discardField: vi.fn(),
  }),
}))
vi.mock('@/plugin-panel/runtime/PluginUiMount.vue', () => ({
  default: defineComponent({
    setup: () => () => h('div'),
  }),
}))
vi.mock('@/plugin-panel/widgets/WebhookManager.vue', () => ({
  default: defineComponent({
    setup: () => () => h('div'),
  }),
}))
vi.mock('@/shared/ui/AppModal.vue', () => ({
  default: defineComponent({
    props: ['open'],
    setup:
      (props, { slots }) =>
      () =>
        props.open ? h('section', slots.default?.()) : null,
  }),
}))
vi.mock('./ClawBinding.vue', () => ({
  default: defineComponent({
    props: ['binding'],
    setup: () => () => h('div'),
  }),
}))
vi.mock('./NotifyFieldRenderer.vue', () => ({
  default: defineComponent({
    setup: () => () => h('div'),
  }),
}))
vi.mock('./notifyChannelIcons', () => ({
  channelIcon: () => () => h('i'),
  channelIconColor: () => '',
}))

const channel: NotifyChannelOut = {
  key: 'openclaw-qq',
  nameKey: 'core.setting.notify.openclawQqSection',
  descKey: 'core.setting.notify.openclawQqTip',
  group: 'builtin',
  order: 1,
  kind: 'fields',
  customBlock: 'claw:qq',
  enableField: ['Notify', 'IfOpenClawQQ'],
  fields: { global: [] },
}

describe('NotifyChannelModal', () => {
  it('凭据错误时开关保持实际开启状态并允许关闭，关闭状态下仍不能直接开启', async () => {
    const values = reactive<Record<string, unknown>>({ IfOpenClawQQ: true })
    const save = vi.fn().mockResolvedValue(true)
    const binding = reactive({
      status: {
        enabled: true,
        connected: false,
        state: 'error',
        message: 'QQ 官方机器人凭据无效：invalid appid or secret',
      },
      statusLoading: false,
      unbinding: false,
    }) as unknown as ClawBindingState
    let switchProps: {
      checked?: boolean
      disabled?: boolean
      onChange?: (value: boolean) => void
    } = {}
    const view = testView(
      defineComponent({
        setup: () => () =>
          h(NotifyChannelModal, {
            configUid: 'config-1',
            open: true,
            channel,
            values,
            save,
            saveGroup: vi.fn(),
            clawBinding: binding,
          }),
      })
    )
    view.app.component(
      'ASwitch',
      defineComponent({
        props: ['checked', 'disabled', 'loading'],
        emits: ['change'],
        setup(props, { emit }) {
          return () => {
            switchProps = {
              checked: props.checked,
              disabled: props.disabled,
              onChange: value => emit('change', value),
            }
            return h('button')
          }
        },
      })
    )
    view.app.component('ATag', defineComponent({ setup: () => () => h('span') }))
    view.mount()
    try {
      await nextTick()
      expect(switchProps.checked).toBe(true)
      expect(switchProps.disabled).toBe(false)

      switchProps.onChange?.(false)
      await nextTick()
      await Promise.resolve()
      expect(save).toHaveBeenCalledWith('Notify', 'IfOpenClawQQ', false)

      values.IfOpenClawQQ = false
      await nextTick()
      expect(switchProps.checked).toBe(false)
      expect(switchProps.disabled).toBe(true)
    } finally {
      view.app.unmount()
    }
  })
})
