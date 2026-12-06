import { describe, expect, it } from 'vite-plus/test'
import {
  PanelBinding,
  PluginState,
  type PluginCatalogGetOut,
  type PluginRegistryDocument,
  type PluginRegistryGetOut,
} from '@/api'
import {
  PLUGIN_ICON_TONES,
  actionVisible,
  detailFieldKeys,
  featuredMarketEntries,
  groupInstalled,
  joinSegments,
  lifecycleAffected,
  lifecycleCascadeUsage,
  lifecycleDecision,
  marketAction,
  marketColumnCount,
  matchesInstalledCategory,
  matchesInstalledFilter,
  matchesInstalledStatus,
  matchesMarketCategory,
  matchesMarketFilter,
  matchesSearch,
  pluginSettingsGroups,
  pluginStatus,
  pluginUsage,
  resolveMarketCategory,
  toggleState,
  toInstalledViews,
  toMarketViews,
  updatableEntries,
  updateActionLabel,
  usageSegments,
  usageSourceState,
  usesInlineToggle,
  type PluginModelContext,
  type PluginUsageSource,
} from './pluginCenterModel'

const providedScript = (scriptKey: string, planConfigType?: string) => ({
  scriptKey,
  scriptConfigType: `${scriptKey}Config`,
  userConfigType: `${scriptKey}UserConfig`,
  planConfigType,
  supportsGameBinding: false,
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

  it('名称依次取插件词条、注册表显示名、插件标识、条目 uid', () => {
    const ctx = context({ 'demo.display_name': '词条名' })
    expect(installedOne({ plugin_name: 'demo', display_name: '注册名' }, {}, ctx).name).toBe(
      '词条名'
    )
    expect(installedOne({ plugin_name: 'demo', display_name: '注册名' }).name).toBe('注册名')
    expect(installedOne({ plugin_name: 'demo', display_name: '  ' }).name).toBe('demo')
    expect(installedOne({}).name).toBe('r1')
  })

  it('装着的版本没声明显示名时，取市场目录里同一插件的名称', () => {
    const market = toMarketViews(
      catalog({ m1: { plugin_name: 'demo', display_name: '目录名' }, m2: { plugin_name: 'bare' } }),
      null,
      context()
    )
    const name = (info: object) =>
      toInstalledViews(registry({ r1: { info } }), market, context())[0].name
    // 后端在没声明时拿插件标识当显示名，这种不算声明。
    expect(name({ plugin_name: 'demo', display_name: 'demo' })).toBe('目录名')
    expect(name({ plugin_name: 'demo' })).toBe('目录名')
    expect(name({ plugin_name: 'demo', display_name: '注册名' })).toBe('注册名')
    // 目录条目自己也没有名称时仍回落到插件标识。
    expect(name({ plugin_name: 'bare' })).toBe('bare')
  })

  it('图标依次取插件包头像、核心应用图标、首字母色块、通用图标', () => {
    expect(
      installedOne({ plugin_name: 'maa_adapter', is_core: true }, maaRecord).icon
    ).toMatchObject({
      kind: 'image',
      src: 'data:image/png;base64,maaPng',
    })
    expect(installedOne({ plugin_name: 'auto_mas_core', is_core: true }).icon).toEqual({
      kind: 'image',
      src: 'app.ico',
    })
    expect(installedOne({ plugin_name: 'x', display_name: 'fast download' }).icon).toMatchObject({
      kind: 'initial',
      text: 'F',
    })
    expect(installedOne({ plugin_name: 'x', display_name: '下载加速' }).icon).toMatchObject({
      text: '下',
    })
    expect(installedOne({ plugin_name: 'my_adapter' }).icon).toMatchObject({ text: 'M' })
    expect(installedOne({}).icon.kind).toBe('generic')
  })

  it('色块颜色按插件标识稳定映射到固定色组', () => {
    const tones = ['A', 'B'].map(name => {
      const icon = installedOne({ plugin_name: 'fast_download', display_name: name }).icon
      return icon.kind === 'initial' ? icon.tone : null
    })
    expect(tones[0]).not.toBeNull()
    expect(tones[1]).toBe(tones[0])
    expect(PLUGIN_ICON_TONES).toContain(tones[0])
  })

  it('缺哪项不显示哪项：没有占位、副标题不出现多余分隔符、非 http 链接当作没有', () => {
    const bare = installedOne({ plugin_name: 'bare', source: 'installed' })
    expect(bare.description).toBeNull()
    expect(bare.author).toBeNull()
    expect(bare.version).toBeNull()
    expect(bare.tags).toEqual([])
    expect(bare.links).toEqual([])
    expect(detailFieldKeys(bare)).toEqual(['source'])
    expect(joinSegments([null, '作者', '', undefined, '  ', '标签'])).toBe('作者 · 标签')
    expect(joinSegments([null, ''])).toBe('')
    const links = installedOne({
      docs_url: 'javascript:alert(1)',
      homepage: 'https://example.org/home',
      repository: 'not a url',
    }).links
    expect(links).toEqual([{ kind: 'homepage', href: 'https://example.org/home' }])
  })

  it('市场条目缺内容时给空值，由卡片保留高度', () => {
    const [entry] = toMarketViews(catalog({ m1: {} }), null, context())
    expect(entry).toMatchObject({ name: 'm1', description: null, tags: [], version: null })
  })

  it('类别判不出来归扩展；来源为空不判官方也不显示来源', () => {
    const view = installedOne({ plugin_name: 'x', package_name: 'auto-mas-maa-adapter' })
    expect(view.category).toBe('extension')
    expect(view.official).toBe(false)
    expect(view.publisher).toBeNull()
    expect(detailFieldKeys(view)).not.toContain('source')
    // 来源为空时包名单列，不随来源一起消失。
    expect(detailFieldKeys(view)).toContain('packageName')
    expect(
      installedOne({ plugin_name: 'x', package_name: 'auto-mas-maa-adapter', source: 'installed' })
        .official
    ).toBe(false)
    expect(
      installedOne({ plugin_name: 'x', is_local: true, package_name: 'auto-mas-maa-adapter' })
    ).toMatchObject({ official: false, local: true, category: 'local' })
  })

  it('市场头像和官方身份来自目录，本机图标来自注册表', () => {
    const [entry] = toMarketViews(
      catalog({
        m1: {
          plugin_name: 'maa_adapter',
          icon_png: '/api/v1/files/auto-mas/plugin-icons/maa-adapter/cover?version_no=2',
          publisher_organization: 'auto-mas',
        },
      }),
      null,
      context()
    )
    expect(entry).toMatchObject({
      official: true,
      icon: {
        kind: 'image',
        src: 'https://data.auto-mas.top/api/v1/files/auto-mas/plugin-icons/maa-adapter/cover?version_no=2',
      },
    })
    expect(
      installedOne({ plugin_name: 'maa_adapter', source: 'installed' }, { iconPng: 'installedPNG' })
    ).toMatchObject({
      official: false,
      icon: { kind: 'image', src: 'data:image/png;base64,installedPNG' },
    })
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

  it('不认识的状态显示原值、用中性颜色', () => {
    expect(pluginStatus('hibernating')).toEqual({
      labelKey: null,
      raw: 'hibernating',
      tone: 'default',
    })
    expect(pluginStatus('enabled').tone).toBe('success')
    expect(pluginStatus(undefined).raw).toBe('unloaded')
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

  it('没有托管在用时照现有流程确认后执行', () => {
    const empty = { ...source('ready'), scripts: [] }
    const usage = pluginUsage(maa, empty)
    expect(lifecycleDecision('disable', maa, usage)).toEqual({
      kind: 'confirm',
      scopes: ['scripts'],
    })
    const plain = installedOne({ plugin_name: 'fast_download' })
    const none = pluginUsage(plain, source('loading'))
    expect(none).toEqual({ kind: 'none' })
    expect(lifecycleDecision('disable', plain, none)).toEqual({ kind: 'direct' })
    expect(lifecycleDecision('uninstall', plain, none)).toEqual({ kind: 'confirm', scopes: [] })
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

  it('数量拿不到或为 0 的段不显示', () => {
    const partial = { ...source('ready'), planCounts: null }
    partial.scripts = [{ uid: 's1', name: '官服', scriptType: 'MAA', accounts: null }]
    expect(usageSegments(pluginUsage(maa, partial))).toEqual([
      { key: 'core.plugins.usage.scripts', count: 1 },
    ])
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

describe('插件中心布局与设置入口', () => {
  it('市场列数取能放下的最大列数，末行只剩一张时减一列', () => {
    expect(marketColumnCount(1022, 6)).toBe(3)
    expect(marketColumnCount(1022, 4)).toBe(2)
    expect(marketColumnCount(1022, 1)).toBe(3)
    expect(marketColumnCount(200, 5)).toBe(1)
    expect(marketColumnCount(1338, 6)).toBe(4)
    expect(marketColumnCount(1338, 9)).toBe(3)
    expect(marketColumnCount(1338, 5)).toBe(3)
    // 减列只减到不少于 2 列；减不掉单张就保持最大列数，不退成单列。
    expect(marketColumnCount(1022, 7)).toBe(3)
    expect(marketColumnCount(1338, 13)).toBe(4)
    for (const count of [3, 5, 7]) expect(marketColumnCount(616, count)).toBe(2)
    expect(marketColumnCount(616, 4)).toBe(2)
    expect(marketColumnCount(Number.NaN, 3)).toBe(1)
  })

  it('设置入口只认有提示项的分组', () => {
    expect(pluginSettingsGroups({ ui: { hints: { a: [], b: [{ field: 'x' }] } } })).toEqual([
      { name: 'b', hints: [{ field: 'x' }] },
    ])
    expect(pluginSettingsGroups(null)).toEqual([])
    expect(pluginSettingsGroups({ ui: {} })).toEqual([])
  })
})

describe('插件中心分组、搜索与筛选', () => {
  const views = toInstalledViews(
    registry({
      ext: {
        info: { plugin_name: 'fast_download', display_name: 'Fast Download', source: 'installed' },
      },
      loc: { info: { plugin_name: 'dev_tool', is_local: true } },
      maa: {
        ...maaRecord,
        info: {
          plugin_name: 'maa_adapter',
          author: 'AUTO-MAS',
          package_name: 'auto-mas-maa-adapter',
          source: 'installed',
          state: 'fault_load',
        },
      },
      core: { info: { plugin_name: 'auto_mas_core', is_core: true, tags: ['系统'] } },
      ext2: { info: { plugin_name: 'theme_pack' } },
    }),
    toMarketViews(
      catalog({
        m1: { plugin_name: 'theme_pack', version: '2.0', update_available: true },
        m2: {
          plugin_name: 'maa_adapter',
          package_name: 'auto-mas-maa-adapter',
          publisher_organization: 'auto-mas',
        },
      }),
      null,
      context()
    ),
    context()
  )

  it('按核心、专项、扩展、本地分组，组内保持注册表顺序，空组不出现', () => {
    expect(
      groupInstalled(views).map(group => [group.category, group.views.map(v => v.uid)])
    ).toEqual([
      ['core', ['core']],
      ['specialized', ['maa']],
      ['extension', ['ext', 'ext2']],
      ['local', ['loc']],
    ])
    expect(groupInstalled(views.filter(view => view.uid === 'ext')).map(g => g.category)).toEqual([
      'extension',
    ])
  })

  it('搜索不区分大小写，覆盖名称、标识、包名、作者与标签；空查询全部通过', () => {
    const hits = (query: string) => views.filter(view => matchesSearch(view, query)).map(v => v.uid)
    expect(hits('  ')).toHaveLength(views.length)
    expect(hits('FAST')).toEqual(['ext'])
    expect(hits('auto-mas-maa')).toEqual(['maa'])
    expect(hits('auto-mas')).toEqual(['maa'])
    expect(hits('系统')).toEqual(['core'])
    expect(hits('不存在')).toEqual([])
  })

  it('筛选官方、有更新、异常，各自只看对应判据', () => {
    const pick = (filter: 'all' | 'official' | 'update' | 'fault') =>
      views.filter(view => matchesInstalledFilter(view, filter)).map(view => view.uid)
    expect(pick('all')).toHaveLength(views.length)
    expect(pick('official')).toEqual(['maa', 'core'])
    expect(pick('update')).toEqual(['ext2'])
    expect(pick('fault')).toEqual(['maa'])
  })

  it('市场筛选专项与扩展互补', () => {
    const market = toMarketViews(
      catalog({ a: { plugin_name: 'maa_adapter' }, b: { plugin_name: 'theme_pack' } }),
      registry({
        r: { info: { plugin_name: 'ld_adapter' }, disableImpact: ['games'] },
        maa: { info: { plugin_name: 'maa_adapter' }, ...maaRecord },
      }),
      context()
    )
    expect(
      market.filter(entry => matchesMarketFilter(entry, 'specialized')).map(e => e.uid)
    ).toEqual(['a'])
    expect(market.filter(entry => matchesMarketFilter(entry, 'extension')).map(e => e.uid)).toEqual(
      ['b']
    )
    expect(market.filter(entry => matchesMarketFilter(entry, 'all'))).toHaveLength(2)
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

  it('带数据的专项不用行内开关，普通插件用', () => {
    expect(usesInlineToggle(installedOne({ plugin_name: 'theme_pack' }))).toBe(true)
    expect(usesInlineToggle(installedOne({ plugin_name: 'maa_adapter' }, maaRecord))).toBe(false)
    expect(usesInlineToggle(installedOne({ plugin_name: 'y' }, { disableImpact: ['games'] }))).toBe(
      false
    )
  })

  it('市场按钮与「更新至」文案：可更新优先，版本缺失回落为升级', () => {
    expect(marketAction({ installed: true, updateAvailable: true })).toBe('update')
    expect(marketAction({ installed: true, updateAvailable: false })).toBe('installed')
    expect(marketAction({ installed: false, updateAvailable: false })).toBe('install')
    expect(updateActionLabel('2.0')).toEqual({
      key: 'core.plugins.updateTo',
      params: { version: '2.0' },
    })
    expect(updateActionLabel(null)).toEqual({ key: 'core.plugins.upgrade', params: {} })
  })

  it('市场按 tags 细分分类：模拟器、工具、专项适配与扩展', () => {
    expect(resolveMarketCategory({ category: 'extension', tags: ['模拟器'] })).toBe('emulator')
    expect(resolveMarketCategory({ category: 'extension', tags: ['Emulator'] })).toBe('emulator')
    expect(resolveMarketCategory({ category: 'extension', tags: ['OBS', '回放'] })).toBe('tools')
    expect(resolveMarketCategory({ category: 'extension', tags: ['display', 'headless'] })).toBe(
      'tools'
    )
    expect(resolveMarketCategory({ category: 'extension', tags: ['脚本适配', '原神'] })).toBe(
      'specialized'
    )
    expect(resolveMarketCategory({ category: 'specialized', tags: [] })).toBe('specialized')
    expect(resolveMarketCategory({ category: 'extension', tags: ['星铁', '引擎'] })).toBe(
      'extension'
    )
    expect(matchesMarketCategory({ category: 'extension', tags: ['模拟器'] }, 'emulator')).toBe(
      true
    )
    expect(matchesMarketCategory({ category: 'extension', tags: ['模拟器'] }, 'all')).toBe(true)
  })

  it('装机必备推荐条仅返回未安装的预设插件并保持预设顺序', () => {
    const market = toMarketViews(
      catalog({
        a: { plugin_name: 'win_process_adapter', version: '0.2.0' },
        b: { plugin_name: 'mumu_adapter', version: '0.2.0', installed_version: '0.2.0' },
        c: { plugin_name: 'general_emulator_adapter', version: '0.2.0' },
        d: { plugin_name: 'other_plugin', version: '1.0.0' },
      }),
      null,
      context()
    )
    expect(featuredMarketEntries(market).map(entry => entry.pluginId)).toEqual([
      'general_emulator_adapter',
      'win_process_adapter',
    ])
  })

  it('已安装按分类与状态筛选', () => {
    const enabled = { category: 'extension' as const, enabled: true, fault: false, upgrade: null }
    const disabled = {
      category: 'specialized' as const,
      enabled: false,
      fault: false,
      upgrade: null,
    }
    const fault = { category: 'specialized' as const, enabled: false, fault: true, upgrade: null }
    expect(matchesInstalledCategory(enabled, 'extension')).toBe(true)
    expect(matchesInstalledCategory(disabled, 'extension')).toBe(false)
    expect(matchesInstalledStatus(enabled, 'enabled')).toBe(true)
    expect(matchesInstalledStatus(disabled, 'disabled')).toBe(true)
    expect(matchesInstalledStatus(fault, 'disabled')).toBe(false)
    expect(matchesInstalledStatus(fault, 'fault')).toBe(true)
  })
})
