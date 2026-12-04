import { fallbackLocales, normalizeLocale } from '@/i18n'

export type ConfigMaskKind = 'MAA' | 'SRC' | 'MaaEnd' | 'Okww' | 'Whimbox'

export function buildConfigMaskView(
  kind: ConfigMaskKind | null,
  t: (key: string) => string,
  te: (key: string, locale: string) => boolean,
  locale: string
) {
  if (kind === null) return null

  const locales = fallbackLocales(normalizeLocale(locale))
  const hasTranslation = (key: string) => locales.some(loc => te(key, loc))
  const maskCopy = (titleKey: string, descriptionKey: string, tipKey?: string) => ({
    title: hasTranslation(titleKey) ? t(titleKey) : t('core.comp.configuring'),
    description: hasTranslation(descriptionKey) ? t(descriptionKey) : '',
    tip: tipKey && hasTranslation(tipKey) ? t(tipKey) : t('core.scripts.mask.unlockTip'),
  })

  switch (kind) {
    case 'MAA':
      return {
        iconColor: '#1890ff',
        ...maskCopy(
          'plugins.maa_adapter.scripts.mask.maaTitle',
          'plugins.maa_adapter.scripts.mask.maaDesc'
        ),
        button: t('core.scripts.mask.saveConfig'),
      }
    case 'SRC':
      return {
        iconColor: '#722ed1',
        ...maskCopy(
          'plugins.src_adapter.scripts.mask.srcTitle',
          'plugins.src_adapter.scripts.mask.srcDesc'
        ),
        button: t('core.scripts.mask.saveConfig'),
      }
    case 'MaaEnd':
      return {
        iconColor: 'var(--ant-color-primary)',
        ...maskCopy(
          'plugins.maaend_adapter.scripts.mask.maaEndScriptTitle',
          'plugins.maaend_adapter.scripts.mask.maaEndScriptDesc',
          'plugins.maaend_adapter.scripts.mask.maaEndUnlockTip'
        ),
        button: t('core.scripts.mask.saveConfig'),
      }
    case 'Okww':
      return {
        iconColor: 'var(--ant-color-primary)',
        ...maskCopy(
          'plugins.okww_adapter.scripts.mask.okwwTitle',
          'plugins.okww_adapter.scripts.mask.okwwDesc',
          'plugins.okww_adapter.scripts.mask.okwwUnlockTip'
        ),
        button: t('core.scripts.mask.saveSettings'),
      }
    case 'Whimbox':
      return {
        iconColor: 'var(--ant-color-primary)',
        ...maskCopy(
          'plugins.whimbox_adapter.scripts.mask.whimboxTitle',
          'plugins.whimbox_adapter.scripts.mask.whimboxDesc',
          'plugins.whimbox_adapter.scripts.mask.whimboxUnlockTip'
        ),
        button: t('core.scripts.mask.saveSettings'),
      }
    default:
      return null
  }
}
