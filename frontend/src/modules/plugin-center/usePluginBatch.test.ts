import { effectScope, shallowRef } from 'vue'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import type { PluginCatalogDocument } from '@/api'
import { useInstalledActions } from './installed/useInstalledActions'
import { pluginUsage, toInstalledViews, type InstalledPluginView } from './pluginCenterModel'
import { createPluginOperationLock } from './pluginOperationLock'
import { usePluginInstallation } from './usePluginInstallation'
import { usePluginBatch } from './usePluginBatch'

const connected = vi.hoisted(() => vi.fn((_callback: () => void) => () => {}))
const center = vi.hoisted(() => vi.fn())

vi.mock('./usePluginCenter', () => ({ usePluginCenter: center }))
vi.mock('@/core/navigation/navigateTo', () => ({ useNavigateTo: () => vi.fn() }))
vi.mock('@/shared/composables/useConfirm', () => ({ openConfirm: async () => false }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/core/websocket/connection', () => ({
  connectionState: () => ({ value: 'closed' }),
  onConnected: connected,
}))
afterEach(() => vi.unstubAllGlobals())

it.each(['ready', 'error'] as const)(
  '下游有计划或用量未知（%s）时，仍能一起预览上游卸载与下游升级，停用仍受保护',
  async state => {
    const preview = vi.fn(async input => structuredClone(input))
    vi.stubGlobal('window', {
      electronAPI: {
        pluginBatchStatus: async () => ({ available: true, snapshot: { phase: 'idle' } }),
        pluginBatchPreview: preview,
      },
    })
    const installed = toInstalledViews(
      {
        data: {
          provider: {
            uid: 'provider',
            info: { plugin_name: 'provider', source: 'installed' },
            ui: { hints: { info: [{ field: 'uninstall', editable: true }] } },
            uninstallCascade: ['consumer'],
            disableCascade: ['consumer'],
          },
          consumer: {
            uid: 'consumer',
            info: { plugin_name: 'consumer', source: 'installed' },
            providedScript: {
              scriptKey: 'example',
              scriptConfigType: 'ExampleConfig',
              userConfigType: 'ExampleUser',
              planConfigType: 'ExamplePlan',
              supportsDesktopSession: false,
              hasAccountField: false,
              hasPasswordField: false,
            },
          },
        },
      },
      [],
      { appIcon: '', texts: { text: () => undefined, tags: () => undefined } }
    )
    const provider = installed[0]
    const data = {
      installed: shallowRef(installed),
      reloadUsage: vi.fn(async () => {}),
      usageOf: (view: InstalledPluginView) =>
        pluginUsage(view, { state, scripts: [], planCounts: { ExamplePlan: 1 } }),
    }
    const scope = effectScope()
    try {
      const batch = scope.run(() =>
        usePluginBatch(
          async () => {},
          () => installed
        )
      )!
      center.mockReturnValue({ batch, data, lock: createPluginOperationLock() })
      const actions = scope.run(useInstalledActions)!
      for (const invalid of [
        { ...provider, pluginId: null },
        { ...provider, ui: undefined },
        { ...provider, drift: 'package_removed' as const },
      ]) {
        expect(await actions.request(invalid, 'uninstall')).toBe(false)
      }
      expect(batch.count.value).toBe(0)
      await batch.queueInstalls([
        {
          uid: 'update',
          info: { plugin_name: 'consumer', package_name: 'consumer', version: '2' },
        },
      ])
      expect(await actions.request(provider, 'uninstall')).toBe(true)
      expect(actions.guardDecision.value).toBeNull()
      expect(data.reloadUsage).not.toHaveBeenCalled()
      await batch.preview()
      expect(preview.mock.calls[0][0]).toEqual({
        installs: [
          { uid: 'update', pluginName: 'consumer', packageName: 'consumer', version: '2' },
        ],
        uninstalls: ['provider'],
      })
      expect(await actions.request(provider, 'disable')).toBe(false)
      expect(actions.guardDecision.value?.kind).toBe(
        state === 'ready' ? 'blockedCascade' : 'blockedUnknown'
      )
    } finally {
      scope.stop()
    }
  }
)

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
    await installation.installSequence([
      row('update', '2.0'),
      row('update-again', '3.0'),
      { uid: 'hidden' } as PluginCatalogDocument,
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
