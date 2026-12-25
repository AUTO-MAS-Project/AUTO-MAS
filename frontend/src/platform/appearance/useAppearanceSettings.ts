import { describePackageError } from '@/platform/appearance/resourcePackageError'
import { beginAnalyticsOperation } from '@/platform/telemetry/analytics'
import { computed, h, ref } from 'vue'
import { message, Modal } from 'ant-design-vue'
import type { SelectValue } from 'ant-design-vue/es/select'
import { useI18n } from 'vue-i18n'

import { useConfirm } from '@/shared/composables/useConfirm'
import type { ThemeColor, ThemeMode } from '@/platform/appearance/useTheme'
import { useTheme } from '@/platform/appearance/useTheme'
import type {
  AppearanceImportResult,
  InstalledAppearance,
  OnlineAppearanceInstallResult,
  OnlineAppearanceInstallOptions,
  OnlineAppearanceInstallOutcome,
} from '@/platform/appearance/appearance'
import '@/platform/appearance/appearance.css'
import type { AppearanceCategory } from '@/platform/types/mascotPack'
import { saveConfig } from '@/platform/config/config'

export function useAppearanceSettings() {
  const { t } = useI18n()
  const [modal, modalContextHolder] = Modal.useModal()
  const { confirm } = useConfirm(modal)
  const modalOptions = { zIndex: 100 }
  const logger = window.electronAPI.getLogger('外观设置')
  const {
    themeMode,
    themeColor,
    themeColors,
    appearances,
    appearanceId,
    activeAppearance,
    setThemeMode,
    setThemeColor,
    resetTheme,
    setAppearance,
    importAppearance,
    installOnlineAppearance,
    removeAppearance,
  } = useTheme()
  const appearanceBusy = ref(false)
  const themeResetting = ref(false)
  const themeModeOptions = computed(() => [
    { label: t('core.setting.themeMode.system'), value: 'system' },
    { label: t('core.setting.themeMode.light'), value: 'light' },
    { label: t('core.setting.themeMode.dark'), value: 'dark' },
  ])

  const appearanceValue = computed(() =>
    activeAppearance.value ? `appearance:${activeAppearance.value.id}` : themeMode.value
  )

  const appearanceOptions = computed(() => {
    const builtinNames = new Set(
      appearances.value.filter(item => item.id.startsWith('builtin:')).map(item => item.name)
    )
    return [
      ...themeModeOptions.value,
      ...appearances.value.map(({ id, name }) => ({
        label:
          !id.startsWith('builtin:') && builtinNames.has(name)
            ? t('core.setting.basic.localAppearanceCopy', { name })
            : name,
        value: `appearance:${id}`,
      })),
    ]
  })

  const themeColorOptions = computed(() =>
    Object.entries(themeColors).map(([key, color]) => ({
      label: t(`core.setting.color.${key}`),
      value: key,
      color,
    }))
  )

  const handleThemeModeChange = async (value: SelectValue): Promise<void> => {
    if (typeof value !== 'string') return
    try {
      await setThemeMode(value as ThemeMode)
    } catch {
      message.error(t('core.setting.basic.appearanceApplyFailed'))
    }
  }

  const handleThemeReset = async (): Promise<void> => {
    if (appearanceBusy.value || themeResetting.value) return
    themeResetting.value = true
    try {
      await resetTheme()
      message.success(t('core.setting.basic.themeReset'))
    } catch {
      message.error(t('core.setting.basic.themeResetFailed'))
    } finally {
      themeResetting.value = false
    }
  }

  const handleThemeColorChange = async (value: SelectValue): Promise<void> => {
    if (typeof value !== 'string') return
    try {
      await setThemeColor(value as ThemeColor)
    } catch {
      message.error(t('core.setting.basic.appearanceApplyFailed'))
    }
  }

  const showAppearancePreview = (appearance: InstalledAppearance) => {
    void confirm({
      ...modalOptions,
      title: appearance.name,
      description: h('div', { class: 'appearance-preview-content' }, [
        appearance.previewUrl
          ? h('img', {
              src: appearance.previewUrl,
              alt: appearance.name,
              class: 'appearance-preview-image',
            })
          : null,
        appearance.description ? h('p', appearance.description) : null,
      ]),
      okText: t('core.setting.basic.applyAppearance'),
      onOk: async () => {
        try {
          await setAppearance(appearance.id)
          message.success(t('core.setting.basic.appearanceApplied'))
        } catch (error) {
          logger.error(`应用外观失败: ${error instanceof Error ? error.message : String(error)}`)
          message.error(t('core.setting.basic.appearanceApplyFailed'))
          throw error
        }
      },
    })
  }

  const confirmReplace = (name: string, category: AppearanceCategory): Promise<boolean> =>
    confirm({
      ...modalOptions,
      title: t(
        category === 'mascot'
          ? 'core.setting.basic.mascotReplaceTitle'
          : 'core.setting.basic.appearanceReplaceTitle'
      ),
      description: t(
        category === 'mascot'
          ? 'core.setting.basic.mascotReplaceContent'
          : 'core.setting.basic.appearanceReplaceContent',
        { name }
      ),
      okText: t('core.setting.basic.replaceAppearance'),
    })

  // 本地导入与在线安装共用：同 ID 先确认覆盖，成功后进入预览与应用（或由调用方直接应用/静默更新）。
  const runAppearanceInstall = async (
    install: (replace: boolean) => Promise<AppearanceImportResult | OnlineAppearanceInstallResult>,
    describeFailure: (result: AppearanceImportResult | OnlineAppearanceInstallResult) => string,
    category: AppearanceCategory = 'theme',
    options: OnlineAppearanceInstallOptions = {}
  ): Promise<OnlineAppearanceInstallOutcome> => {
    let result = await install(false)
    if (!result.success && result.code === 'DUPLICATE_ID') {
      const existingId = result.existing?.id
      const replace =
        options.allowReplaceId !== undefined && existingId === options.allowReplaceId
          ? true
          : await confirmReplace(
              result.existing?.name ?? existingId ?? t('core.setting.basic.appearance'),
              category
            )
      if (!replace) return 'cancelled'
      result = await install(true)
    }
    if (!result.success) {
      message.error(describeFailure(result))
      return 'failed'
    }
    if (result.appearance) {
      if (options.applyImmediately) {
        try {
          await setAppearance(result.appearance.id)
          message.success(t('core.setting.basic.appearanceApplied'))
        } catch (error) {
          logger.error(`应用外观失败: ${error instanceof Error ? error.message : String(error)}`)
          message.error(t('core.setting.basic.appearanceApplyFailed'))
          return 'partial'
        }
      } else if (!options.preserveCurrentSelection) {
        showAppearancePreview(result.appearance)
      }
    }
    if ('mascot' in result && result.mascot && !options.preserveCurrentSelection) {
      try {
        await saveConfig({ desktopMascotId: result.mascot.id })
      } catch (error) {
        // 资源已经安装，保存选择失败不会撤销安装。
        logger.error(`安装在线外观失败: ${error instanceof Error ? error.message : String(error)}`)
        message.error(t('core.themeStore.installFailed'))
        return 'partial'
      }
      message.success(t('core.setting.basic.mascotImported'))
    }
    return 'installed'
  }

  const importAppearanceFromPath = async (
    zipPath: string
  ): Promise<OnlineAppearanceInstallOutcome> => {
    if (appearanceBusy.value) return 'cancelled'
    appearanceBusy.value = true
    try {
      return await runAppearanceInstall(
        replace => importAppearance(zipPath, replace),
        result => describePackageError(result, 'core.setting.basic.appearanceImportFailed')
      )
    } finally {
      appearanceBusy.value = false
    }
  }

  const installPreparedOnlineAppearance = async (
    token: string,
    category: AppearanceCategory = 'theme',
    options: OnlineAppearanceInstallOptions = {}
  ): Promise<OnlineAppearanceInstallOutcome> => {
    if (appearanceBusy.value) return 'cancelled'
    appearanceBusy.value = true
    try {
      return await runAppearanceInstall(
        replace =>
          category === 'mascot'
            ? (window.electronAPI.installOnlineAppearance?.(token, replace, category) ??
              Promise.resolve({ success: false, code: 'UNSUPPORTED' as const }))
            : installOnlineAppearance(token, replace),
        result => describePackageError(result, 'core.themeStore.installFailed', category),
        category,
        options
      )
    } catch (error) {
      logger.error(`安装在线外观失败: ${error instanceof Error ? error.message : String(error)}`)
      message.error(t('core.themeStore.installFailed'))
      return 'failed'
    } finally {
      appearanceBusy.value = false
    }
  }

  const handleAppearanceImport = async (): Promise<void> => {
    if (appearanceBusy.value) return
    const telemetry = beginAnalyticsOperation('appearance_package_finished')
    let outcome: 'success' | 'partial' | 'failure' | 'cancelled' | 'unknown' = 'unknown'
    try {
      const paths = await window.electronAPI.selectFile([
        { name: t('core.setting.basic.importAppearance'), extensions: ['zip'] },
      ])
      if (!paths[0]) {
        outcome = 'cancelled'
        return
      }
      const result = await importAppearanceFromPath(paths[0])
      outcome =
        result === 'installed'
          ? 'success'
          : result === 'partial'
            ? 'partial'
            : result === 'cancelled'
              ? 'cancelled'
              : 'failure'
    } catch (error) {
      logger.error(`导入外观失败: ${error instanceof Error ? error.message : String(error)}`)
      message.error(t('core.setting.basic.appearanceImportFailed'))
    } finally {
      telemetry.finish({ package_kind: 'theme', action: 'import', outcome })
    }
  }

  const handleAppearanceChange = async (value: SelectValue): Promise<void> => {
    if (typeof value !== 'string') return
    try {
      if (value.startsWith('appearance:')) await setAppearance(value.slice('appearance:'.length))
      else if (value === 'default') await setAppearance(null)
    } catch (error) {
      logger.error(`切换外观失败: ${error instanceof Error ? error.message : String(error)}`)
      message.error(t('core.setting.basic.appearanceApplyFailed'))
    }
  }

  const handleAppearanceRemove = async (): Promise<void> => {
    if (appearanceBusy.value) return
    const id = appearanceId.value
    if (!id || id.startsWith('builtin:')) return
    const appearance = appearances.value.find(item => item.id === id)
    void confirm({
      ...modalOptions,
      tone: 'danger',
      title: t('core.setting.basic.removeAppearanceTitle'),
      description: t('core.setting.basic.removeAppearanceContent', {
        name: appearance?.name ?? id,
      }),
      okText: t('core.setting.basic.removeAppearance'),
      onOk: async () => {
        appearanceBusy.value = true
        try {
          const result = await removeAppearance(id)
          if (!result.success) {
            message.error(result.error || t('core.setting.basic.appearanceRemoveFailed'))
          }
        } catch (error) {
          logger.error(`移除外观失败: ${error instanceof Error ? error.message : String(error)}`)
          message.error(t('core.setting.basic.appearanceRemoveFailed'))
        } finally {
          appearanceBusy.value = false
        }
      },
    })
  }

  return {
    themeMode,
    themeColor,
    themeColors,
    appearances,
    appearanceId,
    activeAppearance,
    modalContextHolder,
    appearanceBusy,
    themeResetting,
    themeModeOptions,
    appearanceValue,
    appearanceOptions,
    themeColorOptions,
    handleThemeModeChange,
    handleThemeColorChange,
    handleThemeReset,
    handleAppearanceChange,
    handleAppearanceImport,
    handleAppearanceRemove,
    installPreparedOnlineAppearance,
  }
}
