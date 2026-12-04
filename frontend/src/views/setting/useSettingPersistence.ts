// 设置页持有数据，这里统一处理字段补丁、规范化回读和 Electron 同步。
import { useConfigLoader } from '@/services/configUiSync'
import { computed, ref, toRaw, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { PluginUiActivation } from '@/utils/pluginUiRequests'
import type { GlobalConfig } from '@/api'
import { useSaveQueue } from '@/composables/useSaveQueue'
import { useSettingsApi } from '@/composables/useSettingsApi'
import { invalidateVoiceSettingsCache } from '@/composables/useAudioPlayer'
import { setTelemetryEnabled } from '@/utils/sentry'
import { updateInfo } from '@/composables/useVersionService'
import { useSettingSaveState } from './useSettingSaveState'
import type {
  DynamicSettingChangeHandler,
  SettingChangeHandler,
  SettingGroupChangeHandler,
} from './settingTypes'

const logger = window.electronAPI.getLogger('设置')

// 这几类配置 Electron 主进程也要用（托盘、自启、更新源等），保存后同步过去
const ELECTRON_SYNCED_CATEGORIES = new Set<keyof GlobalConfig>([
  'UI',
  'Start',
  'Update',
  'Function',
])

// 后端会规范化这些字段的值（加密存储 / URL 校验），保存后要回读；其余字段本地应用即可
const NORMALIZED_SETTING_KEYS = new Set([
  'Replay.Password',
  'Notify.KoishiServerAddress',
  'Notify.OpenClawQQClientSecret',
  'Notify.AuthorizationCode',
  'Update.MirrorChyanCDK',
])

export function useSettingPersistence(settings: GlobalConfig, restartPolling: () => Promise<void>) {
  const { t } = useI18n()
  // loading 随保存链路一起暴露给页面，tabs 的加载态才能反映真实请求
  const { loading: apiLoading, getSettings, updateSettings } = useSettingsApi()
  const saveQueue = useSaveQueue()
  const loading = computed(() => apiLoading.value || saveQueue.isSaving.value)
  const configUid = ref('')
  let lastSnapshot: GlobalConfig | undefined

  // 头部反馈跟着保存队列走：入队即「保存中」，排空后按有无失败结算。
  // 只在真的保存过之后才结算，避免进页面时凭空闪一次「已保存」。
  const saveState = useSettingSaveState()
  watch(saveQueue.isSaving, saving => {
    if (saving) saveState.markSaving()
    else if (saveState.state.phase === 'saving') saveState.settle()
  })
  // 失败的改动留一份重放入口，供头部「重试」重新提交；同一字段成功后丢弃旧入口，
  // 否则重试会把已被后续改动覆盖的旧值再写回去。
  type FailedRetry = { category: string; keys: string[]; replay: () => Promise<unknown> }
  const failedRetries = new Map<string, FailedRetry>()
  let groupRetrySeq = 0
  const dropSuperseded = (category: string, keys: string[]) => {
    for (const key of keys) failedRetries.delete(`${category}.${key}`)
    for (const [id, entry] of failedRetries) {
      if (entry.category === category && entry.keys.some(key => keys.includes(key)))
        failedRetries.delete(id)
    }
  }
  saveState.registerRetry(async () => {
    for (const [id, entry] of [...failedRetries]) {
      failedRetries.delete(id)
      await entry.replay()
    }
  })

  const syncConfigToElectron = async (data: GlobalConfig) => {
    try {
      if (window.electronAPI?.syncBackendConfig) {
        // toRaw 剥掉 reactive 代理：Electron IPC 的结构化克隆不支持 Proxy，直接传会报
        // "An object could not be cloned"（对已是普通对象的入参 toRaw 原样返回）
        await window.electronAPI.syncBackendConfig({
          UI: toRaw(data.UI),
          Start: toRaw(data.Start),
          Update: toRaw(data.Update),
          Function: toRaw(data.Function),
        })
        logger.info('配置已同步到 Electron')
      }
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`同步配置到 Electron 失败: ${errorMsg}`)
    }
  }

  // 刷新设置数据（只在后端会改写值的字段保存后才需要整份回读）
  const refreshSettings = useConfigLoader(['config', 'settings'], async read => {
    const data = await getSettings(snapshot => {
      read(snapshot)
      configUid.value = snapshot.uiSources?.[0] ?? ''
    })
    if (data) {
      const next = structuredClone(data)
      for (const category of Object.keys(data) as (keyof GlobalConfig)[]) {
        const current = settings[category] as Record<string, unknown> | undefined
        const saved = lastSnapshot?.[category] as Record<string, unknown> | undefined
        const fresh = next[category] as Record<string, unknown> | undefined
        if (!current || !saved || !fresh) continue
        for (const [key, value] of Object.entries(current)) {
          if (JSON.stringify(value) !== JSON.stringify(saved[key])) fresh[key] = value
        }
      }
      lastSnapshot = data
      Object.assign(settings, next)
      await syncConfigToElectron(data)
    }
  })

  // 保存设置 - 只发送修改的字段（遵循最小原则）
  const saveSettings = async (
    category: keyof GlobalConfig,
    changes: Record<string, unknown>,
    activation?: PluginUiActivation
  ): Promise<boolean> => {
    try {
      const updateData: GlobalConfig = { [category]: changes }
      const result = await updateSettings(updateData, activation)
      if (!result) {
        // 请求层已提示后端原因，保留当前输入供重试。
        return false
      }
      return true
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`设置保存失败: ${errorMsg}`)
      message.error(t('core.setting.toast.saveFailed'))
      return false
    }
  }

  // 保存成功后本地应用这次变更，不再整份回读
  const applyLocalSettingChange = async (
    category: keyof GlobalConfig,
    key: string,
    value: unknown
  ) => {
    const section = settings[category] as Record<string, unknown> | undefined
    if (!section) {
      await refreshSettings()
      return
    }
    section[key] = value
    const saved = lastSnapshot?.[category] as Record<string, unknown> | undefined
    if (saved) saved[key] = value
    if (ELECTRON_SYNCED_CATEGORIES.has(category)) await syncConfigToElectron(settings)
  }

  // 返回本次保存是否成功，供子组件在失败时跳过成功提示；统一经 setting 串行队列防乱序与竞态
  const runDynamicSettingChange = async (
    category: keyof GlobalConfig,
    key: string,
    value: unknown
  ): Promise<boolean> => {
    // 只发送修改的字段
    const changes = { [key]: value }
    const success = await saveSettings(category, changes)

    if (!success) {
      if (category === 'Replay') throw new Error(t('core.setting.toast.saveFailed'))
      return false
    }

    if (NORMALIZED_SETTING_KEYS.has(`${category}.${key}`)) {
      await refreshSettings()
    } else {
      await applyLocalSettingChange(category, key, value)
    }
    // 音频播放器缓存了语音设置，改了就让它下次重读
    if (category === 'Voice') invalidateVoiceSettingsCache()

    if (category === 'Function' && key === 'IfEnableTelemetry') {
      setTelemetryEnabled(Boolean(value))
    }

    // 处理托盘相关配置（需要额外的实时更新调用）
    if (category === 'UI' && key === 'IfShowTray') {
      try {
        if (window.electronAPI?.updateTraySettings) {
          await window.electronAPI.updateTraySettings({ [key]: value })
        }
      } catch (error) {
        const errorMsg = error instanceof Error ? error.message : String(error)
        logger.error(`更新托盘失败: ${errorMsg}`)
        message.error(t('core.setting.toast.trayUpdateFailed'))
      }
    }

    // 处理自动更新配置 - 重启更新检查轮询
    if (category === 'Update' && key === 'IfAutoUpdate') {
      try {
        await restartPolling()
      } catch (error) {
        const errorMsg = error instanceof Error ? error.message : String(error)
        logger.error(`重启更新检查失败: ${errorMsg}`)
        message.error(t('core.setting.toast.updateCheckFailed'))
      }
    }

    // 暂停状态变化时立即清掉标题栏的"检测到更新"旧提示
    if (category === 'Update' && key === 'PauseUntil') {
      updateInfo.value = null
    }

    return true
  }

  const handleDynamicSettingChange: DynamicSettingChangeHandler = (category, key, value) => {
    const id = `${category}.${key}`
    const register = () =>
      failedRetries.set(id, {
        category,
        keys: [key],
        replay: () => handleDynamicSettingChange(category, key, value),
      })
    return saveQueue.enqueue(async () => {
      try {
        const success = await runDynamicSettingChange(category, key, value)
        if (success) {
          dropSuperseded(category, [key])
          return true
        }
        register()
        saveState.recordFailure()
        return false
      } catch (error) {
        register()
        saveState.recordFailure()
        throw error
      }
    }, id)
  }

  const handleSettingChange: SettingChangeHandler = handleDynamicSettingChange

  // 同一分类的多个字段一笔发出：成功才一起应用到本地，失败时都保留原值
  const runSettingGroupChange = async <Category extends keyof GlobalConfig>(
    category: Category,
    changes: Partial<NonNullable<GlobalConfig[Category]>>,
    activation?: PluginUiActivation,
    onLocalApply?: (previous: GlobalConfig[Category], next: GlobalConfig[Category]) => void
  ): Promise<boolean> => {
    if (!(await saveSettings(category, changes, activation))) return false
    if (Object.keys(changes).some(key => NORMALIZED_SETTING_KEYS.has(`${category}.${key}`))) {
      await refreshSettings()
      return true
    }
    const current = settings[category]
    if (onLocalApply && current) {
      const next = { ...current, ...changes }
      onLocalApply(current, next)
      Object.assign(settings, { [category]: next })
      if (lastSnapshot?.[category]) Object.assign(lastSnapshot[category]!, changes)
      if (ELECTRON_SYNCED_CATEGORIES.has(category)) await syncConfigToElectron(settings)
      return true
    }
    for (const [key, value] of Object.entries(changes))
      await applyLocalSettingChange(category, key, value)
    return true
  }

  const handleSettingGroupChange: SettingGroupChangeHandler = (
    category,
    changes,
    activation,
    onLocalApply
  ) => {
    const id = `group:${category}:${(groupRetrySeq += 1)}`
    const keys = Object.keys(changes)
    const register = () =>
      failedRetries.set(id, {
        category,
        keys,
        replay: () => handleSettingGroupChange(category, changes, activation, onLocalApply),
      })
    return saveQueue.enqueue(async () => {
      try {
        const success = await runSettingGroupChange(category, changes, activation, onLocalApply)
        if (success) {
          dropSuperseded(category, keys)
          return true
        }
        register()
        saveState.recordFailure()
        return false
      } catch (error) {
        register()
        saveState.recordFailure()
        throw error
      }
    })
  }

  return {
    configUid,
    loading,
    refreshSettings,
    handleSettingChange,
    handleDynamicSettingChange,
    handleSettingGroupChange,
  }
}
