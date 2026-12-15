import { beforeEach, afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { createSSRApp, h } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import Antd from 'ant-design-vue'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import type { ComponentHint } from '@/api'
import zhCN from '../../../../res/i18n/zh_CN.json'
import DeclarativeForm from './DeclarativeForm.vue'

vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))
beforeEach(() => vi.stubGlobal('window', {}))
afterEach(() => vi.unstubAllGlobals())

async function render(
  hints: ComponentHint[],
  values: Record<string, unknown> = {},
  extraGroups: Array<{ name: string; hints: ComponentHint[] }> = []
) {
  const client = new QueryClient()
  const app = createSSRApp(() =>
    h(DeclarativeForm, {
      groups: [{ name: 'info', hints }, ...extraGroups],
      values: { info: values },
      uid: 'account',
      namespace: 'plugins.demo.config',
      scope: 'user',
      userInfoPreset: true,
    })
  )
  app
    .use(Antd)
    .use(VueQueryPlugin, { queryClient: client })
    .use(
      createI18n({
        legacy: false,
        locale: 'zh-CN',
        messages: {
          'zh-CN': {
            ...zhCN,
            'plugins.demo.config.info.if_script_before_task.label': '前置脚本',
            'plugins.demo.config.info.if_script_after_task.label': '后置脚本',
            'plugins.demo.config.info.script_hooks.label': '前后置脚本',
            ...Object.fromEntries(
              ['name', 'id', 'notes'].map(field => [
                `plugins.demo.config.info.${field}.label`,
                field,
              ])
            ),
          },
        },
        missingWarn: false,
      })
    )
  try {
    return await renderToString(app)
  } finally {
    client.clear()
  }
}

describe('默认账号表单预设', () => {
  it('来源与覆写严格显示声明选项，并保留原卡片与生效说明', async () => {
    const html = await render(
      [
        { field: 'mode', component: 'select', options: [{ value: 'native' }] },
        { field: 'if_quick_config', component: 'select', options: [{ value: false }] },
      ],
      { mode: 'native', if_quick_config: false }
    )
    expect(html.match(/class="config-mode-option(?: |")/g)).toHaveLength(2)
    expect(html).toContain('直接使用外部脚本的原生配置')
    expect(html).not.toContain('>共享配置</span>')
    expect(html).not.toContain('>独立配置</span>')
    expect(html).not.toContain('>覆写常规配置</span>')
  })

  it('删除来源不补造来源或生效语义，删除覆写不补造开关，两者都删则整块隐藏', async () => {
    const overlayOnly = await render([{ field: 'if_quick_config', component: 'switch' }], {
      if_quick_config: true,
    })
    expect(overlayOnly.match(/class="config-mode-option(?: |")/g)).toHaveLength(2)
    expect(overlayOnly).not.toContain('config-effective-title')
    const sourceOnly = await render([{ field: 'mode', options: [{ value: 'shared' }] }], {
      mode: 'shared',
    })
    expect(sourceOnly.match(/class="config-mode-option(?: |")/g)).toHaveLength(1)
    expect(sourceOnly).not.toContain('overlay-config-form-item')
    expect(await render([{ field: 'name' }])).not.toContain('account-config-source')
  })

  it('前后置脚本按固定字段成组，缺失的后置字段不补造控件', async () => {
    const html = await render(
      [
        { field: 'if_script_before_task', component: 'switch' },
        { field: 'script_before_task', component: 'path', editable: false },
      ],
      { if_script_before_task: true, script_before_task: 'before.cmd' }
    )
    expect(html).toContain('user-script-hooks')
    expect(html).toContain('before.cmd')
    expect(html).toContain('前置脚本')
    expect(html).not.toContain('aria-label="后置脚本"')
    expect(html).not.toContain('account-info-row')
    expect(html.indexOf('</section>')).toBeLessThan(html.indexOf('user-script-hooks'))
  })

  it('前后置脚本保持在任务配置之后、通知设置之前，不插入基本信息区域', async () => {
    const html = await render(
      [
        { field: 'name' },
        { field: 'if_script_before_task', component: 'switch' },
        { field: 'script_before_task', component: 'path' },
      ],
      {},
      [
        { name: 'task', hints: [{ field: 'TaskMarker' }] },
        { name: 'notify', hints: [{ field: 'NotifyMarker' }] },
      ]
    )
    expect(html.indexOf('aria-label="TaskMarker"')).toBeLessThan(html.indexOf('user-script-hooks'))
    expect(html.indexOf('user-script-hooks')).toBeLessThan(
      html.indexOf('aria-label="NotifyMarker"')
    )
  })

  it('保留首行与凭据行，附加字段放备注前，空行不占位', async () => {
    const html = await render([
      { field: 'notes', component: 'textarea' },
      { field: 'extra' },
      { field: 'tags' },
      { field: 'name' },
      { field: 'id' },
    ])
    expect(html.match(/class="[^"]*\baccount-info-row\b[^"]*"/g)).toHaveLength(3)
    expect(html.match(/class="config-field-grid"/g)).toHaveLength(1)
    expect(html.indexOf('aria-label="name"')).toBeLessThan(html.indexOf('aria-label="id"'))
    expect(html.indexOf('aria-label="id"')).toBeLessThan(html.indexOf('aria-label="extra"'))
    expect(html.indexOf('aria-label="extra"')).toBeLessThan(html.indexOf('aria-label="notes"'))
    expect(html).toMatch(/aria-label="notes"[\s\S]*?<textarea/)
    expect(html).not.toContain('aria-label="password"')
    expect(html).not.toContain('aria-label="tags"')
    const removed = await render([{ field: 'notes' }])
    expect(removed.match(/class="[^"]*\baccount-info-row\b[^"]*"/g)).toHaveLength(1)
  })

  it('备注按后端控件声明渲染，不凭字段名强制为多行文本', async () => {
    const html = await render([{ field: 'notes', component: 'input' }])
    expect(html).toContain('declarative-control--input')
    expect(html).not.toContain('<textarea')
  })
})
