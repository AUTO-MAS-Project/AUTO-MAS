import { describe, expect, it } from 'vite-plus/test'
import { PluginState } from '@/api'
import { indexPluginScriptTypes } from './pluginScriptTypes'
import { getAvailablePlanTypes, getPlanTypeDescriptor, PLAN_CONFIG_TYPES } from './planTypeRegistry'

describe('新建计划表菜单', () => {
  it('只显示已启用专项的计划表，保留内置类型', () => {
    const plugins = indexPluginScriptTypes({
      maa: {
        uid: 'maa',
        ui: {},
        info: { plugin_name: 'maa_adapter', state: PluginState.ENABLED },
        providedScript: {
          scriptKey: 'MAA',
          scriptConfigType: 'MaaConfig',
          userConfigType: 'MaaUserConfig',
          planConfigType: PLAN_CONFIG_TYPES.MAA,
          supportsGameBinding: true,
          supportsDesktopSession: true,
          hasAccountField: true,
          hasPasswordField: true,
        },
      },
      mss: {
        uid: 'mss',
        ui: {},
        info: { plugin_name: 'mss_adapter', state: PluginState.ENABLED },
        providedScript: {
          scriptKey: 'MSS',
          scriptConfigType: 'MSSConfig',
          userConfigType: 'MSSUserConfig',
          planConfigType: PLAN_CONFIG_TYPES.MSS,
          supportsGameBinding: true,
          supportsDesktopSession: true,
          hasAccountField: true,
          hasPasswordField: true,
        },
      },
      oknte: {
        uid: 'oknte',
        ui: {},
        info: { plugin_name: 'oknte_adapter', state: PluginState.ENABLED },
        providedScript: {
          scriptKey: 'OkNte',
          scriptConfigType: 'OkNteConfig',
          userConfigType: 'OkNteUserConfig',
          planConfigType: PLAN_CONFIG_TYPES.OKNTE,
          supportsGameBinding: true,
          supportsDesktopSession: true,
          hasAccountField: true,
          hasPasswordField: true,
        },
      },
      maaend: {
        uid: 'maaend',
        ui: {},
        info: { plugin_name: 'maaend_adapter', state: PluginState.ENABLED },
        providedScript: {
          scriptKey: 'MaaEnd',
          scriptConfigType: 'MaaEndConfig',
          userConfigType: 'MaaEndUserConfig',
          planConfigType: PLAN_CONFIG_TYPES.MAA_END,
          supportsGameBinding: true,
          supportsDesktopSession: true,
          hasAccountField: true,
          hasPasswordField: true,
        },
      },
    })
    const types = (enabled: string[], registry = plugins) =>
      getAvailablePlanTypes(enabled, registry).map(plan => plan.configType)
    expect(types(['MAA'])).toContain(PLAN_CONFIG_TYPES.MAA)
    expect(types(['MAA'], indexPluginScriptTypes())).not.toContain(PLAN_CONFIG_TYPES.MAA)
    expect(types(['MAA'])).not.toContain(PLAN_CONFIG_TYPES.MSS)
    expect(types(['MSS'])).toContain(PLAN_CONFIG_TYPES.MSS)
    expect(types(['MSS'], indexPluginScriptTypes())).not.toContain(PLAN_CONFIG_TYPES.MSS)
    expect(getPlanTypeDescriptor(PLAN_CONFIG_TYPES.MSS)).toBeNull()
    expect(types(['MSS'])).not.toContain(PLAN_CONFIG_TYPES.MAA)
    expect(types(['MaaEnd'])).toContain(PLAN_CONFIG_TYPES.MAA_END)
    expect(types(['MaaEnd'], indexPluginScriptTypes())).not.toContain(PLAN_CONFIG_TYPES.MAA_END)
    expect(getPlanTypeDescriptor(PLAN_CONFIG_TYPES.MAA_END)).toBeNull()
    expect(types(['OkNte'])).toContain(PLAN_CONFIG_TYPES.OKNTE)
    expect(types(['OkNte'], indexPluginScriptTypes())).not.toContain(PLAN_CONFIG_TYPES.OKNTE)
    expect(types([])).not.toContain(PLAN_CONFIG_TYPES.OKNTE)
    expect(getPlanTypeDescriptor(PLAN_CONFIG_TYPES.OKNTE)).toBeNull()
    expect(types([])).toContain(PLAN_CONFIG_TYPES.UNIVERSAL)
  })
})
