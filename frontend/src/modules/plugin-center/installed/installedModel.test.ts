import { describe, expect, it } from 'vite-plus/test'
import type { InstalledPluginView, MarketEntryView } from '../pluginCenterModel'
import {
  batchDisableTargets,
  batchEnableTargets,
  batchUninstallTargets,
  batchUpdateTargets,
  canBatchSelect,
  installProgressPercent,
} from './installedModel'

const hint = (field: string, editable = true) => ({ field, editable })
const entry = (uid: string, editable = true) =>
  ({
    uid,
    kind: 'market',
    ui: { hints: { info: [hint('install', editable)] } },
    document: { uid },
  }) as unknown as MarketEntryView
const view = (overrides: Partial<InstalledPluginView> = {}) =>
  ({
    uid: 'a',
    pluginId: 'plugin-a',
    name: 'Plugin A',
    kind: 'installed',
    core: false,
    enabled: true,
    drift: null,
    binding: null,
    upgrade: null,
    ui: { hints: { info: [hint('disable')] } },
    ...overrides,
  }) as unknown as InstalledPluginView

describe('已安装页签批量管理', () => {
  it('核心插件和所有操作都不可执行的插件不允许勾选', () => {
    expect(canBatchSelect(view())).toBe(true)
    expect(canBatchSelect(view({ core: true }))).toBe(false)
    expect(canBatchSelect(view({ ui: { hints: { info: [] } }, upgrade: entry('a') }))).toBe(true)
    expect(
      canBatchSelect(
        view({
          ui: { hints: { info: [hint('disable', false)] } },
        })
      )
    ).toBe(false)
  })

  it('批量更新只包含可执行的升级项', () => {
    const targets = batchUpdateTargets([
      view({ uid: 'a', upgrade: entry('a') }),
      view({ uid: 'b', upgrade: entry('b', false) }),
      view({ uid: 'c' }),
    ])
    expect(targets.map(item => item.uid)).toEqual(['a'])
  })

  it('批量启用/停用按当前开关状态和可执行性筛选', () => {
    const disabled = view({
      uid: 'off',
      enabled: false,
      ui: { hints: { info: [hint('enable')] } },
    })
    const blockedDisable = view({
      uid: 'busy',
      enabled: true,
      ui: { hints: { info: [hint('disable', false)] } },
    })
    expect(batchEnableTargets([disabled, view()]).map(item => item.uid)).toEqual(['off'])
    expect(batchDisableTargets([view(), disabled, blockedDisable]).map(item => item.uid)).toEqual([
      'a',
    ])
  })

  it('批量卸载跳过核心、缺失发行包和不可卸载的插件', () => {
    const uninstall = (uid: string, editable = true) =>
      view({
        uid,
        pluginId: `plugin-${uid}`,
        ui: { hints: { info: [hint('uninstall', editable)] } },
      })
    expect(
      batchUninstallTargets([
        uninstall('a'),
        view({
          uid: 'core',
          pluginId: 'plugin-core',
          core: true,
          ui: { hints: { info: [hint('uninstall')] } },
        }),
        uninstall('locked', false),
        view({
          uid: 'removed',
          pluginId: 'plugin-removed',
          drift: 'package_removed',
          ui: { hints: { info: [hint('uninstall')] } },
        }),
      ]).map(item => item.uid)
    ).toEqual(['a'])
  })

  it('更新进度优先使用真实百分比，缺失时运行中走不定进度', () => {
    expect(installProgressPercent(null)).toBeUndefined()
    expect(installProgressPercent('queued')).toBeUndefined()
    expect(installProgressPercent('cancelled')).toBeUndefined()
    expect(installProgressPercent('running')).toBeUndefined()
    expect(installProgressPercent('running', 0)).toBe(0)
    expect(installProgressPercent('running', 64.4)).toBe(64)
    expect(installProgressPercent('running', 140)).toBe(100)
    expect(installProgressPercent('running', Number.NaN)).toBeUndefined()
    expect(installProgressPercent('waiting')).toBe(50)
    expect(installProgressPercent('restarting')).toBe(67)
    expect(installProgressPercent('recovering')).toBe(67)
    expect(installProgressPercent('succeeded')).toBe(100)
    expect(installProgressPercent('failed')).toBe(100)
  })
})
