import { Service } from '@/api'
import { fetchPluginScriptTypes } from '@/platform/plugins/usePluginScriptTypes'
import type { PluginScriptTypes } from '@/platform/plugins/pluginScriptTypes'
import { translate as t } from '@/platform/i18n'
import { getApiErrorMessage } from '@/platform/api/apiError'
import { toScriptListUser, type ScriptListUser } from '../scriptListModel'

const logger = window.electronAPI.getLogger('脚本列表')

export async function getScriptUsers(
  scriptId: string,
  plugins?: PluginScriptTypes
): Promise<{ users: ScriptListUser[]; error: string | null }> {
  try {
    const response = await Service.getUserApiScriptsUserGetPost({ scriptId })
    if (response.code !== 200)
      throw new Error(response.message || t('core.apiErrors.userListFailed'))
    const types = plugins ?? (await fetchPluginScriptTypes())
    const users = response.index.flatMap(index => {
      const user = toScriptListUser(
        scriptId,
        index,
        response.data[index.uid],
        types.byUserConfigType.get(index.type)
      )
      return user ? [user] : []
    })
    return { users, error: null }
  } catch (err) {
    const detail = getApiErrorMessage(err, t('core.apiErrors.userListFailed'))
    logger.warn(`获取脚本 ${scriptId} 的用户数据失败: ${detail}`)
    return { users: [], error: detail }
  }
}
