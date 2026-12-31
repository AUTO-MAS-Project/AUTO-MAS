import type { PlanGetOut } from '@/api'
import type { PluginScriptTypes } from '../../core/plugins/pluginScriptTypes'

// ==================== 类型定义 ====================

export type PlanConfigData = PlanGetOut['data'][string]

/** 创建入口只来自当前启用的适配器。 */
export function getPlanTypeOption(configType: string, plugins: PluginScriptTypes) {
  const plugin = plugins.byPlanConfigType.get(configType)
  if (plugin) {
    const name = plugin.displayName
    return {
      configType,
      createType: configType,
      displayName: name,
      selectorTag: name,
      defaultName: name,
    }
  }
}

export type PlanTypeOption = NonNullable<ReturnType<typeof getPlanTypeOption>>

export function getAvailablePlanTypes(scriptTypes: readonly string[], plugins: PluginScriptTypes) {
  const types = plugins.byPlanConfigType.keys()
  const available: PlanTypeOption[] = []
  for (const type of types) {
    const owner = plugins.byPlanConfigType.get(type)?.scriptKey
    if (!owner || scriptTypes.includes(owner)) available.push(getPlanTypeOption(type, plugins)!)
  }
  return available
}
