import { createSSRApp, h } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { describe, expect, it } from 'vite-plus/test'
import OptionCapsule from './OptionCapsule.vue'

describe('OptionCapsule', () => {
  it('renders radiogroup semantics, active state, badge, and single-option disabled lock', async () => {
    const app = createSSRApp({
      render: () =>
        h(OptionCapsule, {
          value: 'main',
          block: true,
          ariaLabel: '运行位置',
          options: [
            { label: '主会话', value: 'main', badge: '推荐' },
            { label: '桌面分身', value: 'desktop', disabled: true, hint: '当前环境不可用' },
          ],
        }),
    })

    const html = await renderToString(app)
    expect(html).toContain('role="radiogroup"')
    expect(html).toContain('aria-label="运行位置"')
    expect(html).toContain('ui-option-capsule--block')
    expect(html).toContain('aria-checked="true"')
    expect(html).toContain('推荐')
    expect(html).toContain('ui-option-capsule__item--opt-disabled')
    expect(html).toContain('disabled')
  })

  it('keeps an enabled choice tabbable when the saved choice is disabled', async () => {
    const html = await renderToString(
      createSSRApp({
        render: () =>
          h(OptionCapsule, {
            value: 'desktop',
            options: [
              { label: '主会话', value: 'main' },
              { label: '桌面分身', value: 'desktop', disabled: true },
            ],
          }),
      })
    )
    expect(html).toMatch(/aria-checked="false" tabindex="0"[^>]* title="主会话"/)
    expect(html).toMatch(/aria-checked="true" tabindex="-1" disabled[^>]* title="桌面分身"/)
  })

  it('renders locked whole-control disabled state and subtle table variant', async () => {
    const app = createSSRApp({
      render: () =>
        h(OptionCapsule, {
          value: 'DailyFirst',
          disabled: true,
          size: 'small',
          variant: 'subtle',
          options: [
            { label: '从不', value: 'Never' },
            { label: '每日首次', value: 'DailyFirst' },
          ],
        }),
    })

    const html = await renderToString(app)
    expect(html).toContain('ui-option-capsule--disabled')
    expect(html).toContain('ui-option-capsule--small')
    expect(html).toContain('ui-option-capsule--subtle')
    expect(html).toContain('aria-disabled="true"')
    expect(html).toContain('ui-option-capsule__lock')
  })
})
