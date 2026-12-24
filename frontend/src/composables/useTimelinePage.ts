import { computed, ref } from 'vue'
import { GetService } from '@/api'
import { useSettingsApi } from '@/composables/useSettingsApi'
import { useConfigQuery } from '@/services/configUiSync'

/** 时间轴页面有没有启用：菜单、设置里的开关、页面自己都看这一份，别的窗口改了也跟着变。 */
export function useTimelinePage() {
  const { updateSettings } = useSettingsApi()
  const query = useConfigQuery({
    queryKey: ['config', 'timeline-page'],
    queryFn: async () => {
      const response = await GetService.getScriptsApiSettingGetPost()
      if (response.code !== 200) throw new Error(response.message)
      return { enabled: response.data.Timeline?.Enabled === true, uiSources: response.uiSources }
    },
  })
  const saving = ref(false)

  return {
    enabled: computed(() => query.data.value?.enabled ?? false),
    saving,
    /** 失败时请求层已经提示过原因，开关留在原位。 */
    async setEnabled(enabled: boolean): Promise<void> {
      saving.value = true
      if (await updateSettings({ Timeline: { Enabled: enabled } })) await query.refetch()
      saving.value = false
    },
  }
}
