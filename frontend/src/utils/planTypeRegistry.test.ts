import { describe, expect, it } from 'vite-plus/test'
import { PanelBinding, PluginState } from '@/api'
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

})
