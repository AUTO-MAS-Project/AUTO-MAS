import { describe, expect, it } from 'vite-plus/test'
import { PanelBinding, PluginState } from '@/api'
import { projectPlanList } from '@/views/plan/planList'
import { compatibleWheel, indexPluginScriptTypes } from './pluginScriptTypes'
import { getAvailablePlanTypes, getPlanTypeDescriptor, PLAN_CONFIG_TYPES } from './planTypeRegistry'

describe('插件计划表', () => {
  it('通过插件清单列出外置计划，保留内置通用计划', () => {
    const configType = 'ExampleWeeklyPlanConfig'
    const plugins = indexPluginScriptTypes({
      example: {
        uid: 'example',
        info: {
          plugin_name: 'example_adapter',
          display_name: '示例专项',
          state: PluginState.ENABLED,
        },
        providedScript: {
          scriptKey: 'Example',
          scriptConfigType: 'ExampleConfig',
          userConfigType: 'ExampleUserConfig',
          planConfigType: configType,
          supportsGameBinding: false,
          supportsDesktopSession: false,
          hasAccountField: false,
          hasPasswordField: false,
        },
        frontend: {
          revision: 'revision',
          activationId: 'activation',
          pages: { weekly: { web: { entry: 'weekly.js', panelApi: 2 } } },
          bindings: [{ surface: PanelBinding.surface.PLAN, page: 'weekly', planType: configType }],
          diagnostics: [],
        },
      },
    })

    const universalType = PLAN_CONFIG_TYPES.UNIVERSAL
    expect(getAvailablePlanTypes(['Example'], plugins)).toEqual([
      expect.objectContaining({ configType: universalType }),
      {
        configType,
        createType: configType,
        displayName: '示例专项',
        selectorTag: '示例专项',
        defaultName: '示例专项',
      },
    ])
    expect(getAvailablePlanTypes(['Other'], plugins).map(option => option.configType)).toEqual([
      universalType,
    ])
    expect(
      getAvailablePlanTypes(['Example'], indexPluginScriptTypes()).map(option => option.configType)
    ).toEqual([universalType])
    expect(getPlanTypeDescriptor(configType)).toBeNull()
    expect(compatibleWheel(plugins.frontendByPlanConfigType.get(configType))?.entry).toBe(
      'weekly.js'
    )
  })

  it('保留 Okww 的声明式区块和已保存计划', () => {
    const configType = 'OkwwPlanConfig'
    const plugins = indexPluginScriptTypes({
      okww: {
        uid: 'okww',
        info: {
          plugin_name: 'okww_adapter',
          display_name: '鸣潮一条龙',
          state: PluginState.ENABLED,
        },
        providedScript: {
          scriptKey: 'Okww',
          scriptConfigType: 'OkwwConfig',
          userConfigType: 'OkwwUserConfig',
          planConfigType: configType,
          supportsGameBinding: true,
          supportsDesktopSession: true,
          hasAccountField: true,
          hasPasswordField: false,
          blockSurfaces: ['plan'],
        },
        frontend: {
          revision: 'revision',
          activationId: 'activation',
          pages: { plan: { web: { entry: 'plan.js', panelApi: 2 } } },
          bindings: [],
          diagnostics: [],
        },
      },
    })
    const data = { p: { Info: { Name: '日常计划' } } }
    const projected = projectPlanList(
      { index: [{ uid: 'p', type: configType }], data },
      plugins,
      message => {
        throw new Error(message)
      }
    )

    expect(projected.nextPlanList).toEqual([
      { id: 'p', type: configType, typeLabel: '鸣潮一条龙', name: '日常计划' },
    ])
    expect(projected.nextPlanDataMap).toEqual(data)
    expect(getAvailablePlanTypes(['Okww'], plugins)).toContainEqual(
      expect.objectContaining({ configType, createType: configType })
    )
    expect(plugins.frontendByPlanConfigType.has(configType)).toBe(false)
    expect(plugins.blockPlanConfigTypes.has(configType)).toBe(true)
  })
})
