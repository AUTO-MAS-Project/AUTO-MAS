import { waitForBackgroundTask } from '@/services/backgroundTasks'
import { onScopeDispose } from 'vue'
import { getPluginRegistry } from './usePluginScriptTypes'
import {
  Service,
  PluginInstallation,
  type ConfigUpdateOut,
  type PluginConfigUpdateIn,
  type OutBase,
} from '@/api'
import { i18n, translate as t } from '@/i18n'
import { ApiResponseError, requestApi } from '@/utils/apiResult'
import { beginAnalyticsOperation } from '@/utils/analytics'
import { managesBackendProcess } from '@/utils/environment'
import {
  beginIntentionalBackendRestart,
  endIntentionalBackendRestart,
} from '@/composables/useAppLifecycle'
import { reconnectNow } from '@/services/websocket/connection'
import { pluginUiPost, type PluginUiActivation } from '@/utils/pluginUiRequests'
import type { PluginConflictReport } from '../../electron/services/runtime/pluginConflictReport'

type Action = 'enable' | 'disable' | 'reload' | 'uninstall' | 'install' | 'refresh' | 'config'
export type InstallationStage = 'running' | 'cancelling' | 'waiting' | 'restarting' | 'recovering'
export type InstallationProgressHandler = (stage: InstallationStage, detail?: string | null) => void
export interface RunCommandOptions {
  /** 安装流程在取得后台任务句柄前收到用户取消请求时返回 true。 */
  cancelRequested?: () => boolean
}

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

/** 安装记录已失败且带着原因时取出原因，否则为空（界面回落到「操作失败」）。 */
const failureReason = (installation: PluginInstallation | null | undefined) =>
  installation?.state === PluginInstallation.state.FAILED
    ? installation.message || undefined
    : undefined

export function usePluginApi() {
  // 统一插件配置读取、保存和独立命令提交；每个用户操作只记录一次真实完成结果。
  let disposed = false
  onScopeDispose(() => {
    // 页面释放后停止普通命令的轮询。
    disposed = true
  })
  const locale = () => /* 读取插件请求使用的当前界面语言。 */ i18n.global.locale.value
  const pause = (ms = 500) =>
    /* 按固定间隔查询后台命令，避免连续请求。 */ new Promise<void>(resolve => {
      window.setTimeout(resolve, ms)
    })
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
  const finishInstallation = async (
    metaId: string,
    onProgress?: InstallationProgressHandler,
    prepared?: PluginInstallation
  ) => {
    // 下载与候选准备结束后，继续确认跨进程安装；准备受理不计为安装成功。
    const get = () =>
      requestApi(
        () => Service.getPluginInstallationApiPluginInstallationGetPost({ metaId }),
        t('core.plugins.actionFailed')
      )
    const installation = prepared ?? (await get()).data
    if (!installation || installation.state === PluginInstallation.state.SUCCEEDED) return
    if (installation.state === PluginInstallation.state.FAILED)
      throw new OperationResultError('failure', installation.message ?? undefined)
    if (!managesBackendProcess() || !window.electronAPI?.backendRestart) {
      throw new OperationResultError('unknown', installation.message ?? undefined)
    }
    const body = { installationId: installation.installationId }
    let reserved = false
    let requested = false
    let restarting = false
    try {
      if (disposed) throw new OperationResultError('unknown')
      onProgress?.('waiting')
      while (!reserved) {
        if (disposed) throw new OperationResultError('unknown')
        requested = true
        const response = await requestApi(
          () => Service.preparePluginInstallationRestartApiPluginInstallationRestartPost(body),
          t('core.plugins.actionFailed')
        )
        reserved = response.ready === true
        if (!reserved) await pause()
      }
      if (disposed) throw new OperationResultError('unknown')
      onProgress?.('restarting')
      beginIntentionalBackendRestart('插件依赖更新')
      restarting = true
      const result = await window.electronAPI.backendRestart('update')
      if (!result.success) {
        // 失败进程可能已退出；读不到 HTTP 状态也须执行这次交接唯一允许的恢复重启。
        const progress = await get().catch(() => null)
        // 后端记下的失败原因交给界面；恢复后读到的更新，以它为准。
        let reason = failureReason(progress?.data)
        if (
          progress === null ||
          progress.data?.state === PluginInstallation.state.FAILED ||
          progress.data?.state === PluginInstallation.state.APPLYING
        ) {
          // 启动未确认成功时，新进程按既有交接记录恢复旧环境；最多恢复一次。
          if (!disposed) onProgress?.('recovering')
          const restored = await window.electronAPI.backendRestart('recovery')
          if (restored.success) {
            await reconnectNow('插件环境恢复')
            reason = failureReason((await get().catch(() => null))?.data) ?? reason
          }
        }
        throw new OperationResultError('failure', reason)
      }
      await reconnectNow('插件环境更新完成')
      const progress = (await get()).data
      if (progress?.state === PluginInstallation.state.FAILED)
        throw new OperationResultError('failure', progress.message ?? undefined)
      if (progress?.state !== PluginInstallation.state.SUCCEEDED)
        throw new OperationResultError('unknown')
    } finally {
      if (restarting) endIntentionalBackendRestart('插件安装重启流程结束')
      if (requested) {
        try {
          await Service.resumeAfterPluginInstallationRestartApiPluginInstallationResumePost(body)
        } catch {
          window.electronAPI.getLogger('插件安装').warn('重启资格未能归还，请检查后端连接')
        }
      }
    }
  }
  const cancelInstall = (uid: string) =>
    /* 写入 False 取消该市场条目在途的安装触发器。 */ requestApi(
      () =>
        Service.updatePluginCatalogApiPluginCatalogUpdatePost(
          { metaId: uid, data: { info: { install: false } } },
          locale()
        ),
      t('core.plugins.actionFailed')
    )
  const submitTrigger = async (
    action: Action,
    key: string,
    submit: () => Promise<ConfigUpdateOut>,
    onProgress?: InstallationProgressHandler,
    options?: RunCommandOptions & { cancelAfterSubmit?: () => Promise<unknown> }
  ) => {
    const accepted = await requestApi(submit, t('core.plugins.actionFailed'))
    const taskId = accepted.triggerTasks?.[key]
    if (!taskId) throw new OperationResultError('unknown')
    // 安装请求已发出但回执尚未到达时取消：任务句柄随回执返回后立即写入 False 定向取消，
    // 避免取消请求先到、后端还没有触发器可取消而让安装照常开始。
    if (action === 'install' && options?.cancelRequested?.()) {
      onProgress?.('cancelling')
      await options.cancelAfterSubmit?.()
    }
    const result = await waitForBackgroundTask(
      taskId,
      () => disposed,
      data => {
        if (action !== 'install') return
        if (data.state === 'running') onProgress?.('running', data.message ?? null)
        else if (data.state === 'cancelling') onProgress?.('cancelling')
      }
    )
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
    uid: string,
    onProgress?: InstallationProgressHandler,
    options?: RunCommandOptions
  ) =>
    perform(action, async (): Promise<ConfigUpdateOut> => {
      if (action === 'install') {
        // 页面重建或重启交接响应丢失后，可继续原候选，不重复提交安装命令。
        const pending = await requestApi(
          () => Service.getPluginInstallationApiPluginInstallationGetPost({ metaId: uid }),
          t('core.plugins.actionFailed')
        )
        // 状态查询期间用户点了取消：查询回来后在提交前收口，不创建安装任务。
        if (options?.cancelRequested?.()) throw new OperationResultError('cancelled')
        if (pending.data?.state === PluginInstallation.state.WAITING_RESTART) {
          await finishInstallation(uid, onProgress, pending.data)
          return { code: 200, status: 'success' }
        }
      }
      const result = await submitTrigger(
        action,
        `info.${action}`,
        () =>
          action === 'install'
            ? Service.updatePluginCatalogApiPluginCatalogUpdatePost(
                { metaId: uid, data: { info: { install: true } } },
                locale()
              )
            : Service.updatePluginRegistryApiPluginRegistryUpdatePost(
                { recordId: uid, data: { info: { [action]: true } } },
                locale()
              ),
        onProgress,
        action === 'install'
          ? { ...options, cancelAfterSubmit: () => cancelInstall(uid) }
          : undefined
      )
      if (action === 'install') await finishInstallation(uid, onProgress)
      return result
    })
  const writeConfig = (body: PluginConfigUpdateIn, activation?: PluginUiActivation) =>
    activation
      ? pluginUiPost<ConfigUpdateOut>('/api/plugin_config/update', body, activation)
      : Service.updatePluginConfigApiPluginConfigUpdatePost(body, locale())
  return {
    runCommand,
    cancelInstall,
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
