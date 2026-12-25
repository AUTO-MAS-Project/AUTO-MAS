import type { ConfigSnapshot } from '@/platform/config/configUiSync'
import { apiOutcome, observeFeature } from '@/platform/telemetry/featureAnalytics'
import { assertApiSuccess } from '@/platform/api/apiResult'
import { useRequestError } from '@/platform/api/useRequestError'
import { translate as t } from '@/platform/i18n'
import {
  type ScriptUpdateIn,
  type ScriptGetOut,
  type ScriptCreateIn,
  type ScriptReorderIn,
  Service,
} from '@/api'
import type { ScriptDetail, ScriptType } from '@/platform/scripts/script'
import { fetchPluginScriptTypes } from '../plugins/usePluginScriptTypes'
import { useAudioPlayer } from '@/platform/services/useAudioPlayer'
import { maafwScriptTypeByConfigType } from '@/platform/scripts/maafwFamily'
import {
  analyticsConfigSection,
  analyticsCountBucket,
  beginAnalyticsOperation,
  getAnalyticsScriptType,
  rememberAnalyticsScriptType,
} from '@/platform/telemetry/analytics'

// 首页卫星与活动区共用在途的列表请求，完成后释放，后续读取仍取最新数据。
interface ScriptListRequest {
  promise: Promise<ScriptGetOut>
  errorNotified: boolean
}
let scriptListRequest: ScriptListRequest | null = null

const SCRIPT_TYPE_BY_CONFIG_TYPE: Record<string, ScriptType> = {
  GeneralConfig: 'General',
  MaaConfig: 'MAA',
  SrcConfig: 'SRC',
  OkwwConfig: 'Okww',
  OkNteConfig: 'OkNte',
  MaaEndConfig: 'MaaEnd',
  HSRConfig: 'HSR',
  BetterGIConfig: 'BetterGI',
  ZzzOdConfig: 'ZzzOd',
  BAAHConfig: 'BAAH',
  WhimboxConfig: 'Whimbox',
  // MaaFW 家族（MaaFW / M9A / MSS）的配置类名登记在适配条目上
  ...maafwScriptTypeByConfigType(),
}

const builtinScriptKey = (configType: string) =>
  Object.prototype.hasOwnProperty.call(SCRIPT_TYPE_BY_CONFIG_TYPE, configType)
    ? SCRIPT_TYPE_BY_CONFIG_TYPE[configType]
    : undefined

async function projectScriptDetails(response: ScriptGetOut): Promise<ScriptDetail[]> {
  const plugins = response.index.some(item => !builtinScriptKey(item.type))
    ? await fetchPluginScriptTypes()
    : undefined
  return response.index.map(item => {
    const type =
      builtinScriptKey(item.type) ??
      plugins?.byScriptConfigType.get(item.type)?.scriptKey ??
      item.type
    const config = response.data[item.uid]
    rememberAnalyticsScriptType(item.uid, type)
    const metadata = config && 'info' in config ? config.info : undefined
    const declaredName =
      metadata &&
      typeof metadata === 'object' &&
      'name' in metadata &&
      typeof metadata.name === 'string'
        ? metadata.name
        : item.type === 'GeneralConfig' && config && 'Info' in config
          ? config.Info?.Name
          : undefined
    return {
      uid: item.uid,
      type,
      scriptConfigType: item.type,
      activityGame: item.activityGame,
      name: declaredName || `${item.type}脚本`,
      config,
    }
  })
}

export function useScriptApi() {
  const { error, reportError } = useRequestError()

  // 添加脚本（支持从已有脚本复制创建）
  const addScript = async (type: ScriptType, scriptId?: string) => {
    error.value = null

    try {
      const requestData: ScriptCreateIn = {
        type,
        scriptId: scriptId || null,
      }

      const response = await Service.addScriptApiScriptsAddPost(requestData)

      assertApiSuccess(response)

      rememberAnalyticsScriptType(response.scriptId, type)
      scriptListRequest = null
      // 播放添加脚本成功音频
      const { playSound } = useAudioPlayer()
      await playSound('add_script_instance')

      return {
        scriptId: response.scriptId,
        message: response.message || t('core.apiErrors.scriptAdded'),
        data: response.data,
      }
    } catch (err) {
      reportError(err, t('core.apiErrors.scriptAddFailed'))
      return null
    }
  }

  // 列表页负责整个加载过程，包括后续的账号查询。
  const getScripts = async (
    options: {
      showError?: boolean
      read?: (snapshot: ConfigSnapshot) => void
    } = {}
  ): Promise<ScriptDetail[]> => {
    error.value = null

    let sharedRequest: ScriptListRequest | null = null
    try {
      if (!scriptListRequest) {
        const request: ScriptListRequest = {
          promise: Service.getScriptApiScriptsGetPost({}),
          errorNotified: false,
        }
        request.promise = request.promise.finally(() => {
          if (scriptListRequest === request) scriptListRequest = null
        })
        scriptListRequest = request
      }
      sharedRequest = scriptListRequest
      const response = await sharedRequest.promise
      options.read?.(response)

      assertApiSuccess(response)

      return await projectScriptDetails(response)
    } catch (err) {
      // 共享同一在途请求的多个消费者只弹一次；显式重试仍有自己的提示。
      const notify = (options.showError ?? true) && !sharedRequest?.errorNotified
      if (notify && sharedRequest) sharedRequest.errorNotified = true
      reportError(err, t('core.apiErrors.scriptListFailed'), notify)
      return []
    }
  }

  // 获取单个脚本
  const getScript = async (scriptId: string): Promise<ScriptDetail | null> => {
    error.value = null

    try {
      const response = await Service.getScriptApiScriptsGetPost({ scriptId })

      assertApiSuccess(response)

      // 检查是否有数据返回
      if (response.index.length === 0) {
        throw new Error(t('core.edit.scriptDoesNotExist'))
      }

      const [script] = await projectScriptDetails(response)
      return script
    } catch (err) {
      reportError(err, t('core.apiErrors.scriptLoadFailed'))
      return null
    }
  }

  // 删除脚本
  const deleteScript = async (scriptId: string): Promise<boolean> => {
    error.value = null

    try {
      const response = await observeFeature(
        'script_manage_finished',
        { action: 'delete', script_type: getAnalyticsScriptType(scriptId), count_bucket: '1' },
        () => Service.deleteScriptApiScriptsDeletePost({ scriptId }),
        apiOutcome
      )

      assertApiSuccess(response)

      scriptListRequest = null
      // 播放删除脚本成功音频
      const { playSound } = useAudioPlayer()
      await playSound('delete_script_instance')

      return true
    } catch (err) {
      reportError(err, t('core.apiErrors.scriptDeleteFailed'))
      return false
    }
  }

  // 更新脚本
  const updateScript = async (
    scriptId: string,
    data: Record<string, unknown>
  ): Promise<boolean> => {
    const operation = beginAnalyticsOperation('config_write_finished')
    const dimensions = {
      owner_kind: 'script' as const,
      section_kind: analyticsConfigSection(data),
      script_type: getAnalyticsScriptType(scriptId),
    }
    error.value = null

    try {
      // 脚本保存只提交字段，嵌套用户和通知配置由各自接口维护。
      const dataToSend: Record<string, unknown> = { ...data }
      delete dataToSend.users
      delete dataToSend.custom_webhooks
      delete dataToSend.UserData
      delete dataToSend.Notify_CustomWebhooks
      delete dataToSend.ui

      const response = await Service.updateScriptApiScriptsUpdatePost({
        scriptId,
        data: dataToSend as ScriptUpdateIn['data'],
      })

      assertApiSuccess(response)

      scriptListRequest = null
      operation.finish({ ...dimensions, outcome: 'success' })
      return true
    } catch (err) {
      operation.finish({ ...dimensions, outcome: 'failure' })
      reportError(err, t('core.apiErrors.scriptSaveFailed'))
      return false
    }
  }

  // 重新排序脚本
  const reorderScript = async (scriptIds: string[]): Promise<boolean> => {
    error.value = null

    try {
      const requestData: ScriptReorderIn = {
        indexList: scriptIds,
      }

      const response = await observeFeature(
        'script_manage_finished',
        {
          action: 'reorder',
          script_type: scriptIds.length > 1 ? 'multi' : getAnalyticsScriptType(scriptIds[0] ?? ''),
          count_bucket: analyticsCountBucket(scriptIds.length),
        },
        () => Service.reorderScriptApiScriptsOrderPost(requestData),
        apiOutcome
      )

      assertApiSuccess(response)

      scriptListRequest = null
      return true
    } catch (err) {
      reportError(err, t('core.apiErrors.scriptOrderFailed'))
      return false
    }
  }

  return {
    error,
    addScript,
    getScripts,
    getScript,
    deleteScript,
    updateScript,
    reorderScript,
  }
}
