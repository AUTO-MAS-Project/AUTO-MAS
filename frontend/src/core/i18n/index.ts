//   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
//   Copyright © 2025-2026 AUTO-MAS Team

import { ref, watch } from 'vue'
import { createI18n } from 'vue-i18n'

import deDE from './bootstrap/de-DE.json'
import svSE from './bootstrap/sv-SE.json'
import enUS from './bootstrap/en-US.json'
import jaJP from './bootstrap/ja-JP.json'
import zhCN from './bootstrap/zh-CN.json'
import zhTW from './bootstrap/zh-TW.json'
import desktopSessionMessages from '../../../electron/services/desktopSessionMessages.json'
import localRdpMessages from '../../../electron/services/localRdpMessages.json'

import {
  normalizeLocale,
  SUPPORTED_LOCALES,
  UNRECOGNIZED_LOCALE,
  type AppLocale,
} from '../../../electron/utils/appLocale'

export { normalizeLocale, SUPPORTED_LOCALES, UNRECOGNIZED_LOCALE, type AppLocale }

/** 简体中文是源语言，也是渲染进程初始化时使用的语言。 */
const SOURCE_LOCALE: AppLocale = 'zh-CN'

export const i18nRevision = ref(0)

export type LocaleMessages = { [key: string]: string | LocaleMessages }

/** 初始化词表由前端独立维护，不依赖后端资源或业务词表缓存。 */
export const bootstrapMessages: Record<AppLocale, LocaleMessages> = {
  'zh-TW': {
    ...zhTW,
    desktopSession: desktopSessionMessages['zh-TW'],
    localRdp: localRdpMessages['zh-CN'],
  },
  'zh-CN': {
    ...zhCN,
    desktopSession: desktopSessionMessages['zh-CN'],
    localRdp: localRdpMessages['zh-CN'],
  },
  'en-US': {
    ...enUS,
    desktopSession: desktopSessionMessages['en-US'],
    localRdp: localRdpMessages['en-US'],
  },
  'ja-JP': {
    ...jaJP,
    desktopSession: desktopSessionMessages['ja-JP'],
    localRdp: localRdpMessages['ja-JP'],
  },
  'de-DE': {
    ...deDE,
    desktopSession: desktopSessionMessages['de-DE'],
    localRdp: localRdpMessages['en-US'],
  },
  'sv-SE': {
    ...svSE,
    desktopSession: desktopSessionMessages['sv-SE'],
    localRdp: localRdpMessages['en-US'],
  },
}

// 同一张直接回退表用于 Vue 和资源加载。繁中先查简中，其他语言使用英文。
const LOCALE_FALLBACKS: Record<AppLocale, AppLocale[]> = {
  'zh-TW': [SOURCE_LOCALE],
  'zh-CN': [UNRECOGNIZED_LOCALE],
  'en-US': [],
  'ja-JP': [UNRECOGNIZED_LOCALE],
  'de-DE': [UNRECOGNIZED_LOCALE],
  'sv-SE': [UNRECOGNIZED_LOCALE],
}

export function fallbackLocales(locale: AppLocale): AppLocale[] {
  const chain = [locale]
  for (const current of chain) {
    for (const item of LOCALE_FALLBACKS[current]) {
      if (!chain.includes(item)) chain.push(item)
    }
  }
  return chain
}

/** te only checks one locale; use the same fallback chain as t. */
export function hasTranslationInFallbackChain(
  key: string,
  te: (key: string, locale: AppLocale) => boolean,
  locale: string
): boolean {
  return fallbackLocales(normalizeLocale(locale)).some(candidate => te(key, candidate))
}

export function createAppI18n() {
  return createI18n({
    legacy: false,
    locale: SOURCE_LOCALE,
    fallbackLocale: LOCALE_FALLBACKS,
    missingWarn: false,
    fallbackWarn: false,
    messages: {
      'zh-TW': { bootstrap: bootstrapMessages['zh-TW'] },
      'zh-CN': { bootstrap: bootstrapMessages['zh-CN'] },
      'en-US': { bootstrap: bootstrapMessages['en-US'] },
      'ja-JP': { bootstrap: bootstrapMessages['ja-JP'] },
      'de-DE': { bootstrap: bootstrapMessages['de-DE'] },
      'sv-SE': { bootstrap: bootstrapMessages['sv-SE'] },
    },
  })
}

export const i18n = createAppI18n()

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
