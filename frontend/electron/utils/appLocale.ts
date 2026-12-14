export const SUPPORTED_LOCALES = ['zh-CN', 'zh-TW', 'en-US', 'ja-JP'] as const
export type AppLocale = (typeof SUPPORTED_LOCALES)[number]
export const UNRECOGNIZED_LOCALE: AppLocale = 'en-US'

/** 同时用于 Electron 原生弹窗与渲染进程。未知语言回退英文。 */
export function normalizeLocale(raw: string | null | undefined): AppLocale {
  const [language, ...subtags] = (raw ?? '').toLowerCase().replace(/_/g, '-').split('-')
  if (language === 'zh') {
    if (subtags[0] === 'hant') return 'zh-TW'
    if (subtags[0] === 'hans') return 'zh-CN'
    return ['tw', 'hk', 'mo'].includes(subtags[0]) ? 'zh-TW' : 'zh-CN'
  }
  if (language === 'ja') return 'ja-JP'
  return UNRECOGNIZED_LOCALE
}
