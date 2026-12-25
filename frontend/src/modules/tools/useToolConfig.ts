import { i18n, translate as t } from '@/platform/i18n'
import { Service, type ConfigUpdateOut } from '@/api'
import { useConfigQuery } from '@/platform/config/configUiSync'
import { requestApi } from '@/platform/api/apiResult'
import { pluginUiPost, type PluginUiActivation } from '@/platform/plugins/pluginUiRequests'
import type { SettingsValues } from '../../platform/plugins/usePluginSettingsDraft'

export function useToolList() {
  const locale = i18n.global.locale
  return useConfigQuery({
    queryKey: () => ['config', 'tool-list', locale.value],
    queryFn: () =>
      requestApi(
        () => Service.listToolConfigsApiToolConfigListGet(locale.value),
        t('core.plugins.loadFailed')
      ),
  })
}

export function useToolConfig(configUid: string) {
  const locale = i18n.global.locale
  const query = useConfigQuery({
    queryKey: () => ['config', 'tool', configUid, locale.value],
    queryFn: () =>
      requestApi(
        () => Service.getToolConfigApiToolConfigGetPost({ configUid }, locale.value),
        t('core.plugins.loadFailed')
      ),
  })
  const write = (data: SettingsValues, activation?: PluginUiActivation) => {
    const body = { configUid, data }
    return activation
      ? pluginUiPost<ConfigUpdateOut>('/api/tool_config/update', body, activation, locale.value)
      : Service.updateToolConfigApiToolConfigUpdatePost(body, locale.value)
  }
  return { query, write }
}
