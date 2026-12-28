// @vitest-environment vue-client
import { expect, it, vi } from 'vite-plus/test'
import { defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import messages from '../../../../electron/services/localRdpMessages.json'
import type { LocalRdpComponentStatus } from '../../../../electron/services/localRdpProtocol'
import { fire, testView } from '../../../../tests/vueRenderer'
import LocalRdpComponentCard from './LocalRdpComponentCard.vue'

const notice = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }))
vi.mock('ant-design-vue', () => ({ message: notice }))
vi.mock('@/shared/ui', () => ({
  SettingRow: defineComponent(
    (_, { slots }) =>
      () =>
        h('section', slots.default?.())
  ),
}))

function mountCard(
  invoke: ReturnType<typeof vi.fn>,
  onInstalled = vi.fn(),
  onProgress?: (cb: (p: unknown) => void) => () => void,
  onStatus?: (cb: (s: unknown) => void) => () => void
) {
  vi.stubGlobal('window', {
    electronAPI: {
      localRdp: invoke,
      ...(onProgress ? { onLocalRdpComponentProgress: onProgress } : {}),
      ...(onStatus ? { onLocalRdpComponentStatus: onStatus } : {}),
    },
  })
  const view = testView(
    defineComponent(
      () => () =>
        h(LocalRdpComponentCard, {
          active: true,
          supported: true,
          localMode: true,
          busy: false,
          onInstalled,
        })
    )
  )
  view.app.use(
    createI18n({
      legacy: false,
      locale: 'zh-CN',
      messages: { 'zh-CN': { bootstrap: { localRdp: messages['zh-CN'] } } },
    })
  )
  view.stub({
    'a-tag': 'tag',
    'a-button': 'button',
    'a-progress': 'progress',
  })
  view.app.component(
    'AAlert',
    defineComponent({
      props: { message: { type: String, default: '' }, type: { type: String, default: '' } },
      setup: props => () => h('alert', { type: props.type }, props.message),
    })
  )
  view.mount()
  return view
}

it('组件缺失时展示下载按钮，下载完成后通知父组件复检', async () => {
  const missing: LocalRdpComponentStatus = {
    status: 'missing',
    requiredVersion: 'v0.1.0',
    installedVersion: null,
    devLocked: false,
    filesReady: false,
    localRdpReady: false,
    rdpWrapperReady: false,
    downloading: false,
  }
  const ready: LocalRdpComponentStatus = {
    ...missing,
    status: 'ready',
    installedVersion: 'v0.1.0',
    filesReady: true,
    localRdpReady: true,
    rdpWrapperReady: true,
  }
  const invoke = vi.fn(async (action: string) => (action === 'downloadComponent' ? ready : missing))
  const onInstalled = vi.fn()
  const view = mountCard(invoke, onInstalled)
  try {
    await vi.waitFor(() => expect(view.find('button', '下载组件')).toBeDefined())
    expect(view.text(view.find('tag'))).toContain('未下载')
    await fire(view.find('button', '下载组件')!, 'onClick')
    await vi.waitFor(() => expect(onInstalled).toHaveBeenCalledTimes(1))
    expect(view.text(view.find('tag'))).toContain('已就绪')
    expect(view.find('button', '下载组件')).toBeUndefined()
    expect(view.find('button', '重新下载')).toBeDefined()
    expect(notice.success).toHaveBeenCalledWith(messages['zh-CN'].component.downloadSucceeded)
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('组件版本过旧时展示更新按钮，开发端标记生效时隐藏下载按钮', async () => {
  const outdated: LocalRdpComponentStatus = {
    status: 'outdated',
    requiredVersion: 'v0.2.0',
    installedVersion: 'v0.1.0',
    devLocked: false,
    filesReady: true,
    localRdpReady: true,
    rdpWrapperReady: true,
    downloading: false,
  }
  const view1 = mountCard(vi.fn(async () => outdated))
  try {
    await vi.waitFor(() => expect(view1.find('button', '更新组件')).toBeDefined())
    expect(view1.text(view1.find('alert'))).toContain('v0.1.0')
    expect(view1.text(view1.find('alert'))).toContain('v0.2.0')
  } finally {
    view1.app.unmount()
    vi.unstubAllGlobals()
  }

  const devStatus: LocalRdpComponentStatus = {
    status: 'dev',
    requiredVersion: 'v0.2.0',
    installedVersion: null,
    devLocked: true,
    devReason: 'env',
    filesReady: true,
    localRdpReady: true,
    rdpWrapperReady: true,
    downloading: false,
  }
  const view2 = mountCard(vi.fn(async () => devStatus))
  try {
    await vi.waitFor(() => expect(view2.find('tag', '开发模式（已锁定）')).toBeDefined())
    expect(view2.find('button', '下载组件')).toBeUndefined()
    expect(view2.find('button', '更新组件')).toBeUndefined()
    expect(view2.text(view2.find('alert'))).toContain('开发端标记')
  } finally {
    view2.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('下载期间卸载并重新挂载卡片时，收到终态广播后收敛为已就绪并通知复检', async () => {
  const missing: LocalRdpComponentStatus = {
    status: 'missing',
    requiredVersion: 'v0.1.0',
    installedVersion: null,
    devLocked: false,
    filesReady: false,
    localRdpReady: false,
    rdpWrapperReady: false,
    downloading: false,
  }
  const installing: LocalRdpComponentStatus = {
    ...missing,
    downloading: true,
    progress: {
      phase: 'installing',
      version: 'v0.1.0',
      loadedBytes: 100,
      totalBytes: 100,
      percent: 100,
    },
  }
  const ready: LocalRdpComponentStatus = {
    ...missing,
    status: 'ready',
    installedVersion: 'v0.1.0',
    filesReady: true,
    localRdpReady: true,
    rdpWrapperReady: true,
    downloading: false,
  }

  let resolveDownload!: (status: LocalRdpComponentStatus) => void
  const progressListeners = new Set<(p: unknown) => void>()
  const statusListeners = new Set<(s: unknown) => void>()
  const onProgress = (cb: (p: unknown) => void) => {
    progressListeners.add(cb)
    return () => progressListeners.delete(cb)
  }
  const onStatus = (cb: (s: unknown) => void) => {
    statusListeners.add(cb)
    return () => statusListeners.delete(cb)
  }

  let currentStatus = missing
  const invoke = vi.fn((action: string) => {
    if (action === 'downloadComponent') {
      currentStatus = installing
      return new Promise<LocalRdpComponentStatus>(resolve => {
        resolveDownload = resolve
      })
    }
    return Promise.resolve(currentStatus)
  })

  const onInstalledOld = vi.fn()
  const oldView = mountCard(invoke, onInstalledOld, onProgress, onStatus)
  await vi.waitFor(() => expect(oldView.find('button', '下载组件')).toBeDefined())
  void fire(oldView.find('button', '下载组件')!, 'onClick')
  await Promise.resolve()
  oldView.app.unmount()

  const onInstalledNew = vi.fn()
  const newView = mountCard(invoke, onInstalledNew, onProgress, onStatus)
  try {
    await vi.waitFor(() => expect(newView.find('button', '取消下载')).toBeDefined())
    expect(newView.text()).toContain('正在安装组件')

    currentStatus = ready
    resolveDownload(ready)
    for (const listener of statusListeners) listener({ ...ready, outcome: 'installed' })

    await vi.waitFor(() => expect(newView.find('button', '重新下载')).toBeDefined())
    expect(newView.find('button', '取消下载')).toBeUndefined()
    expect(newView.text()).not.toContain('正在安装组件')
    expect(newView.text(newView.find('tag'))).toContain('已就绪')
    expect(onInstalledNew).toHaveBeenCalledTimes(1)
    expect(onInstalledOld).not.toHaveBeenCalled()
  } finally {
    newView.app.unmount()
    vi.unstubAllGlobals()
  }
})

it('重挂后取消重新下载时保留已就绪状态，不触发安装复检', async () => {
  const ready = {
    status: 'ready',
    requiredVersion: 'v0.1.0',
    installedVersion: 'v0.1.0',
    filesReady: true,
    localRdpReady: true,
    rdpWrapperReady: true,
    devLocked: false,
    downloading: false,
  }
  const invoke = vi.fn(async () => ({ ...ready, downloading: true }))
  const installed = vi.fn()
  let notify!: (event: unknown) => void
  const view = mountCard(invoke, installed, undefined, callback => {
    notify = callback
    return () => {}
  })
  try {
    await vi.waitFor(() => expect(view.find('button', '取消下载')).toBeDefined())
    await fire(view.find('button', '取消下载')!, 'onClick')
    notify({ ...ready, outcome: 'cancelled' })
    await vi.waitFor(() => expect(view.find('button', '重新下载')).toBeDefined())
    expect(view.find('button', '取消下载')).toBeUndefined()
    expect(installed).not.toHaveBeenCalled()
  } finally {
    view.app.unmount()
    vi.unstubAllGlobals()
  }
})
