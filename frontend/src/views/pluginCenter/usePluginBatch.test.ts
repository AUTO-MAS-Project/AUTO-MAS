import { effectScope } from 'vue'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import type { PluginCatalogDocument } from '@/api'
import { usePluginBatch } from './usePluginBatch'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/services/websocket/connection', () => ({
  connectionState: () => ({ value: 'closed' }),
  onConnected: () => () => {},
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
    const row = (name: string, version: string) =>
      ({
        uid: 'uid-' + name,
        info: { plugin_name: name, version, package_name: name + '-dist' },
      }) as PluginCatalogDocument
    await batch.queueInstalls([row('install', '1.0')])
    await batch.queueInstalls([row('update', '2.0'), row('update-again', '3.0')])
    batch.queueUninstall('uninstall')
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
