import { describe, expect, it } from 'vite-plus/test'
import type { PluginCatalogGetOut, PluginRegistryGetOut } from '@/api'
import {
  toInstalledViews,
  toMarketViews,
  updatableEntries,
  type PluginModelContext,
} from '../pluginCenterModel'
import type { InstallTask } from '../usePluginInstallation'
import {
  batchUpdateState,
  restartTask,
  showsUpdateButton,
  upToDateCount,
  upToDateEntries,
  updatePhaseStatus,
} from './updatesModel'

const context: PluginModelContext = {
  appIcon: '',
  texts: { text: () => undefined, tags: () => undefined },
}
const install = (editable: boolean) => ({ hints: { info: [{ field: 'install', editable }] } })
const catalog = (records: Record<string, { info: object; ui?: object }>): PluginCatalogGetOut => ({
  order: Object.keys(records).map(uid => ({ uid, type: 'PluginMeta' })),
  data: Object.fromEntries(
    Object.entries(records).map(([uid, value]) => [uid, { uid, ui: value.ui ?? {}, ...value }])
  ),
})
const outdated = (id: string) => ({
  plugin_name: id,
  version: '2.0',
  installed_version: '1.0',
  update_available: true,
})
const task = (phase: InstallTask['phase']): InstallTask => ({
  uid: 'a',
  pluginId: 'a',
  upgrade: true,
  phase,
})

describe('更新页签', () => {
  const market = toMarketViews(
    catalog({
      a: { info: outdated('a'), ui: install(true) },
      latest: { info: { plugin_name: 'latest', version: '1.0', installed_version: '1.0' } },
      b: { info: outdated('b'), ui: install(false) },
      hidden: { info: outdated('hidden') },
      c: { info: outdated('c'), ui: install(true) },
      notInstalled: { info: { plugin_name: 'n', version: '1.0' } },
    }),
    null,
    context
  )
  const updates = updatableEntries(market, [])

  it('「全部更新」按目录顺序排队界面提示里有安装操作的条目，至少两项才出现', () => {
    const state = batchUpdateState(updates)
    expect(state.targets.map(entry => entry.uid)).toEqual(['a', 'b', 'c'])
    expect(state).toMatchObject({ visible: true, editable: true })
    expect(batchUpdateState(updates.filter(item => item.entry.uid === 'a')).visible).toBe(false)
    expect(batchUpdateState(updates.filter(item => item.entry.uid === 'b')).editable).toBe(false)
  })

  it('行内按钮：排队、进行中只显示阶段；没有任务、失败、完成后仍可更新时给按钮', () => {
    const [a] = updates.map(item => item.entry)
    expect(showsUpdateButton(a, null)).toBe(true)
    expect(showsUpdateButton(a, task('failed'))).toBe(true)
    for (const phase of ['queued', 'running', 'waiting'] as const)
      expect(showsUpdateButton(a, task(phase))).toBe(false)
    // 本次已更新成功、后端仍报可更新（又出了新版本）时要能再点。
    expect(showsUpdateButton(a, task('succeeded'))).toBe(true)
    const hidden = updates.find(item => item.entry.uid === 'hidden')!.entry
    expect(showsUpdateButton(hidden, null)).toBe(false)
  })

  it('阶段标签与重启提示只在对应阶段出现', () => {
    expect(updatePhaseStatus(null)).toBeNull()
    expect(updatePhaseStatus(task('running'))).toMatchObject({
      labelKey: 'core.plugins.installPhase.upgrading',
      tone: 'processing',
    })
    expect(updatePhaseStatus(task('failed'))?.tone).toBe('error')
    // 完成后还留在列表里的行只给按钮，不同时挂「已完成」。
    expect(updatePhaseStatus(task('succeeded'))).toBeNull()
    expect(restartTask(task('running'))).toBeNull()
    expect(restartTask(null)).toBeNull()
    for (const phase of ['waiting', 'restarting', 'recovering'] as const)
      expect(restartTask(task(phase))?.phase).toBe(phase)
  })

  it('「其余已是最新」只数已安装且无更新的条目', () => {
    expect(upToDateCount(market)).toBe(1)
    expect(upToDateCount([])).toBe(0)
  })

  it('「已是最新」列表只包含同一发行包真实安装且无更新的条目，不含纯本地、同 ID 本地源码覆盖或待更新插件', () => {
    const mixedMarket = toMarketViews(
      catalog({
        a: { info: { ...outdated('a'), package_name: 'auto-mas-a' }, ui: install(true) },
        latest: {
          info: {
            plugin_name: 'latest',
            package_name: 'auto-mas-latest',
            version: '1.0',
            installed_version: '1.0',
          },
        },
        override: {
          info: {
            plugin_name: 'shared_adapter',
            package_name: 'auto-mas-shared-adapter',
            version: '0.2',
            installed_version: '0.1',
            update_available: false,
          },
        },
        unknownSource: {
          info: {
            plugin_name: 'unknown_src',
            package_name: 'auto-mas-unknown-src',
            version: '1.0',
            installed_version: '1.0',
          },
        },
      }),
      null,
      context
    )
    const registry: PluginRegistryGetOut = {
      order: [
        { uid: 'r-a', type: 'PluginRecord' },
        { uid: 'r-latest', type: 'PluginRecord' },
        { uid: 'r-override', type: 'PluginRecord' },
        { uid: 'r-unknown', type: 'PluginRecord' },
        { uid: 'r-local', type: 'PluginRecord' },
      ],
      data: {
        'r-a': {
          uid: 'r-a',
          ui: {},
          info: {
            plugin_name: 'a',
            package_name: 'auto-mas-a',
            version: '1.0',
            source: 'installed',
          },
        },
        'r-latest': {
          uid: 'r-latest',
          ui: {},
          info: {
            plugin_name: 'latest',
            package_name: 'auto_mas_latest',
            display_name: '已安装最新版',
            version: '1.0',
            source: 'installed',
          },
        },
        'r-override': {
          uid: 'r-override',
          ui: {},
          info: {
            plugin_name: 'shared_adapter',
            package_name: 'auto-mas-shared-adapter',
            version: '0.1',
            is_local: true,
            source: 'local',
          },
        },
        'r-unknown': {
          uid: 'r-unknown',
          ui: {},
          info: {
            plugin_name: 'unknown_src',
            package_name: 'auto-mas-unknown-src',
            version: '1.0',
            source: '',
          },
        },
        'r-local': {
          uid: 'r-local',
          ui: {},
          info: { plugin_name: 'local_only', version: '0.1.0', is_local: true, source: 'local' },
        },
      },
    }
    const installed = toInstalledViews(registry, mixedMarket, context)
    const list = upToDateEntries(mixedMarket, installed)
    expect(list.map(item => [item.uid, item.name, item.version, item.view.kind])).toEqual([
      ['latest', '已安装最新版', '1.0', 'installed'],
    ])
  })
})
