import { useConfigLoader, type ConfigSnapshot } from '@/host/config/configUiSync'
import { getScriptUsers } from './public/users'
import { ref, watch } from 'vue'
import { restoreScriptListScroll } from '@/modules/scripts/scriptListScroll'
import { fetchPluginScriptTypes } from '@/host/plugins/usePluginScriptTypes'
import { useScriptApi } from '@/host/scripts/useScriptApi'
import { translate as t } from '@/host/i18n'
import { getApiErrorMessage } from '@/host/api/apiError'
import { toScriptListItem, type ScriptListItem } from './scriptListModel'

const logger = window.electronAPI.getLogger('脚本列表')

export function useScriptList() {
  const { getScripts, loading, error: requestError } = useScriptApi()
  const error = ref<string | null>(null)
  const scripts = ref<ScriptListItem[]>([])
  const loadedOnce = ref(false)
  // 等成功读取的列表渲染完成，再恢复并消费已记住的位置。
  watch(scripts, restoreScriptListScroll, { flush: 'post' })

  // 列表仅获取并组合展示数据，不重建专项配置或参与配置保存。
  const getScriptsWithUsers = async (
    read?: (snapshot: ConfigSnapshot) => void
  ): Promise<ScriptListItem[]> => {
    loading.value = true
    try {
      // 列表页呈现失败原因与重试，避免请求层再弹同一错误。
      const [scripts, plugins] = await Promise.all([
        getScripts(false, {
          showError: false,
          read: response => {
            read?.(response)
          },
        }),
        fetchPluginScriptTypes(read),
      ])
      error.value = requestError.value
      return await Promise.all(
        scripts.map(async script => {
          const result = await getScriptUsers(script.uid, plugins)
          return {
            ...toScriptListItem(
              script,
              result.users,
              result.error,
              plugins.byScriptKey.get(script.type)
            ),
            iconSrc: plugins.byScriptKey.get(script.type)?.iconSrc,
          }
        })
      )
    } finally {
      loading.value = false
    }
  }

  const loadScripts = useConfigLoader(['config', 'script-list'], async read => {
    try {
      const result = await getScriptsWithUsers(read)
      if (!error.value) scripts.value = result
    } catch (failure) {
      const errorMsg = getApiErrorMessage(failure, t('core.apiErrors.scriptListFailed'))
      logger.error(`加载脚本列表失败: ${errorMsg}`)
      error.value = errorMsg
    } finally {
      // 首次加载结束（不论成功失败）后置位，避免初始闪烁
      loadedOnce.value = true
    }
  })

  return { scripts, loadedOnce, loadScripts, loading, error }
}
