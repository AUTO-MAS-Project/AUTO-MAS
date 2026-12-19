import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { OpenAPI } from '@/api'
import { request } from '@/api/core/request'

/** 后端在途的市场安装任务摘要，供全局下载入口展示。 */
export interface ActivePluginInstall {
  /** 市场条目的配置 UID。 */
  configUid: string
  /** 当前安装步骤（后端进度模块下发）；未上报时为 null。 */
  message: string | null
  cancelling: boolean
}

interface ActivePluginInstallsResponse {
  code?: number
  message?: string | null
  data?: ActivePluginInstall[] | null
}

export const ACTIVE_PLUGIN_INSTALLS_QUERY_KEY = ['plugin-installation', 'active'] as const

/** 轮询当前在途的市场安装任务；窗口隐藏时暂停，避免无意义的后台请求。 */
export function useActivePluginInstalls(enabled = true) {
  const query = useQuery({
    queryKey: ACTIVE_PLUGIN_INSTALLS_QUERY_KEY,
    enabled,
    staleTime: 0,
    refetchInterval: () => (typeof document !== 'undefined' && document.hidden ? false : 1500),
    queryFn: async (): Promise<ActivePluginInstall[]> => {
      try {
        const response = await request<ActivePluginInstallsResponse>(OpenAPI, {
          method: 'POST',
          url: '/api/plugin/installation/active',
          mediaType: 'application/json',
          body: {},
        })
        if (response.code !== 200) throw new Error(response.message ?? 'request failed')
        return response.data ?? []
      } catch {
        // 查询失败时保持下载入口隐藏，不把网络抖动误当成任务结束或报错弹窗。
        return []
      }
    },
  })
  return {
    installs: computed(() => query.data.value ?? []),
    refetch: query.refetch,
  }
}
