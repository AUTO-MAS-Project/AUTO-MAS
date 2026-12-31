import { effectScope } from 'vue'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import type { PluginCatalogDocument } from '@/api'
import { usePluginInstallation } from './usePluginInstallation'
import { usePluginBatch } from './usePluginBatch'

const connected = vi.hoisted(() => vi.fn((_callback: () => void) => () => {}))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/core/websocket/connection', () => ({
  connectionState: () => ({ value: 'closed' }),
  onConnected: connected,
}))
afterEach(() => vi.unstubAllGlobals())

it('一个预览发送普通 IPC 值，包含市场安装、全部更新以及已装页的卸载', async () => {
  const preview = vi.fn(async input => structuredClone(input))
  vi.stubGlobal('window', {
    electronAPI: {
      pluginBatchStatus: async () => ({ available: true, snapshot: { phase: 'idle' } }),
      pluginBatchPreview: preview,
    },
  })
  const scope = effectScope()
  try {
    const batch = scope.run(() => usePluginBatch(async () => {}))!
    const installation = usePluginInstallation(batch, () => false)
    const row = (name: string, version: string) =>
      ({
        ui: { hints: { info: [{ field: 'install', editable: true }] } },
        uid: 'uid-' + name,
        info: { plugin_name: name, version, package_name: name + '-dist' },
      }) as PluginCatalogDocument
    await installation.install(row('install', '1.0'))
    await installation.installSequence([row('update', '2.0'), row('update-again', '3.0'), {uid: 'hidden'} as PluginCatalogDocument])
    await batch.queueUninstall('uninstall')
    await batch.preview()
    expect(preview).toHaveBeenCalledTimes(1)
    await expect(preview.mock.results[0].value).resolves.toEqual({
      installs: [
        { uid: 'uid-install', pluginName: 'install', packageName: 'install-dist', version: '1.0' },
        { uid: 'uid-update', pluginName: 'update', packageName: 'update-dist', version: '2.0' },
        {
          uid: 'uid-update-again',
          pluginName: 'update-again',
          packageName: 'update-again-dist',
          version: '3.0',
        },
      ],
      uninstalls: ['uninstall'],
    })
  } finally {
    scope.stop()
  }
})

it('同号结案后复用新后端连接刷新已安装列表，不依赖逐包结果', async () => {
  const onBatch = vi.fn(
    (_update: (state: { phase: 'done'; operationId: string }) => void) => () => {}
  )
  const reload = vi.fn(async () => {})
  vi.stubGlobal('window', {
    electronAPI: {
      pluginBatchStatus: async () => ({ available: true, snapshot: { phase: 'idle' } }),
      onPluginBatch: onBatch,
    },
  })
  const scope = effectScope()
  try {
    const batch = scope.run(() => usePluginBatch(reload))!
    await batch.enabled()
    onBatch.mock.calls[0][0]({ phase: 'done', operationId: 'same-batch' })
    expect(batch.state.value).toEqual({ phase: 'done', operationId: 'same-batch' })
    expect(reload).not.toHaveBeenCalled()
    connected.mock.calls.at(-1)![0]()
    expect(reload).toHaveBeenCalledOnce()
  } finally {
    scope.stop()
  }
})

it('撤销一个共享来源后重试预览仍携带剩余授权，主动安装同名插件时撤销授权', async () => {
  const preview = vi.fn(async input => structuredClone(input))
  vi.stubGlobal('window', {
    electronAPI: {
      pluginBatchStatus: async () => ({
        available: true,
        snapshot: {
          phase: 'failed',
          report: {
            choices: [
              { pluginName: 'a', dependents: ['c'] },
              { pluginName: 'b', dependents: ['c'] },
              { pluginName: 'c', dependents: [] },
            ],
          },
          selection: { installs: [], uninstalls: ['a', 'b'], allowedCascade: ['c'] },
        },
      }),
      pluginBatchPreview: preview,
    },
  })
  const scope = effectScope()
  try {
    const batch = scope.run(() => usePluginBatch(async () => {}))!
    await batch.enabled()
    batch.remove('a')
    await batch.queueUninstall('d')
    await batch.preview()
    expect(preview.mock.calls[0][0]).toEqual({
      installs: [],
      uninstalls: ['b', 'd'],
      allowedCascade: ['c'],
    })
    await batch.queueInstalls([
      {
        uid: 'uid-c',
        info: { plugin_name: 'c', package_name: 'c-pkg', version: '2.0' },
      } as PluginCatalogDocument,
    ])
    await batch.preview()
    expect(preview.mock.calls[1][0].allowedCascade).toBeUndefined()
  } finally {
    scope.stop()
  }
})

it('preserves a preferred source across draft edits and omits it for Auto', async () => {
  const preview = vi.fn(async input => structuredClone(input))
  vi.stubGlobal('window', {
    electronAPI: {
      pluginBatchStatus: async () => ({ available: true, snapshot: { phase: 'idle' } }),
      pluginBatchPreview: preview,
    },
  })
  const scope = effectScope()
  try {
    const batch = scope.run(() => usePluginBatch(async () => {}))!
    await batch.enabled()
    await batch.queueUninstall('old')
    batch.setPreferredPackageSource('aliyun')
    await batch.queueUninstall('other')
    batch.remove('old')
    await batch.preview()
    expect(preview.mock.calls[0][0]).toEqual({
      installs: [],
      uninstalls: ['other'],
      preferredPackageSource: 'aliyun',
    })
    batch.setPreferredPackageSource(undefined)
    await batch.preview()
    expect(preview.mock.calls[1][0]).toEqual({ installs: [], uninstalls: ['other'] })
  } finally {
    scope.stop()
  }
})
