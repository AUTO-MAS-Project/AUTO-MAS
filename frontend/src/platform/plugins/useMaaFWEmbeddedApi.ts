import { apiOutcome, observeFeature } from '@/platform/telemetry/featureAnalytics'
import { getAnalyticsScriptType } from '@/platform/telemetry/analytics'
import { OpenAPI } from '@/api/core/OpenAPI'
import { request } from '@/api/core/request'

export interface ProjectSourceItem {
  scriptId: string
  name?: string
  type?: string
  projectName?: string
  version?: string
  busy?: boolean
}

export function useMaaFWEmbeddedApi() {
  /** 有健康副本的 MFW / M9A 脚本：新建脚本时「复用已有脚本的项目」的候选；传了 scriptId 就排除它自己。 */
  const listEmbeddedSources = async (scriptId?: string): Promise<ProjectSourceItem[]> => {
    const response = await request<{ code: number; message: string; data: ProjectSourceItem[] }>(
      OpenAPI,
      {
        method: 'POST',
        url: '/api/scripts/creation/project-sources',
        body: scriptId ? { scriptId } : {},
        mediaType: 'application/json',
      }
    )
    if (response.code !== 200) {
      throw new Error(response.message || '读取可复用的脚本失败')
    }
    return response.data ?? []
  }

  /** 从另一个脚本的副本克隆：同一项目再建一个脚本，不用重新选目录投影。 */
  const cloneEmbedded = async (scriptId: string, sourceScriptId: string) => {
    const response = await observeFeature(
      'adapter_setup_finished',
      {
        script_type: getAnalyticsScriptType(scriptId),
        operation_kind: 'import',
        engine_kind: 'embedded',
      },
      () =>
        request<{ code: number; message: string }>(OpenAPI, {
          method: 'POST',
          url: '/api/scripts/creation/reuse-project',
          body: { scriptId, sourceScriptId },
          mediaType: 'application/json',
        }),
      apiOutcome
    )
    if (response.code !== 200) throw new Error(response.message || '复用项目失败')
    return { message: response.message ?? '' }
  }

  return { listEmbeddedSources, cloneEmbedded }
}
