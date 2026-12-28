import { describe, expect, it, vi } from 'vite-plus/test'
import { computed, createSSRApp, h } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import Antd from 'ant-design-vue'
import type { PluginPanelContext } from '@/plugin-panel/runtime/usePluginUiRuntime'
import zhCN from '../../../../res/i18n/zh_CN.json'
import DeclarativeGroup from './DeclarativeGroup.vue'

vi.mock('@/core/ui/DocLink.vue', () => ({ default: { render: () => null } }))

async function render(surface: 'user' | 'script') {
  const panel = {
    surface,
    mount: { pluginName: 'demo' },
    target: { configUid: 'u' },
    groups: computed(() => [
      {
        name: 'info',
        hints: [
          { field: 'notes', component: 'textarea' },
          { field: 'Extra' },
          { field: 'name' },
          { field: 'mode', component: 'select', options: [{ value: 'shared' }] },
          { field: 'if_quick_config', component: 'switch' },
        ],
      },
    ]),
    values: computed(() => ({
      info: {
        name: 'example',
        Extra: 'before-note',
        notes: 'note',
        mode: 'shared',
        supported_modes: ['ScriptConfig', 'ScriptView'],
        if_quick_config: true,
      },
    })),
    fieldErrors: computed(() => ({})),
    locked: computed(() => false),
    busy: computed(() => false),
    scriptType: computed(() => 'Demo'),
    nativeSessionActive: computed(() => false),
    nativeSessionLoading: computed(() => false),
  } as unknown as PluginPanelContext
  const client = new QueryClient()
  const app = createSSRApp(() => h(DeclarativeGroup, { panel, groups: ['info'] }))
  app
    .use(Antd)
    .use(VueQueryPlugin, { queryClient: client })
    .use(
      createI18n({
        legacy: false,
        locale: 'zh-CN',
        missingWarn: false,
        fallbackWarn: false,
        messages: { 'zh-CN': { ...zhCN, 'plugins.demo.config.info.Extra.label': '附加项' } },
      })
    )
  try {
    return await renderToString(app)
  } finally {
    client.clear()
  }
}

describe('插件页面中的动态 Info 分组', () => {
  it('账号面复用预设，将新增字段放在备注前并保留来源与覆写卡片', async () => {
    const html = await render('user')
    expect(html).toContain('account-info-preset')
    expect(html.indexOf('before-note')).toBeLessThan(html.indexOf('>note</textarea>'))
    expect(html.match(/class="config-mode-option(?: |")/g)).toHaveLength(3)
    expect(html).toContain('共享基础配置 + 本账号的覆写')
    expect(html.indexOf('配置文件来源')).toBeGreaterThan(html.indexOf('>note</textarea>'))
    expect(html.indexOf('配置管理方式')).toBeGreaterThan(html.indexOf('配置文件来源'))
    expect(html).not.toContain('打开 Demo 配置界面')
    expect(html).not.toContain('查看配置')
    expect(html).not.toContain('编辑托管设置')
  })
  it('托管面的同名分组仍使用普通动态布局', async () => {
    const html = await render('script')
    expect(html).not.toContain('account-info-preset')
    expect(html).toContain('config-field-grid')
    expect(html).toMatch(/aria-label="notes" style="--config-field-span:24;/)
    expect(html).toMatch(/aria-label="mode" style="--config-field-span:8;/)
    expect(html).toMatch(/aria-label="if_quick_config" style="--config-field-span:6;/)
  })
})
