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

type PlanSchedule = { mode?: PlanMode | null; rotate_days?: number | null }

export function scheduleFields(data: PlanConfigData | null): PlanSchedule {
  return (data?.info as PlanSchedule | undefined) ?? {}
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

    let planName = planData.info?.name || ''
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
