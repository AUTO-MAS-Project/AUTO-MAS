import { computed } from 'vue'
import { GetService } from '@/api'
import { useSettingsApi } from '@/composables/useSettingsApi'
import { useConfigQuery } from '@/services/configUiSync'
import { onPhone } from './onPhone'

/** 调度队列用新版（时间轴）还是旧版，存在后端：下次打开还是它，别的窗口换了这边也跟着换。 */
export function useQueueView() {
  const { loading, updateSettings } = useSettingsApi()
  const query = useConfigQuery({
    queryKey: ['config', 'queue-view'],
    queryFn: async () => {
      const response = await GetService.getScriptsApiSettingGetPost()
      if (response.code !== 200) throw new Error(response.message)
      return { timeline: response.data.Timeline?.Enabled === true, uiSources: response.uiSources }
    },
  })

  return {
    /** 还没读过是 null；读不到就用旧版，之后再读也不变回 null，不然页面会反复重开 */
    timeline: computed(() =>
      onPhone() ? false : (query.data.value?.timeline ?? (query.isFetched.value ? false : null))
    ),
    saving: loading,
    /** 没存上时请求层已经提示过原因，还留在原来那套 */
    async choose(timeline: boolean): Promise<void> {
      if (await updateSettings({ Timeline: { Enabled: timeline } })) await query.refetch()
    },
  }
}
