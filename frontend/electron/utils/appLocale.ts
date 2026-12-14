export const SUPPORTED_LOCALES = ['zh-CN', 'zh-TW', 'en-US', 'ja-JP', 'de-DE', 'sv-SE'] as const
export type AppLocale = (typeof SUPPORTED_LOCALES)[number]
// 无法识别的语言优先给英文，相比简中更可能被用户读懂。
export const UNRECOGNIZED_LOCALE: AppLocale = 'en-US'

/** 同时用于 Electron 原生弹窗与渲染进程。未知语言回退英文。 */
export function normalizeLocale(raw: string | null | undefined): AppLocale {
  const [language, ...subtags] = (raw ?? '').toLowerCase().replace(/_/g, '-').split('-')
  if (language === 'zh') {
    // 显式书写系统比地区更具体；未指定 Hans/Hant 时才按地区推断。
    if (subtags[0] === 'hant') return 'zh-TW'
    if (subtags[0] === 'hans') return 'zh-CN'
    return ['tw', 'hk', 'mo'].includes(subtags[0]) ? 'zh-TW' : 'zh-CN'
  }
  if (language === 'ja') return 'ja-JP'
  if (language === 'de') return 'de-DE'
  if (language === 'sv') return 'sv-SE'
  return UNRECOGNIZED_LOCALE
}
