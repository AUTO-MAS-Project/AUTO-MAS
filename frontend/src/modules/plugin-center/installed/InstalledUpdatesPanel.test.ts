// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../../tests/vueRenderer'
import zhCN from '../../../../../res/i18n/zh_CN.json'
import InstalledUpdatesPanel from './InstalledUpdatesPanel.vue'
import type { PluginUpdateView } from '../pluginCenterModel'

vi.mock('../usePluginCenter', () => ({
  usePluginCenter: () => ({
    installation: { taskOf: () => null, installBlocked: ref(false), cancel: vi.fn() },
    lock: { busy: ref(false) },
  }),
}))

const update = {
  entry: {
    uid: 'p1',
    pluginId: 'plugin-a',
    name: '示例插件',
    description: '示例说明',
    version: '2.0.0',
    official: true,
    ui: { hints: { info: [{ field: 'install', editable: true }] } },
    updateNotes: [{ version: '2.0.0', body: '- 修复已知问题' }],
    icon: { kind: 'initial', text: '示', tone: 'blue' },
  },
  installed: null,
  fromVersion: '1.0.0',
  toVersion: '2.0.0',
} as unknown as PluginUpdateView

it('更新详情可展开查看更新内容，单独的更新按钮仍可触发', async () => {
  const emitted: unknown[] = []
  const view = testView(
    defineComponent({
      setup() {
        return () =>
          h(InstalledUpdatesPanel, {
            updates: [update],
            onUpdate: (entry: unknown) => emitted.push(entry),
          })
      },
    })
  )
  view.stub({ AButton: 'button', AProgress: 'div', ATag: 'span' })
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': zhCN },
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  view.mount()
  expect(view.text()).toContain('示例插件')
  expect(view.text()).toContain('v1.0.0')
  expect(view.text()).toContain('v2.0.0')
  const detailNodes = view.all().filter(node => node.props.class === 'installed-update-detail')
  expect(detailNodes[0].style.display).toBe('none')
  const toggle = view.find('button', '查看更新内容')!
  await fire(toggle, 'onClick')
  expect(detailNodes[0].style.display).toBe('')
  const updateButton = view.find('button', '更新至 2.0.0')!
  await fire(updateButton, 'onClick')
  expect(emitted).toHaveLength(1)
})
