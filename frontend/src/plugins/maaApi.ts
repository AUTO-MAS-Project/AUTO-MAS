import type { OutBase } from '@/api'
import { OpenAPI } from '@/api/core/OpenAPI'
import { request } from '@/api/core/request'

// MAA 私有契约由插件提供，不纳入宿主 OpenAPI 生成；传输仍复用宿主地址、鉴权和取消。
export interface InfrastructureImport {
  scriptId: string
  userId: string
  jsonFile: string
}

export interface InfrastructurePlanSelect {
  scriptId: string
  userId: string
  index?: number
}

interface CultivateGoalOption {
  value: string
  label: string
  maxLevel?: number
  skillIndex?: number | null
}

interface CultivateOperatorOption {
  value: string
  label: string
  rarity?: number
  profession?: string
  maxElite?: number
  maxSkillLevel?: number
  dataMissing?: boolean
  skills?: CultivateGoalOption[]
  modules?: CultivateGoalOption[]
}

export interface CultivateImportResult extends OutBase {
  data?: CultivateOperatorOption[]
  targets?: string
  skipped?: {
    error:
      | 'format'
      | 'empty'
      | 'operator'
      | 'ambiguous'
      | 'elite'
      | 'skill'
      | 'mastery'
      | 'unsupported'
    index: number
    name?: string
  }[]
  error?: string | null
  index?: number | null
  name?: string
}

export interface ScriptMirrorCdkData {
  status: string
  expiredTime?: number | null
  usingGlobalCdk: boolean
}

export class MaaPrivateApi {
  static importInfrastructure(body: InfrastructureImport) {
    return request<OutBase>(OpenAPI, {
      method: 'POST',
      url: '/api/plugin/maa_adapter/user/infrastructure',
      body,
      mediaType: 'application/json',
    })
  }

  static selectInfrastructurePlan(body: InfrastructurePlanSelect) {
    return request<OutBase & { index: number }>(OpenAPI, {
      method: 'POST',
      url: '/api/plugin/maa_adapter/user/infrastructure/plan-select',
      body,
      mediaType: 'application/json',
    })
  }

  static parseCultivateImport(body: { scriptId: string; content: string }) {
    return request<CultivateImportResult>(OpenAPI, {
      method: 'POST',
      url: '/api/plugin/maa_adapter/maa/cultivate/import',
      body,
      mediaType: 'application/json',
    })
  }

  static queryMirrorCdk(cdk: string) {
    return request<OutBase & { data: ScriptMirrorCdkData }>(OpenAPI, {
      method: 'POST',
      url: '/api/plugin/maa_adapter/mirror-cdk',
      body: { type: 'MAA', cdk },
      mediaType: 'application/json',
    })
  }
}
