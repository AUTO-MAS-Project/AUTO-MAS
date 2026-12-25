import type { ConfigSnapshot } from '@/platform/config/configUiSync'
import { beginSettingsChanges } from '@/platform/telemetry/settingsAnalytics'
import { assertApiSuccess } from '@/platform/api/apiResult'
import { useRequestError } from '@/platform/api/useRequestError'
import { translate as t } from '@/platform/i18n'
import { pluginUiPost, type PluginUiActivation } from '@/platform/plugins/pluginUiRequests'
import type { OutBase } from '@/api'
import { ref } from 'vue'
import { GetService, UpdateService, type GlobalConfig, type SettingMirrorCdkData } from '@/api'
import { analyticsConfigSection, beginAnalyticsOperation } from '@/platform/telemetry/analytics'
import { beginNotificationChannelChanges } from '@/platform/telemetry/notificationAnalytics'

export function useSettingsApi() {
  const loading = ref(false)
  const { error, reportError } = useRequestError()

  const queryMirrorCdk = async (cdk: string): Promise<SettingMirrorCdkData> => {
    try {
      const response = await GetService.querySettingMirrorCdkApiSettingMirrorCdkPost({ cdk })
      if (response.code === 200) return response.data
    } catch {
      // 状态查询失败只显示可重试的提示，不把请求中的 CDK 带入日志或消息。
    }
    return { status: 'error', expiredTime: null }
  }

  // 获取设置
  const getSettings = async (
    read?: (snapshot: ConfigSnapshot) => void
  ): Promise<GlobalConfig | null> => {
    loading.value = true
    error.value = null

    try {
      const response = await GetService.getScriptsApiSettingGetPost()

      assertApiSuccess(response)

      read?.(response)
      return response.data
    } catch (err) {
      reportError(err, t('bootstrap.apiErrors.settingsLoadFailed'))
      return null
    } finally {
      loading.value = false
    }
  }

  // 更新设置 - 只发送修改的字段
  const updateSettings = async (
    settings: GlobalConfig,
    activation?: PluginUiActivation
  ): Promise<boolean> => {
    const channelChanges = beginNotificationChannelChanges(settings.Notify)
    const settingChanges = beginSettingsChanges(settings)
    // 开关自身不产生保存事件，也不在重新开启后补报。
    const operation =
      settings.Function &&
      Object.prototype.hasOwnProperty.call(settings.Function, 'IfEnableTelemetry')
        ? null
        : beginAnalyticsOperation('config_write_finished')
    const dimensions = {
      owner_kind: 'settings' as const,
      section_kind: analyticsConfigSection(settings),
      script_type: 'none' as const,
    }
    loading.value = true
    error.value = null

    try {
      const response = activation
        ? await pluginUiPost<OutBase>('/api/setting/update', { data: settings }, activation)
        : await UpdateService.updateScriptApiSettingUpdatePost({ data: settings })

      assertApiSuccess(response)

      operation?.finish({ ...dimensions, outcome: 'success' })
      channelChanges.forEach(finish => finish('success'))
      settingChanges.forEach(finish => finish('success'))
      return true
    } catch (err) {
      operation?.finish({ ...dimensions, outcome: 'failure' })
      channelChanges.forEach(finish => finish('failure'))
      settingChanges.forEach(finish => finish('failure'))
      reportError(err, t('core.apiErrors.settingsSaveFailed'))
      return false
    } finally {
      loading.value = false
    }
  }

  return {
    loading,
    error,
    getSettings,
    updateSettings,
    queryMirrorCdk,
  }
}
