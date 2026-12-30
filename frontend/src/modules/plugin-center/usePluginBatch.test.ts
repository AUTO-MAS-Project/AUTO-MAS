import { effectScope } from 'vue'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import type { PluginCatalogDocument } from '@/api'
import type { PluginBatchSnapshot } from '../../../electron/services/runtime/pluginConflictReport'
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
    const row = (name: string, version: string) =>
      ({
        ui: { hints: { info: [{ field: 'install', editable: true }] } },
        uid: 'uid-' + name,
        info: { plugin_name: name, version, package_name: name + '-dist' },
      }) as PluginCatalogDocument
    await batch.queueInstalls([row('install', '1.0')])
    await batch.queueInstalls([
      row('update', '2.0'),
      row('update-again', '3.0'),
    ])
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

it('普通安装自动检查并确认，成功时不打开批量面板', async () => {
  let snapshot: PluginBatchSnapshot = { phase: 'idle' }
  const confirm = vi.fn(async () => {
    snapshot = { phase: 'done', operationId: 'op-1' }
  })
  const preview = vi.fn(async (selection: PluginBatchSnapshot['selection']) => {
    snapshot = {
      phase: 'confirm',
      operationId: 'op-1',
      selection,
      plan: {
        operationId: 'op-1',
        choices: [],
        changes: { lockSha256: 'lock-1', uninstalls: [], resolved: [] },
      },
    } as PluginBatchSnapshot
    return snapshot
  })
  vi.stubGlobal('window', {
    electronAPI: {
      pluginBatchStatus: async () => ({ available: true, snapshot }),
      pluginBatchPreview: preview,
      pluginBatchConfirm: confirm,
      onPluginBatch: () => () => {},
    },
  })
  const scope = effectScope()
  try {
    const batch = scope.run(() => usePluginBatch(async () => {}))!
    const result = await batch.runDirect({
      installs: [{ uid: 'uid-demo', pluginName: 'demo', packageName: 'demo-dist', version: '1.0' }],
      uninstalls: [],
    })
    expect(preview).toHaveBeenCalledOnce()
    expect(confirm).toHaveBeenCalledWith('op-1', 'lock-1', 'wait')
    expect(result.phase).toBe('done')
    expect(batch.open.value).toBe(false)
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
