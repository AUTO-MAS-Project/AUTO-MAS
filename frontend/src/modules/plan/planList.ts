import type { PlanGetOut } from '@/api'
import { generateUniquePlanName } from '@/modules/plan/planNameUtils'
import { getPlanTypeOption, type PlanConfigData } from '@/modules/plan/planTypeRegistry'
import type { PluginScriptTypes } from '@/core/plugins/pluginScriptTypes'
import type { PlanMode } from '@/modules/plan/planDays'

export interface PlanListItem {
  id: string
  name: string
  type: string
  typeLabel: string
}

/** 兼容读响应可以同时带两种字段。优先修改插件的当前字段，避免编辑后读回旧别名。 */
export function nameField(data: PlanConfigData) {
  if ('info' in data && data.info) return { path: 'info.name', value: data.info.name }
  return 'Info' in data
    ? { path: 'Info.Name', value: data.Info?.Name }
    : { path: 'info.name', value: undefined }
}

type PlanSchedule = { mode?: PlanMode | null; rotate_days?: number | null; legacy?: boolean }

export function scheduleFields(data: PlanConfigData | null): PlanSchedule {
  if (data && 'info' in data && data.info) return data.info as PlanSchedule
  if (data && 'Info' in data)
    return { mode: data.Info?.Mode, rotate_days: data.Info?.RotateDays, legacy: true }
  return {}
}

export function projectPlanList(
  response: { index: { uid: string; type: string }[]; data: PlanGetOut['data'] },
  plugins: PluginScriptTypes,
  reportError: (message: string) => void
) {
  const nextPlanDataMap: Record<string, PlanConfigData> = {}
  const nextPlanList: PlanListItem[] = []
  const allPlanNames: string[] = []

  response.index.forEach(item => {
    const planId = item.uid
    const planData = response.data[planId] as PlanConfigData | undefined
    const planType = item.type
    const planDescriptor = getPlanTypeOption(planType, plugins)

    if (!planDescriptor) {
      reportError(`跳过未注册的计划表类型: ${planType}`)
      return
    }
    if (!planData) {
      reportError(`跳过缺少配置数据的计划表: ${planId}`)
      return
    }

    let planName = nameField(planData).value || ''
    if (!planName || planName === planDescriptor.defaultName) {
      planName = generateUniquePlanName(planDescriptor.defaultName, allPlanNames)
    }

    allPlanNames.push(planName)
    nextPlanDataMap[planId] = planData
    nextPlanList.push({
      id: planId,
      name: planName,
      type: planType,
      typeLabel: planDescriptor.selectorTag,
    })
  })

  return { nextPlanDataMap, nextPlanList }
}
