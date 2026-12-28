import { translate as t } from '@/core/i18n'
import { ref } from 'vue'
import { message } from 'ant-design-vue'
import type { PlanCreateIn, PlanDeleteIn, PlanGetIn, PlanReorderIn, PlanUpdateIn } from '@/api'
import { Service } from '@/api'
import { useAudioPlayer } from '@/core/services/useAudioPlayer'
type PlanCreateTarget = {
  createType: PlanCreateIn['type']
  configType: string
}
import { analyticsCountBucket, beginAnalyticsOperation } from '@/core/telemetry/analytics'
import type { AnalyticsPlanType } from '@/core/telemetry/analyticsTypes'
import { requestApi } from '@/core/api/apiResult'

const logger = window.electronAPI.getLogger('计划API')
const planTypes = new Map<string, AnalyticsPlanType>()
export function analyticsPlanType(type: string): AnalyticsPlanType {
  // 仅已发布的有限类型可进入遥测，宿主编辑器注册表不再持有插件计划。
  switch (type) {
    case 'OkwwPlanConfig':
    case 'OkNtePlanConfig':
    case 'MaaPlanConfig':
    case 'MaaEndPlanConfig':
    case 'MSSPlanConfig':
    case 'UniversalPlanConfig':
      return type
    default:
      return 'unknown'
  }
}
function rememberPlanType(id: string, type: string): void {
  if (!planTypes.has(id) && planTypes.size >= 128) planTypes.delete(planTypes.keys().next().value!)
  planTypes.set(id, analyticsPlanType(type))
}

export function usePlanApi() {
  const loading = ref(false)

  // 获取所有计划
  const getPlans = async (planId?: string, options?: { silent?: boolean }) => {
    if (!options?.silent) loading.value = true
    try {
      const params: PlanGetIn = planId ? { planId } : {}
      const response = await Service.getPlanApiPlanGetPost(params)
      if (response.code === 200) {
        for (const item of response.index) rememberPlanType(item.uid, item.type)
      }
      return response
    } catch (error) {
      if (!options?.silent) {
        const errorMsg = error instanceof Error ? error.message : String(error)
        logger.error(`获取计划失败: ${errorMsg}`)
        message.error(t('core.misc.couldNotLoadPlan'))
      }
      throw error
    } finally {
      if (!options?.silent) loading.value = false
    }
  }

  // 创建计划
  const createPlan = async (plan: PlanCreateTarget, owner?: { scriptId: string }) => {
    const operation = beginAnalyticsOperation('plan_manage_finished')
    const dimensions = {
      action: 'create' as const,
      plan_type: analyticsPlanType(plan.configType),
      count_bucket: '1' as const,
    }
    loading.value = true
    try {
      const params: PlanCreateIn = { type: plan.createType, ...owner }
      const response = await requestApi(
        () => Service.addPlanApiPlanAddPost(params),
        t('core.misc.couldNotCreatePlan')
      )
      operation.finish({ ...dimensions, outcome: 'success' })
      rememberPlanType(response.planId, plan.configType)

      // 播放添加计划成功音频
      const { playSound } = useAudioPlayer()
      await playSound('add_schedule')

      return response
    } catch (error) {
      operation.finish({ ...dimensions, outcome: 'failure' })
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`创建计划失败: ${errorMsg}`)
      message.error(t('core.misc.couldNotCreatePlan'))
      throw error
    } finally {
      loading.value = false
    }
  }

  // 更新计划
  const updatePlan = async (
    planId: string,
    data: PlanUpdateIn['data'],
    viewKind: 'simple' | 'complex' | 'unknown' = 'unknown',
    analyticsBatch = false
  ) => {
    const editOperation =
      !analyticsBatch &&
      (Object.keys(data).some(key => key !== 'info' && key !== 'Info') ||
        Object.keys(
          'Info' in data ? (data.Info ?? {}) : 'info' in data ? (data.info ?? {}) : {}
        ).some(key => key !== 'name' && key !== 'Name'))
        ? beginAnalyticsOperation('plan_edit_finished')
        : null
    const editProps = {
      plan_type: planTypes.get(planId) ?? 'unknown',
      view_kind: viewKind,
      operation_kind: 'save' as const,
    }
    const operation =
      ('Info' in data ? data.Info?.Name : 'info' in data ? data.info?.name : undefined) !==
      undefined
        ? beginAnalyticsOperation('plan_manage_finished')
        : null
    const dimensions = {
      action: 'rename' as const,
      plan_type: planTypes.get(planId) ?? 'unknown',
      count_bucket: '1' as const,
    }
    loading.value = true
    try {
      const params: PlanUpdateIn = { planId, data }

      const response = await Service.updatePlanApiPlanUpdatePost(params)
      if (response.code !== 200) {
        throw new Error(response.message || t('core.misc.couldNotUpdatePlan'))
      }
      operation?.finish({ ...dimensions, outcome: 'success' })
      editOperation?.finish({ ...editProps, outcome: 'success' })
      return response
    } catch (error) {
      operation?.finish({ ...dimensions, outcome: 'failure' })
      editOperation?.finish({ ...editProps, outcome: 'failure' })
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`更新计划失败: ${errorMsg}`)
      message.error(t('core.misc.couldNotUpdatePlan'))
      throw error
    } finally {
      loading.value = false
    }
  }

  // 删除计划
  const deletePlan = async (planId: string) => {
    const operation = beginAnalyticsOperation('plan_manage_finished')
    const dimensions = {
      action: 'delete' as const,
      plan_type: planTypes.get(planId) ?? 'unknown',
      count_bucket: '1' as const,
    }
    loading.value = true
    try {
      const params: PlanDeleteIn = { planId }
      const response = await requestApi(
        () => Service.deletePlanApiPlanDeletePost(params),
        t('core.misc.couldNotDeletePlan')
      )
      operation.finish({ ...dimensions, outcome: 'success' })
      planTypes.delete(planId)

      // 播放删除计划成功音频
      const { playSound } = useAudioPlayer()
      await playSound('delete_schedule')

      return response
    } catch (error) {
      operation.finish({ ...dimensions, outcome: 'failure' })
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`删除计划失败: ${errorMsg}`)
      message.error(t('core.misc.couldNotDeletePlan'))
      throw error
    } finally {
      loading.value = false
    }
  }

  // 重新排序计划
  const reorderPlans = async (indexList: string[]) => {
    const operation = beginAnalyticsOperation('plan_manage_finished')
    const types = new Set(indexList.map(id => planTypes.get(id) ?? 'unknown'))
    const plan_type = types.has('unknown')
      ? 'unknown'
      : types.size > 1
        ? 'multi'
        : (types.values().next().value ?? 'unknown')
    const dimensions = {
      action: 'reorder' as const,
      plan_type,
      count_bucket: analyticsCountBucket(indexList.length),
    }
    loading.value = true
    try {
      const params: PlanReorderIn = { indexList }
      const response = await requestApi(
        () => Service.reorderPlanApiPlanOrderPost(params),
        t('core.misc.couldNotReorder')
      )
      operation.finish({ ...dimensions, outcome: 'success' })

      return response
    } catch (error) {
      operation.finish({ ...dimensions, outcome: 'failure' })
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`重新排序失败: ${errorMsg}`)
      message.error(t('core.misc.couldNotReorder'))
      throw error
    } finally {
      loading.value = false
    }
  }

  return {
    loading,
    getPlans,
    createPlan,
    updatePlan,
    deletePlan,
    reorderPlans,
  }
}

export async function readUniversalPlanState(planId: string): Promise<string[]> {
  const response = await Service.getUniversalPlanStateApiPlanUniversalStatePost({ planId })
  if (response.code !== 200)
    throw new Error(response.message || t('core.plan.universal.stateFailed'))
  return response.configuredDays ?? []
}
