import type { PlanGetOut } from '@/api'
import type { PluginScriptTypes } from './pluginScriptTypes'

// ==================== 类型定义 ====================

export type PlanConfigData = PlanGetOut['data'][string]

export interface PlanChangeOptions {
  /** 批量编辑由外层汇总一次，内部逐日写入不重复计数。 */
  analyticsBatch?: boolean
  refresh?: boolean
  forceCustomStages?: boolean
  /** 弹出编辑保留草稿时，展示服务端提供的保存失败原因。 */
  onError?: (_reason: string) => void
}

export type PlanChangeHandler = (
  _path: string,
  _value: unknown,
  _reloadOrOptions?: boolean | PlanChangeOptions
) => Promise<boolean>

/** 创建能力与计划归属只来自当前启用的专项，停用后不保留静态入口。 */
export function getPlanTypeOption(configType: string, plugins: PluginScriptTypes) {
  const plugin = plugins.byPlanConfigType.get(configType)
  if (plugin) {
    const name = plugin.displayName
    return {
      configType,
      createType: configType,
      displayName: name,
      selectorTag: name,
      ownerType: plugin.planRequiresScript ? plugin.scriptKey : undefined,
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
