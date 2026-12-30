import { computed, inject, provide, ref, watch, type InjectionKey, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import { activeActions } from '@/core/services/backgroundTasks'
import { usePluginApi } from '@/core/plugins/usePluginApi'
import { apiErrorMessage } from '@/core/api/apiResult'
import { useActivePluginInstalls } from './useActivePluginInstalls'
import {
  actionEditable,
  type InstalledFilter,
  type InstalledPluginView,
  type InstalledStatusFilter,
  type LifecycleAction,
  type MarketFilter,
} from './pluginCenterModel'
import {
  createPluginOperationLock,
  type PluginOperationAction,
  type PluginOperationLock,
} from './pluginOperationLock'
import type { MarketPrimaryTagId } from './pluginMarketTags'
import { usePluginCenterData, type PluginCenterData } from './usePluginCenterData'
import { usePluginBatch, type PluginBatchController } from './usePluginBatch'
import { usePluginInstallation, type PluginInstallationController } from './usePluginInstallation'

export type PluginCenterTab = 'installed' | 'market'
export type InstalledViewMode = 'list' | 'grid'

export interface LifecycleBatchResult {
  succeeded: number
  failed: number
  error?: unknown
}

export interface PluginCenterContext {
  data: PluginCenterData
  installation: PluginInstallationController
  lock: PluginOperationLock
  batch: PluginBatchController
  /** 外壳工具条的搜索与筛选，按页签分开保存。 */
  installedQuery: Ref<string>
  installedFilter: Ref<InstalledFilter>
  installedTag: Ref<MarketPrimaryTagId | null>
  installedStatus: Ref<InstalledStatusFilter>
  /** 已安装页签的列表 / 网格展示方式，跨页签切换和重启保留。 */
  installedViewMode: Ref<InstalledViewMode>
  marketQuery: Ref<string>
  marketFilter: Ref<MarketFilter>
  marketTag: Ref<MarketPrimaryTagId | null>
  marketHideInstalled: Ref<boolean>
  /**
   * 提交启用、停用或重载命令：占用全局插件操作锁，按界面提示判断可否执行，
   * 完成后提示并回读列表与用量。确认与拦截弹层由调用方先处理（见 lifecycleDecision）。
   */
  runLifecycle(view: InstalledPluginView, action: Exclude<LifecycleAction, 'uninstall'>): Promise<boolean>
  /** 批量启用/停用：按顺序执行并只回读一次列表，确认与拦截由调用方先处理。 */
  runLifecycleBatch(
    views: readonly InstalledPluginView[],
    action: 'enable' | 'disable'
  ): Promise<LifecycleBatchResult>
}

const pluginActions = new Set<string>(['enable', 'disable', 'reload'])
const isPluginAction = (field: string): field is PluginOperationAction => pluginActions.has(field)

const PLUGIN_CENTER_KEY: InjectionKey<PluginCenterContext> = Symbol('plugin-center')
const MARKET_HIDE_INSTALLED_KEY = 'auto-mas.pluginCenter.hideInstalled'
const INSTALLED_VIEW_MODE_KEY = 'auto-mas.pluginCenter.installedViewMode'

const readMarketHideInstalled = () => {
  try {
    const stored = localStorage.getItem(MARKET_HIDE_INSTALLED_KEY)
    return stored === null ? true : stored === 'true'
  } catch {
    return true
  }
}

const readInstalledViewMode = (): InstalledViewMode => {
  try {
    // 首次进入和存储不可用时默认网格；只有用户手动切到列表并保存后才保持列表。
    return localStorage.getItem(INSTALLED_VIEW_MODE_KEY) === 'list' ? 'list' : 'grid'
  } catch {
    return 'grid'
  }
}

/** 外壳调用一次：建立取数、安装状态与操作锁，并向三个页签提供。 */
export function providePluginCenter(): PluginCenterContext {
  const { t } = useI18n()
  const api = usePluginApi()
  const data = usePluginCenterData()
  const activePluginTriggers = computed(() =>
    data.operationDocuments.value.flatMap(document =>
      activeActions(document.ui?.hints).flatMap(({ group, field }) =>
        group === 'info' && isPluginAction(field) ? [{ uid: document.uid, action: field }] : []
      )
    )
  )
  const batch = usePluginBatch(data.reload, () => data.installed.value)
  const activeBatchInstalls = useActivePluginInstalls()
  const lock = createPluginOperationLock(() =>
    batch.running.value || batch.state.value.phase === 'confirm'
      ? { uid: batch.draft.value.installs[0]?.uid ?? '', action: 'install' }
      : (activePluginTriggers.value[0] ?? null)
  )
  watch(activePluginTriggers, (next, previous) => {
    if (
      previous.some(
        trigger =>
          !next.some(current => current.uid === trigger.uid && current.action === trigger.action)
      )
    )
      void data.reload()
  })
  const installation = usePluginInstallation(lock, {
    onInstalled: data.reload,
    batch,
    activeInstalls: () => {
      const hinted = activeBatchInstalls.installs.value.map(install => ({
        uid: install.configUid,
        phase: install.phase,
        detail: install.message,
        progressPercent: install.progressPercent,
        downloadedBytes: install.downloadedBytes ?? null,
        totalBytes: install.totalBytes ?? null,
        cancelling: install.cancelling,
      }))
      const hintedUids = new Set(hinted.map(item => item.uid))
      const triggers = activePluginTriggers.value
        .filter(trigger => trigger.action === 'install' && !hintedUids.has(trigger.uid))
        .map(trigger => ({ uid: trigger.uid }))
      return [...hinted, ...triggers]
    },
    latest: uid => data.market.value.find(entry => entry.uid === uid)?.document,
    meta: uid => {
      const view = data.market.value.find(entry => entry.uid === uid)
      return view
        ? {
            name: view.name,
            icon: view.icon,
            version: view.version,
            installedVersion: view.installedVersion,
          }
        : null
    },
  })

  const runLifecycle = async (view: InstalledPluginView, action: Exclude<LifecycleAction, 'uninstall'>) => {
    if (!actionEditable(view, action) || !lock.acquire({ uid: view.uid, action })) return false
    try {
      const result = await api.runCommand(action, view.uid)
      message.success(result.message || t('core.plugins.actionComplete'))
      await data.reload()
      return true
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      return false
    } finally {
      lock.release()
    }
  }

  const runLifecycleBatch = async (
    views: readonly InstalledPluginView[],
    action: 'enable' | 'disable'
  ): Promise<LifecycleBatchResult> => {
    const targets = views.filter(view => actionEditable(view, action))
    if (!targets.length || !lock.acquire({ uid: targets[0].uid, action }))
      return { succeeded: 0, failed: views.length }
    let succeeded = 0
    let error: unknown
    try {
      for (const view of targets) {
        try {
          await api.runCommand(action, view.uid)
          succeeded += 1
        } catch (caught) {
          error = caught
        }
      }
      await data.reload()
      return { succeeded, failed: targets.length - succeeded, error }
    } finally {
      lock.release()
    }
  }

  const marketHideInstalled = ref(readMarketHideInstalled())
  watch(marketHideInstalled, value => {
    try {
      localStorage.setItem(MARKET_HIDE_INSTALLED_KEY, String(value))
    } catch {
      // 存储不可用时仍保留当前会话内的选择。
    }
  })
  const installedViewMode = ref<InstalledViewMode>(readInstalledViewMode())
  watch(installedViewMode, value => {
    try {
      localStorage.setItem(INSTALLED_VIEW_MODE_KEY, value)
    } catch {
      // 存储不可用时仍保留当前会话内的选择。
    }
  })
  const context: PluginCenterContext = {
    data,
    installation,
    lock,
    batch,
    installedQuery: ref(''),
    installedFilter: ref<InstalledFilter>('all'),
    installedTag: ref<MarketPrimaryTagId | null>(null),
    installedStatus: ref<InstalledStatusFilter>('all'),
    installedViewMode,
    marketQuery: ref(''),
    marketFilter: ref<MarketFilter>('all'),
    marketTag: ref<MarketPrimaryTagId | null>(null),
    marketHideInstalled,
    runLifecycle,
    runLifecycleBatch,
  }
  provide(PLUGIN_CENTER_KEY, context)
  return context
}

/** 三个页签与它们的子组件取插件中心上下文；必须在外壳之内使用。 */
export function usePluginCenter(): PluginCenterContext {
  const context = inject(PLUGIN_CENTER_KEY, null)
  if (!context) throw new Error('usePluginCenter() 只能在插件中心外壳内使用')
  return context
}
