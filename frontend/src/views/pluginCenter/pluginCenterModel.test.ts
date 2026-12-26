import { describe, expect, it } from 'vite-plus/test'
import {
  PanelBinding,
  PluginState,
  type PluginCatalogGetOut,
  type PluginRegistryDocument,
  type PluginRegistryGetOut,
} from '@/api'
import {
  actionVisible,
  lifecycleAffected,
  lifecycleCascadeUsage,
  lifecycleDecision,
  matchesMarketFilter,
  matchesMarketTag,
  pluginUsage,
  toggleState,
  toInstalledViews,
  toMarketViews,
  updatableEntries,
  usageSegments,
  usageSourceState,
  type PluginModelContext,
  type PluginUsageSource,
} from './pluginCenterModel'

const providedScript = (scriptKey: string, planConfigType?: string) => ({
  scriptKey,
  scriptConfigType: `${scriptKey}Config`,
  userConfigType: `${scriptKey}UserConfig`,
  planConfigType,
  supportsDesktopSession: false,
  hasAccountField: false,
  hasPasswordField: false,
})
const maaRecord = {
  providedScript: providedScript('MAA', 'MaaPlanConfig'),
  iconPng: 'maaPng',
}
const family = {
  maafw_adapter: providedScript('MaaFW'),
  m9a_adapter: providedScript('M9A'),
  mss_adapter: providedScript('MSS', 'MSSPlanConfig'),
}
const familyRecords = Object.fromEntries(
  Object.entries(family).map(([id, script]) => [
    id,
    {
      info: { plugin_name: id },
      providedScript: script,
      disableImpact: ['scripts'],
    },
  ])
)
const familyIds = Object.keys(family)
const context = (texts: Record<string, string> = {}): PluginModelContext => ({
  appIcon: 'app.ico',
  texts: {
    text: (id, field) => texts[`${id}.${field}`],
    tags: () => undefined,
  },
})
const registry = (records: Record<string, object>): PluginRegistryGetOut => ({
  order: Object.keys(records).map(uid => ({ uid, type: 'PluginRecord' })),
  data: Object.fromEntries(
    Object.entries(records).map(([uid, value]) => [uid, { uid, ui: {}, ...value }])
  ),
})
const catalog = (records: Record<string, object>): PluginCatalogGetOut => ({
  order: Object.keys(records).map(uid => ({ uid, type: 'PluginMeta' })),
  data: Object.fromEntries(
    Object.entries(records).map(([uid, info]) => [uid, { uid, ui: {}, info }])
  ),
})
const installedOne = (info: object, extra: object = {}, ctx = context()) =>
  toInstalledViews(registry({ r1: { info, ...extra } }), [], ctx)[0]

describe('插件中心缺声明回落', () => {
  it('目录和注册表回读不同步时，不把旧说明挂到新版本或本地源码', () => {
    const info = {
      plugin_name: 'demo',
      package_name: 'auto-mas-demo',
      version: '2.0',
      installed_version: '1.0',
      changelog: [{ version: '1.0', body: 'old' }],
      changelog_versions: { installed: '1.0', target: '2.0', updates: [] },
    }
    const market = toMarketViews(catalog({ m1: info }), null, context())
    const notes = (version: string, source: string) =>
      toInstalledViews(
        registry({ r1: { info: { ...info, version, source } } }),
        market,
        context()
      )[0].releaseNotes
    expect(notes('1.0', 'installed')).toEqual(info.changelog)
    expect(notes('2.0', 'installed')).toEqual([])
    expect(notes('1.0', 'local')).toEqual([])
  })

  it('只有可信目录核对过的发行包显示发布方', () => {
    const market = toMarketViews(
      catalog({
        a: {
          plugin_name: 'maa_adapter',
          package_name: 'auto-mas-maa-adapter',
          publisher_organization: 'auto-mas',
        },
        b: {
          plugin_name: 'other',
          package_name: 'community-plugin',
          publisher_organization: 'community',
        },
        c: { plugin_name: 'unknown', package_name: 'another-plugin' },
      }),
      null,
      context()
    )
    expect(market.map(entry => entry.publisher)).toEqual(['official', 'thirdParty', null])
    const installed = toInstalledViews(
      registry({
        a: { info: { plugin_name: 'maa_adapter', package_name: 'copied-id', source: 'installed' } },
        b: {
          info: { plugin_name: 'other', package_name: 'community-plugin', source: 'installed' },
        },
        c: {
          info: { plugin_name: 'unknown', package_name: 'another-plugin', source: 'installed' },
        },
      }),
      market,
      context()
    )
    expect(installed.map(entry => entry.publisher)).toEqual([null, 'thirdParty', null])
  })
})

describe('插件中心用量与拦截', () => {
  const source = (state: PluginUsageSource['state']): PluginUsageSource => ({
    state,
    scripts: [
      { uid: 's1', name: '官服', scriptType: 'MAA', accounts: 3 },
      { uid: 's2', name: '其他', scriptType: 'General', accounts: 1 },
    ],
    planCounts: { MaaPlanConfig: 1 },
  })
  const maa = installedOne(
    { plugin_name: 'maa_adapter' },
    { ...maaRecord, disableImpact: ['scripts'] }
  )

  it('托管列表已加载才计数并据此拦截停用与卸载', () => {
    const usage = pluginUsage(maa, source('ready'))
    expect(usage).toMatchObject({ kind: 'counted', scriptCount: 1, accountCount: 3, planCount: 1 })
    expect(lifecycleDecision('disable', maa, usage)).toMatchObject({ kind: 'blockedInUse' })
    expect(lifecycleDecision('uninstall', maa, usage)).toMatchObject({ kind: 'blockedInUse' })
  })

  it('托管列表未加载或失败时一律先拦住，不当成没有托管', () => {
    for (const [state, reason] of [
      ['loading', 'loading'],
      ['error', 'failed'],
    ] as const) {
      const usage = pluginUsage(maa, source(state))
      expect(usageSegments(usage)).toEqual([])
      expect(lifecycleDecision('disable', maa, usage)).toEqual({ kind: 'blockedUnknown', reason })
      expect(lifecycleDecision('uninstall', maa, usage)).toEqual({ kind: 'blockedUnknown', reason })
    }
  })

  it('缓存里有旧托管列表但本次进入后还没取到时，停用和卸载被拦住', () => {
    expect(usageSourceState({ failed: false, current: false })).toBe('loading')
    expect(usageSourceState({ failed: false, current: true })).toBe('ready')
    expect(usageSourceState({ failed: true, current: true })).toBe('error')
    const stale = {
      ...source('ready'),
      scripts: [],
      state: usageSourceState({ failed: false, current: false }),
    }
    const usage = pluginUsage(maa, stale)
    expect(lifecycleDecision('disable', maa, usage)).toEqual({
      kind: 'blockedUnknown',
      reason: 'loading',
    })
    expect(lifecycleDecision('uninstall', maa, usage)).toEqual({
      kind: 'blockedUnknown',
      reason: 'loading',
    })
  })

  it('对不上托管类型但后端给了影响范围时，不计数，退回影响范围确认', () => {
    const thirdParty = installedOne({ plugin_name: 'ld_adapter' }, { disableImpact: ['games'] })
    expect(thirdParty.category).toBe('specialized')
    const usage = pluginUsage(thirdParty, source('error'))
    expect(usage).toEqual({ kind: 'impactOnly', scopes: ['games'] })
    expect(usageSegments(usage)).toEqual([])
    expect(lifecycleDecision('disable', thirdParty, usage)).toEqual({
      kind: 'confirm',
      scopes: ['games'],
    })
  })

  it('MFW、M9A、MSS 按托管拦截，服务插件的停用与卸载列出连带专项名下的托管和计划表', () => {
    const views = toInstalledViews(
      registry({
        ...familyRecords,
        runner: {
          info: { plugin_name: 'maafw_runner' },
          disableImpact: ['scripts', 'plans'],
          disableCascade: familyIds,
          uninstallCascade: familyIds,
        },
      }),
      [],
      context()
    )
    const usageSource: PluginUsageSource = {
      state: 'ready',
      scripts: ['MaaFW', 'M9A', 'MSS'].map(type => ({
        uid: type,
        name: `${type} 托管`,
        scriptType: type,
        accounts: 1,
      })),
      planCounts: { MSSPlanConfig: 2 },
    }
    const usageOf = (view: (typeof views)[number]) => pluginUsage(view, usageSource)
    const runner = views[3]
    for (const view of views.slice(0, 3)) {
      const usage = usageOf(view)
      expect(usage).toMatchObject({ kind: 'counted', scriptCount: 1 })
      expect(lifecycleDecision('disable', view, usage)).toMatchObject({ kind: 'blockedInUse' })
      expect(lifecycleDecision('uninstall', view, usage)).toMatchObject({ kind: 'blockedInUse' })
    }
    for (const action of ['disable', 'uninstall'] as const) {
      expect(lifecycleDecision(action, runner, usageOf(runner))).toMatchObject({ kind: 'confirm' })
      expect(lifecycleAffected(action, runner, views, usageOf)).toEqual({
        scripts: ['MaaFW 托管', 'M9A 托管', 'MSS 托管'],
        plans: 2,
      })
    }
  })

  it('服务插件连带的专项名下还有托管或计划表时，停用与卸载同样被拦住并列出专项与数量', () => {
    const views = toInstalledViews(
      registry({
        ...familyRecords,
        runner: {
          info: { plugin_name: 'maafw_runner' },
          disableImpact: ['scripts', 'plans'],
          disableCascade: familyIds,
          uninstallCascade: familyIds,
        },
      }),
      [],
      context()
    )
    const runner = views[3]
    const nameOf = (id: string) => views.find(view => view.pluginId === id)!.name
    const decide = (action: 'disable' | 'uninstall', usageSource: PluginUsageSource) => {
      const usageOf = (view: (typeof views)[number]) => pluginUsage(view, usageSource)
      return lifecycleDecision(
        action,
        runner,
        usageOf(runner),
        lifecycleCascadeUsage(action, runner, views, usageOf)
      )
    }
    const scripts = (types: string[]) =>
      types.map(type => ({ uid: type, name: `${type} 托管`, scriptType: type, accounts: 1 }))

    for (const action of ['disable', 'uninstall'] as const) {
      expect(
        decide(action, {
          state: 'ready',
          scripts: scripts(['MaaFW', 'M9A']),
          planCounts: { MSSPlanConfig: 2 },
        })
      ).toEqual({
        kind: 'blockedCascade',
        plugins: [
          { pluginId: 'maafw_adapter', name: nameOf('maafw_adapter'), scripts: 1, plans: 0 },
          { pluginId: 'm9a_adapter', name: nameOf('m9a_adapter'), scripts: 1, plans: 0 },
          // 名下只有计划表、没有托管的专项同样算在用。
          { pluginId: 'mss_adapter', name: nameOf('mss_adapter'), scripts: 0, plans: 2 },
        ],
      })
      // 连带范围里的专项名下都空着：照旧弹原来的确认。
      expect(
        decide(action, { state: 'ready', scripts: [], planCounts: { MSSPlanConfig: 0 } })
      ).toEqual({ kind: 'confirm', scopes: ['scripts', 'plans'] })
      // 用量还不知道时不当成空着。
      expect(decide(action, { state: 'loading', scripts: [], planCounts: null })).toEqual({
        kind: 'blockedUnknown',
        reason: 'loading',
      })
      expect(decide(action, { state: 'error', scripts: [], planCounts: null })).toEqual({
        kind: 'blockedUnknown',
        reason: 'failed',
      })
    }
    // 不在连带范围里的专项不算。
    const usageOf = (view: (typeof views)[number]) =>
      pluginUsage(view, { state: 'ready', scripts: scripts(['MaaFW']), planCounts: {} })
    expect(lifecycleCascadeUsage('disable', views[1], views, usageOf)).toEqual([])
  })
})

describe('插件中心版本与更新', () => {
  it('已安装版本缺失按未安装，是否可更新只看 update_available', () => {
    const market = toMarketViews(
      catalog({
        a: { plugin_name: 'a', version: '2.0' },
        b: { plugin_name: 'b', version: '2.0', installed_version: '1.0' },
        c: { plugin_name: 'c', version: '2.0', installed_version: '1.0', update_available: true },
      }),
      null,
      context()
    )
    expect(market.map(entry => [entry.installed, entry.updateAvailable])).toEqual([
      [false, false],
      [true, false],
      [true, true],
    ])
    expect(updatableEntries(market, []).map(item => [item.entry.uid, item.fromVersion])).toEqual([
      ['c', '1.0'],
    ])
  })
})

describe('从插件清单读取专项', () => {
  const adapter = {
    uid: 'adapter',
    info: { plugin_name: 'example_runner', state: PluginState.ENABLED },
    iconPng: 'examplePng',
    providedScript: {
      ...providedScript('ExampleRunner', 'ExamplePlanConfig'),
      blockSurfaces: ['user', 'plan'],
    },
    frontend: {
      revision: 'revision',
      activationId: 'active',
      diagnostics: [],
      pages: {
        edit: { web: { entry: 'edit.js', panelApi: 2 } },
        plan: { web: { entry: 'plan.js', panelApi: 2 } },
      },
      bindings: [
        { surface: PanelBinding.surface.SCRIPT, page: 'edit', scriptType: 'ExampleRunner' },
        { surface: PanelBinding.surface.PLAN, page: 'plan', planType: 'ExamplePlanConfig' },
      ],
    },
  } satisfies PluginRegistryDocument

  it.each([
    ['整页面板', adapter],
    ['局部面板', { ...adapter, frontend: { ...adapter.frontend, bindings: [] } }],
  ] as const)('%s的未知专项出现在市场筛选和已安装列表中，并统计计划表', (_surface, document) => {
    const records = registry({ adapter: document })
    const market = toMarketViews(catalog({ entry: adapter.info }), records, context())
    const [installed] = toInstalledViews(records, market, context())
    expect(market.filter(entry => matchesMarketFilter(entry, 'specialized'))).toHaveLength(1)
    expect(installed).toMatchObject({
      category: 'specialized',
      binding: { scriptType: 'ExampleRunner', planConfigType: 'ExamplePlanConfig' },
      icon: { kind: 'image', src: 'data:image/png;base64,examplePng' },
    })
    const usage = pluginUsage(installed, {
      state: 'ready',
      scripts: [{ uid: 'script', scriptType: 'ExampleRunner', name: '示例', accounts: 2 }],
      planCounts: { ExamplePlanConfig: 3 },
    })
    expect(usage).toMatchObject({ kind: 'counted', scriptCount: 1, accountCount: 2, planCount: 3 })
    expect(lifecycleDecision('disable', installed, usage)).toMatchObject({ kind: 'blockedInUse' })
  })
})

describe('插件中心按钮只读界面提示', () => {
  const hints = (...items: Array<[string, boolean]>) => ({
    ui: { hints: { info: items.map(([field, editable]) => ({ field, editable })) } },
  })

  it('启停开关的显隐、勾选与可点只看界面提示，不按运行状态推断', () => {
    const running = installedOne({ plugin_name: 'x', enabled: true, state: 'enabled' })
    expect(toggleState(running).visible).toBe(false)
    const disableable = installedOne({ plugin_name: 'x', enabled: false }, hints(['disable', true]))
    expect(toggleState(disableable)).toEqual({
      visible: true,
      checked: true,
      action: 'disable',
      editable: true,
    })
    const busy = installedOne({ plugin_name: 'x', enabled: true }, hints(['disable', false]))
    expect(toggleState(busy)).toMatchObject({ visible: true, checked: true, editable: false })
    expect(actionVisible(busy, 'uninstall')).toBe(false)
  })
})

describe('插件自身分类独立于启用状态及停用影响', () => {
  it.each([false, true])(
    '已加载的专项与扩展保持分类，市场保留真实作者标签（启用：%s）',
    enabled => {
      const c = catalog({
        script: { plugin_name: 'script', tags: ['专项'], installed_version: '1.0' },
        game: { plugin_name: 'game', tags: ['模拟器'], installed_version: '1.0' },
        tool: { plugin_name: 'tool', tags: ['工具'], installed_version: '1.0' },
        provider: { plugin_name: 'provider', tags: ['服务'], installed_version: '1.0' },
        uninstalled: { plugin_name: 'uninstalled', tags: ['专项'] },
      })
      const state = enabled ? 'enabled' : 'disabled'
      const r = registry({
        script: {
          info: { plugin_name: 'script', enabled, state },
          isAdapter: true,
          providedScript: enabled ? providedScript('MSS', 'MSSPlanConfig') : null,
          disableImpact: enabled ? ['scripts', 'plans'] : [],
        },
        game: {
          info: { plugin_name: 'game', enabled, state },
          isAdapter: true,
          disableImpact: enabled ? ['games'] : [],
        },
        tool: {
          info: { plugin_name: 'tool', enabled, state },
          isAdapter: false,
          disableImpact: enabled ? ['tools'] : [],
        },
        provider: {
          info: { plugin_name: 'provider', enabled, state },
          isAdapter: false,
          disableImpact: enabled ? ['scripts', 'plans'] : [],
          disableCascade: ['script'],
        },
      })
      const market = toMarketViews(c, r, context())
      const installed = toInstalledViews(r, market, context())
      expect(installed.map(view => view.category)).toEqual([
        'specialized',
        'specialized',
        'extension',
        'extension',
      ])
      expect(market.map(view => view.category)).toEqual([
        'specialized',
        'specialized',
        'extension',
        'extension',
        'extension',
      ])
      expect(
        market.filter(view => matchesMarketTag(view, '专项')).map(view => view.pluginId)
      ).toEqual(['script', 'uninstalled'])
      expect(installed[0].binding?.scriptType ?? null).toBe(enabled ? 'MSS' : null)
      expect(installed[2].disableImpact).toEqual(enabled ? ['tools'] : [])
      expect(installed[3].disableImpact).toEqual(enabled ? ['scripts', 'plans'] : [])
    }
  )

  it('未知分类兼容旧响应且核心、本地分组优先', () => {
    const views = toInstalledViews(
      registry({
        unknown: { info: { plugin_name: 'unknown' }, isAdapter: null },
        legacy: { info: { plugin_name: 'legacy' }, disableImpact: ['games'] },
        core: { info: { plugin_name: 'core', is_core: true }, isAdapter: true },
        local: { info: { plugin_name: 'local', source: 'local' }, isAdapter: true },
      }),
      [],
      context()
    )
    expect(views.map(view => view.category)).toEqual(['extension', 'specialized', 'core', 'local'])
  })
})
