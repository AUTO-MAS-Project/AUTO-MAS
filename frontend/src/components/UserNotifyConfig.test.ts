// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { h } from 'vue'
import { createI18n } from 'vue-i18n'
import { testView } from '../../tests/vueRenderer'
import UserNotifyConfig from './UserNotifyConfig.vue'

vi.mock('@/components/blocks/internal/WebhookManager.vue', () => ({
  default: { render: () => null },
}))
vi.mock('@/components/ui', () => ({
  SectionCard: {
    inheritAttrs: false,
    setup: (_: unknown, { slots }: { slots: { default?: () => unknown } }) => slots.default,
  },
}))

it('omits rows without labels and does not reserve space for a missing hint', () => {
  const view = testView({
    setup: () => () => h(UserNotifyConfig, { modelValue: {}, showInventory: true }),
  })
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'ja-JP',
      fallbackLocale: ['en-US', 'zh-CN'],
      missingWarn: false,
      fallbackWarn: false,
      messages: {
        'ja-JP': {},
        'en-US': {
          plugins: {
            maaend_adapter: {
              edit: {
                maaEndImsNotify: 'Inventory',
                maaEndPullCountNotifyHint: 'Orphaned hint',
                maaEndStandaloneNotifyEnable: 'Standalone',
              },
            },
          },
        },
        'zh-CN': {
          plugins: {
            maaend_adapter: {
              edit: {
                maaEndStandaloneNotifyHint: 'Standalone hint',
              },
            },
          },
        },
      },
    })
  )
  view.stub({
    ASwitch: 'switch',
    ATooltip: 'span',
    ASelect: 'select',
    AFormItem: 'div',
    AInput: 'input',
    AInputPassword: 'input',
  })
  view.mount()
  try {
    const rows = view.all().filter(node => node.props.class === 'notify-channel-item')
    expect(rows.map(row => view.text(row).trim())).toEqual([
      'Inventory',
      'StandaloneStandalone hint',
    ])
    expect(view.all().filter(node => node.tag === 'switch')).toHaveLength(2)
    expect(view.all(rows[0]).some(node => node.props.class === 'notify-channel-config')).toBe(false)
  } finally {
    view.app.unmount()
  }
})
