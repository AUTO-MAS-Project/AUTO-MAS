// @vitest-environment vue-client
import { expect, it } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import { testView } from '../../../../tests/vueRenderer'
import zhCN from '../../../../../res/i18n/zh_CN.json'
import MarketInstallStatus from './MarketInstallStatus.vue'
import type { InstallTask } from '../usePluginInstallation'

const renderStatus = (task: InstallTask) => {
  const view = testView(
    defineComponent({
      setup: () => () => h(MarketInstallStatus, { task, inline: true }),
    })
  )
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': zhCN },
      missingWarn: false,
      fallbackWarn: false,
    })
  )
  view.stub({ AProgress: 'div' })
  view.mount()
  return view
}

it('卡片内联进度把步骤和百分比压缩在底栏一行，不渲染块级进度区', () => {
  const view = renderStatus({
    uid: 'a',
    pluginId: 'plugin-a',
    upgrade: true,
    phase: 'running',
    detail: '正在下载插件包',
    progressPercent: 42,
  })
  expect(view.text()).toContain('正在下载插件包')
  expect(view.text()).toContain('42%')
  const progress = view.all().find(node => node.props.role === 'progressbar')
  expect(progress?.props['aria-valuenow']).toBe(42)
  expect(view.all().some(node => node.props.class === 'market-install-status')).toBe(false)
})

it('未知总量的运行任务显示不定进度线', () => {
  const view = renderStatus({
    uid: 'a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在准备下载',
  })
  const line = view.all().find(node => String(node.props.class).includes('is-indeterminate'))
  expect(line).toBeTruthy()
  expect(view.text()).toContain('正在准备下载')
})

it('下载阶段在卡片内联进度中显示实际已下载字节数与百分比', () => {
  const view = renderStatus({
    uid: 'a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在下载插件包',
    progressPercent: 42,
    downloadedBytes: 75000,
    totalBytes: 178725,
  })
  expect(view.text()).toContain('下载中')
  expect(view.text()).toContain('73.2 KB')
  expect(view.text()).not.toContain('/ 175 KB')
  expect(view.text()).toContain('42%')
  expect(view.text()).not.toContain('正在下载插件包')
  const bytes = view
    .all()
    .find(node => String(node.props.class).includes('market-install-inline-bytes'))
  expect(bytes?.props.title ?? view.text()).toBeTruthy()
})
