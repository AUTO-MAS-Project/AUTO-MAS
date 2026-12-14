//   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
//   Copyright © 2025-2026 AUTO-MAS Team

import { ref, watch } from 'vue'
import { createI18n } from 'vue-i18n'

import enUS from './bootstrap/en-US.json'
import jaJP from './bootstrap/ja-JP.json'
import zhCN from './bootstrap/zh-CN.json'
import zhTW from './bootstrap/zh-TW.json'
import desktopSessionMessages from '../../electron/services/desktopSessionMessages.json'

import {
  normalizeLocale,
  SUPPORTED_LOCALES,
  UNRECOGNIZED_LOCALE,
  type AppLocale,
} from '../../electron/utils/appLocale'

export { normalizeLocale, SUPPORTED_LOCALES, UNRECOGNIZED_LOCALE, type AppLocale }

/** 缺少词条的语言回退到简体中文源语言。 */
const SOURCE_LOCALE: AppLocale = 'zh-CN'

export const i18nRevision = ref(0)

export type LocaleMessages = { [key: string]: string | LocaleMessages }

/** 初始化词表由前端独立维护，不依赖后端资源或业务词表缓存。 */
export const bootstrapMessages: Record<AppLocale, LocaleMessages> = {
  'zh-TW': { ...zhTW, desktopSession: desktopSessionMessages['zh-TW'] },
  'zh-CN': { ...zhCN, desktopSession: desktopSessionMessages['zh-CN'] },
  'en-US': { ...enUS, desktopSession: desktopSessionMessages['en-US'] },
  'ja-JP': { ...jaJP, desktopSession: desktopSessionMessages['ja-JP'] },
}

export function fallbackLocales(locale: AppLocale): AppLocale[] {
  // 繁中缺词时优先用仍可读的简中；日文缺词时先用英文。
  if (locale === 'ja-JP') return [locale, 'en-US', SOURCE_LOCALE]
  return locale === SOURCE_LOCALE ? [locale] : [locale, SOURCE_LOCALE]
}

/** te only checks one locale; use the same fallback chain as t. */
export function hasTranslationInFallbackChain(
  key: string,
  te: (key: string, locale: AppLocale) => boolean,
  locale: string
): boolean {
  return fallbackLocales(normalizeLocale(locale)).some(candidate => te(key, candidate))
}

export const i18n = createI18n({
  legacy: false,
  locale: SOURCE_LOCALE,
  // 日本語は部分的に欠ける可能性があるため、まず英語へ、次に中国語へ落とす。
  // 中国語しか無いキーを日本語話者に見せるより、英語の方が読める。
  fallbackLocale: {
    'ja-JP': ['en-US', SOURCE_LOCALE],
    // 繁中（包括未翻译的插件）直接回退简中，不先切到英文。
    'zh-TW': [SOURCE_LOCALE],
    default: [SOURCE_LOCALE],
  },
  // 英文词表是部分覆盖的，缺失 key 回退中文属预期行为，不必告警。
  missingWarn: false,
  fallbackWarn: false,
  messages: {
    'zh-TW': { bootstrap: bootstrapMessages['zh-TW'] },
    'zh-CN': { bootstrap: bootstrapMessages['zh-CN'] },
    'en-US': { bootstrap: bootstrapMessages['en-US'] },
    'ja-JP': { bootstrap: bootstrapMessages['ja-JP'] },
  },
})

// 词表加载器整批替换 core 与插件词表，刷新一次面板缓存。
watch(
  () => SUPPORTED_LOCALES.map(locale => i18n.global.getLocaleMessage(locale)),
  () => i18nRevision.value++
)

/** 在组件外部取译文（composable 之外的工具函数里用）。 */
export const t = i18n.global.t

/**
 * 组件外取词条：composable、工具函数，以及被单测直接调用、没有组件实例的地方。
 * 组件内仍用 useI18n()。
 */
export const translate = i18n.global.t as (key: string, named?: Record<string, unknown>) => string

/** 组件外查询词条是否存在；与 translate 配套，缺 key 时不要直接 t() 露出裸 key。 */
export const te = i18n.global.te as (key: string) => boolean
