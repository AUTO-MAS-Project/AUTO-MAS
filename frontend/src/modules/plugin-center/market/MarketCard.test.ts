// @vitest-environment vue-client
import { expect, it } from 'vite-plus/test'
import { defineComponent, h, nextTick, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { fire, testView } from '../../../../tests/vueRenderer'
import zhCN from '../../../../../res/i18n/zh_CN.json'
import MarketCard from './MarketCard.vue'
import type { InstallTask } from '../usePluginInstallation'
import type { MarketEntryView } from '../pluginCenterModel'

const makeEntry = (overrides: Partial<MarketEntryView> = {}): MarketEntryView =>
  ({
    kind: 'market',
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    name: '测试插件',
    description: '测试插件描述',
    version: '1.0.0',
    author: '测试作者',
    license: null,
    tags: ['专项', '蔚蓝档案'],
    primaryTagId: 'special',
    packageName: 'auto-mas-plugin-a',
    links: [],
    dependencies: [],
    official: true,
    publisher: 'official',
    category: 'other',
    icon: { kind: 'generic', tone: 'neutral' },
    binding: null,
    ui: { hints: { info: [{ field: 'install', editable: true }] } } as never,
    releaseNotes: [],
    updateNotes: [],
    installedNotes: [],
    installedVersion: null,
    installed: false,
    updateAvailable: false,
    sizeBytes: 1024,
    totalDownloads: 12,
    document: {},
    ...overrides,
  }) as unknown as MarketEntryView

const renderCard = (task: InstallTask | null = null, entry = makeEntry()) => {
  const events = { install: 0, cancel: 0, details: 0 }
  const view = testView(
    defineComponent({
      setup: () => () =>
        h(MarketCard, {
          entry,
          task,
          busy: false,
          onInstall: () => events.install++,
          onCancel: () => events.cancel++,
          onDetails: () => events.details++,
        }),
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
  view.stub({ ATag: 'span' })
  view.mount()
  return { view, events }
}

const textOf = (view: ReturnType<typeof testView>, className: string) => {
  const node = view.all().find(item => String(item.props.class).includes(className))
  return node ? view.text(node) : ''
}

const actionButtons = (view: ReturnType<typeof testView>) =>
  view.all().filter(node => node.tag === 'button')

it('未安装时保留标签和普通安装按钮', async () => {
  const { view, events } = renderCard()
  expect(textOf(view, 'market-card-footer')).toContain('专项')
  expect(textOf(view, 'market-card-footer')).toContain('蔚蓝档案')
  const button = actionButtons(view)[0]
  expect(String(button.props.class)).toContain('is-install')
  expect(String(button.props.class)).not.toContain('is-progress')
  expect(textOf(view, 'market-action-label')).toBe('安装')
  await fire(button, 'onClick')
  expect(events.install).toBe(1)
  expect(events.cancel).toBe(0)
})

it('安装中隐藏标签、按钮独占整行并转为白底蓝色填充进度', async () => {
  const { view, events } = renderCard({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在下载插件包',
    progressPercent: 42,
    downloadedBytes: 75000,
    totalBytes: 178725,
  })
  const footer = view.all().find(node => String(node.props.class).includes('market-card-footer'))
  expect(String(footer?.props.class)).toContain('is-progress')
  expect(textOf(view, 'market-card-footer-tags')).toContain('蔚蓝档案')
  const buttons = actionButtons(view)
  expect(buttons).toHaveLength(1)
  const button = buttons[0]
  expect(String(button.props.class)).toContain('is-progress')
  expect(String(button.props.class)).not.toContain('is-cancel')
  expect((button.props.style as Record<string, string>)['--market-progress']).toBe('42%')
  expect(textOf(view, 'market-progress-content--base')).toBe('下载中73.2 KB42%')
  expect(
    view
      .all()
      .some(
        node =>
          String(node.props.class).includes('market-progress-content--filled') &&
          node.props['aria-hidden'] === 'true'
      )
  ).toBe(true)
  await fire(button, 'onClick')
  expect(events.cancel).toBe(1)
  expect(events.install).toBe(0)
})

it('取消中或不可取消阶段按钮禁用且不会触发取消', async () => {
  const cancelling = renderCard({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在下载插件包',
    progressPercent: 20,
    cancelling: true,
  })
  const cancellingButton = actionButtons(cancelling.view)[0]
  expect(cancellingButton.props.disabled).toBe(true)
  expect(textOf(cancelling.view, 'market-progress-content--base')).toContain('正在取消安装')
  await fire(cancellingButton, 'onClick')
  expect(cancelling.events.cancel).toBe(0)

  const restarting = renderCard({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'restarting',
  })
  const restartingButton = actionButtons(restarting.view)[0]
  expect(restartingButton.props.disabled).toBe(true)
  expect((restartingButton.props.style as Record<string, string>)['--market-progress']).toBe('67%')
  await fire(restartingButton, 'onClick')
  expect(restarting.events.cancel).toBe(0)
})

it('排队中用不定进度动画占满整行按钮且不显示百分比', async () => {
  const { view, events } = renderCard({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'queued',
  })
  const button = actionButtons(view)[0]
  expect(String(button.props.class)).toContain('is-indeterminate')
  const content = textOf(view, 'market-progress-content--base')
  expect(content).toContain('排队中')
  expect(content).not.toContain('%')
  expect(button.props.disabled).toBe(false)
  await fire(button, 'onClick')
  expect(events.cancel).toBe(1)
})

it('取消后恢复标签与普通安装按钮', () => {
  const { view } = renderCard({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'cancelled',
  })
  const footer = view.all().find(node => String(node.props.class).includes('market-card-footer'))
  expect(String(footer?.props.class)).not.toContain('is-progress')
  expect(actionButtons(view)).toHaveLength(1)
  const button = actionButtons(view)[0]
  expect(String(button.props.class)).toContain('is-install')
  expect(textOf(view, 'market-card-footer')).toContain('蔚蓝档案')
})

it('进度百分比来自统一任务源，阶段空档与取消等待期间保持当前显示', async () => {
  const task = ref<InstallTask>({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在下载候选环境依赖',
    progressPercent: 42,
    downloadedBytes: 75000,
    totalBytes: 178725,
  })
  const view = testView(
    defineComponent({
      setup: () => () => h(MarketCard, { entry: makeEntry(), task: task.value, busy: false }),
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
  view.stub({ ATag: 'span' })
  view.mount()
  const progressOf = () =>
    (actionButtons(view)[0].props.style as Record<string, string>)['--market-progress']
  const buttonClass = () => String(actionButtons(view)[0].props.class)
  expect(progressOf()).toBe('42%')

  // 原始百分比的空档由任务源做峰值保持；组件自身只认统一口径，空档回退为不确定态。
  task.value = { ...task.value, progressPercent: null, downloadedBytes: null, totalBytes: null }
  await nextTick()
  expect(progressOf()).toBe('0%')
  expect(buttonClass()).toContain('is-indeterminate')

  task.value = { ...task.value, progressPercent: 88 }
  await nextTick()
  expect(progressOf()).toBe('88%')
  expect(buttonClass()).not.toContain('is-indeterminate')

  task.value = { ...task.value, phase: 'restarting', progressPercent: null }
  await nextTick()
  expect(progressOf()).toBe('67%')

  task.value = { ...task.value, phase: 'running', progressPercent: 88, cancelling: true }
  await nextTick()
  expect(progressOf()).toBe('88%')
  expect(textOf(view, 'market-progress-content--base')).toContain('正在取消安装')

  task.value = { ...task.value, phase: 'cancelled', cancelling: false, progressPercent: null }
  await nextTick()
  task.value = { ...task.value, phase: 'running', progressPercent: 10, cancelling: false }
  await nextTick()
  expect(progressOf()).toBe('10%')
})

it('可更新的插件在名称旁显示红色状态点', () => {
  const updatable = renderCard(null, makeEntry({ installed: true, updateAvailable: true }))
  expect(
    updatable.view.all().filter(node => String(node.props.class).includes('plugin-update-dot'))
  ).toHaveLength(1)

  const current = renderCard(null, makeEntry({ installed: true, updateAvailable: false }))
  expect(
    current.view.all().filter(node => String(node.props.class).includes('plugin-update-dot'))
  ).toHaveLength(0)
})

it('真实字节进度开始上报后不倒退，继续推进时更新百分比并显示字节数', async () => {
  const task = ref<InstallTask>({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在准备并核验候选环境',
    progressPercent: 12,
    downloadedBytes: null,
    totalBytes: null,
  })
  const view = testView(
    defineComponent({
      setup: () => () => h(MarketCard, { entry: makeEntry(), task: task.value, busy: false }),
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
  view.stub({ ATag: 'span' })
  view.mount()
  const progressOf = () =>
    (actionButtons(view)[0].props.style as Record<string, string>)['--market-progress']
  expect(progressOf()).toBe('12%')

  task.value = {
    ...task.value,
    detail: '正在下载候选环境依赖',
    progressPercent: 12,
    downloadedBytes: 16384,
    totalBytes: 141671255,
  }
  await nextTick()
  expect(progressOf()).toBe('12%')
  expect(textOf(view, 'market-progress-content--base')).toContain('16 KB')

  task.value = { ...task.value, progressPercent: 35, downloadedBytes: 50000000 }
  await nextTick()
  expect(progressOf()).toBe('35%')
})

it('取消退出动画期间保留最后一次进度内容，不回写成已取消', async () => {
  const task = ref<InstallTask>({
    uid: 'plugin-a',
    pluginId: 'plugin-a',
    upgrade: false,
    phase: 'running',
    detail: '正在下载插件包',
    progressPercent: 42,
    downloadedBytes: 75000,
    totalBytes: 178725,
  })
  const view = testView(
    defineComponent({
      setup: () => () => h(MarketCard, { entry: makeEntry(), task: task.value, busy: false }),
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
  view.stub({ ATag: 'span' })
  view.mount()
  expect(textOf(view, 'market-progress-label')).toBe('下载中')

  task.value = { ...task.value, phase: 'cancelled' }
  await nextTick()
  const button = actionButtons(view)[0]
  expect(String(button.props.class)).toContain('is-install')
  expect(String(button.props.class)).not.toContain('is-progress')
  expect(textOf(view, 'market-progress-label')).toBe('下载中')
  expect(textOf(view, 'market-progress-bytes')).toBe('73.2 KB')
})
