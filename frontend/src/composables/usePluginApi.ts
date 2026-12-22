import { waitForBackgroundTask } from '@/services/backgroundTasks'
import { onScopeDispose } from 'vue'
import { getPluginRegistry } from './usePluginScriptTypes'
import {
  Service,
  type ConfigUpdateOut,
  type PluginConfigUpdateIn,
  type OutBase,
} from '@/api'
import { i18n, translate as t } from '@/i18n'
import { ApiResponseError, requestApi } from '@/utils/apiResult'
import { beginAnalyticsOperation } from '@/utils/analytics'
import { pluginUiPost, type PluginUiActivation } from '@/utils/pluginUiRequests'
import type { PluginConflictReport } from '../../electron/services/runtime/pluginConflictReport'

type Action = 'enable' | 'disable' | 'reload' | 'uninstall' | 'install' | 'refresh' | 'config'

let catalogRefreshRequest: Promise<OutBase> | undefined

export class OperationResultError extends Error {
  constructor(
    readonly outcome: 'failure' | 'cancelled' | 'unknown',
    reason?: string,
    readonly conflictReport?: PluginConflictReport
  ) {
    // 用明确的命令结果传递遥测分类，避免根据翻译后的错误文本判断状态。
    super(
      reason ??
        t(
          outcome === 'cancelled'
            ? 'core.plugins.actionCancelled'
            : outcome === 'failure'
              ? 'core.plugins.actionFailed'
              : 'core.plugins.outcomeUnknown'
        )
    )
  }
}

export function usePluginApi() {
  // 统一插件配置读取、保存和独立命令提交；每个用户操作只记录一次真实完成结果。
  let disposed = false
  onScopeDispose(() => {
    // 页面释放后停止普通命令的轮询。
    disposed = true
  })
  const locale = () => /* 读取插件请求使用的当前界面语言。 */ i18n.global.locale.value
  const perform = async <T extends OutBase>(action: Action, invoke: () => PromiseLike<T>) => {
    // 围绕保存或完整命令流程记录结果；受理成功不提前计为命令完成。
    const observation = beginAnalyticsOperation('plugin_action_finished')
    let outcome: 'success' | 'failure' | 'cancelled' | 'unknown' = 'unknown'
    try {
      const result = await invoke()
      outcome = 'success'
      return result
    } catch (error) {
      if (error instanceof OperationResultError) outcome = error.outcome
      else if (error instanceof ApiResponseError) outcome = 'failure'
      throw error
    } finally {
      observation.finish({ action, outcome })
    }
  }
  const refreshCatalog = (trigger: 'manual' | 'automatic' = 'manual') => {
    // 跨页面共用正在进行的刷新，只观察实际发起的手动批次。
    if (catalogRefreshRequest) return catalogRefreshRequest
    const request = () =>
      requestApi(
        () => Service.refreshPluginCatalogApiPluginCatalogRefreshPost(locale(), {}),
        t('core.plugins.actionFailed')
      )
    catalogRefreshRequest = (
      trigger === 'automatic' ? request() : perform('refresh', request)
    ).finally(() => {
      catalogRefreshRequest = undefined
    })
    return catalogRefreshRequest
  }
  const submitTrigger = async (
    action: Action,
    key: string,
    submit: () => Promise<ConfigUpdateOut>
  ) => {
    const accepted = await requestApi(submit, t('core.plugins.actionFailed'))
    const taskId = accepted.triggerTasks?.[key]
    if (!taskId) throw new OperationResultError('unknown')
    const result = await waitForBackgroundTask(taskId, () => disposed)
    if (!result) throw new OperationResultError('unknown')
    if (result.state === 'succeeded') return accepted
    if (result.state === 'failed' || result.state === 'timed_out') {
      const reason = result.message || undefined
      const outcome: unknown = result.detail?.outcome
      if (action === 'install' && (outcome === 'unsolvable' || outcome === 'query_incomplete')) {
        const packages: unknown = result.detail?.conflicts
        const conflicts =
          outcome === 'unsolvable' && Array.isArray(packages)
            ? packages.flatMap((packageName: unknown) =>
                typeof packageName === 'string'
                  ? [{ packageName, requirements: [], dependents: [] }]
                  : []
              )
            : []
        throw new OperationResultError('failure', reason, {
          operationId: taskId,
          outcome,
          stage: 'candidate.solve',
          message: reason || t('core.plugins.actionFailed'),
          conflicts,
          retryable: outcome === 'query_incomplete',
        })
      }
      throw new OperationResultError('failure', reason)
    }
    if (result.state === 'cancelled') throw new OperationResultError('cancelled')
    throw new OperationResultError('unknown')
  }

  const runCommand = (
    action: Exclude<Action, 'config' | 'refresh'>,
    uid: string
  ) =>
    perform(action, async (): Promise<ConfigUpdateOut> => {
      return await submitTrigger(action, `info.${action}`, () =>
        action === 'install'
          ? Service.updatePluginCatalogApiPluginCatalogUpdatePost(
              { metaId: uid, data: { info: { install: true } } },
              locale()
            )
          : Service.updatePluginRegistryApiPluginRegistryUpdatePost(
              { recordId: uid, data: { info: { [action]: true } } },
              locale()
            )
      )
    })
  const writeConfig = (body: PluginConfigUpdateIn, activation?: PluginUiActivation) =>
    activation
      ? pluginUiPost<ConfigUpdateOut>('/api/plugin_config/update', body, activation)
      : Service.updatePluginConfigApiPluginConfigUpdatePost(body, locale())
  return {
    runCommand,
    writeConfig,
    runConfigAction: (key: string, submit: () => Promise<ConfigUpdateOut>) =>
      perform('config', () => submitTrigger('config', key, submit)),
    getRegistry: getPluginRegistry,
    getCatalog: (language = locale()) =>
      /* 读取市场条目与安装字段的 UI 属性。 */ requestApi(
        () => Service.getPluginCatalogApiPluginCatalogGetPost({}, language),
        t('core.plugins.marketLoadFailed')
      ),
    refreshCatalog,
    getConfig: (recordId: string) =>
      /* 读取插件自有配置及其独立配置 UID。 */ requestApi(
        () => Service.getPluginConfigApiPluginConfigGetPost({ recordId }, locale()),
        t('core.plugins.settingsLoadFailed')
      ),
    updateConfig: (body: PluginConfigUpdateIn, activation?: PluginUiActivation) =>
      perform('config', () =>
        requestApi(() => writeConfig(body, activation), t('core.plugins.actionFailed'))
      ),
  }
}
