import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vite-plus/test'
import desktopSession from '../../../electron/services/desktopSessionMessages.json'
import {
  SUPPORTED_LOCALES,
  bootstrapMessages,
  createAppI18n,
  fallbackLocales,
  normalizeLocale,
} from './index'

const flatten = (node: unknown, prefix = ''): [string, string][] =>
  typeof node === 'string'
    ? [[prefix, node]]
    : Object.entries(node as Record<string, unknown>).flatMap(([k, v]) =>
        flatten(v, prefix ? `${prefix}.${k}` : k)
      )

const coreEntries = (filename: string): [string, string][] =>
  Object.entries(
    JSON.parse(
      readFileSync(new URL(`../../../../res/i18n/${filename}.json`, import.meta.url), 'utf8')
    ) as Record<string, string>
  )

const catalogs = {
  'zh-CN': 'zh_CN',
  'zh-TW': 'zh_TW',
  'en-US': 'en',
  'ja-JP': 'ja',
  'de-DE': 'de_DE',
  'sv-SE': 'sv_SE',
} as const

const FIXTURE_NAMESPACE = 'fixture'
const LABEL_FIELD = 'label'
const CHINESE_ONLY_FIELD = 'chineseOnly'
const FIXTURE_LABEL = `plugins.${FIXTURE_NAMESPACE}.${LABEL_FIELD}`
const FIXTURE_CHINESE_ONLY = `plugins.${FIXTURE_NAMESPACE}.${CHINESE_ONLY_FIELD}`

describe('界面语言', () => {
  it.each([
    ['zh-TW', 'zh-TW'],
    ['zh-Hant-SG', 'zh-TW'],
    ['zh_HK', 'zh-TW'],
    ['zh-MO', 'zh-TW'],
    ['zh-Hans-TW', 'zh-CN'],
    ['zh-SG', 'zh-CN'],
    ['ja', 'ja-JP'],
    ['de_AT', 'de-DE'],
    ['sv-FI', 'sv-SE'],
    ['fr-FR', 'en-US'],
  ])('将 %s 归一为 %s', (input, expected) => {
    expect(normalizeLocale(input)).toBe(expected)
  })

  it('显示繁中文案，缺词时回退到简中', () => {
    expect(fallbackLocales('zh-TW')).toEqual(['zh-TW', 'zh-CN', 'en-US'])
    expect(fallbackLocales('ja-JP')).toEqual(['ja-JP', 'en-US'])
    expect(fallbackLocales('en-US')).toEqual(['en-US'])
    const { global } = createAppI18n()
    expect(global.t('bootstrap.locale.zh-TW', {}, { locale: 'zh-TW' })).toBe('繁體中文')
    global.mergeLocaleMessage('zh-CN', {
      plugins: { [FIXTURE_NAMESPACE]: { [LABEL_FIELD]: '简中插件' } },
    })
    global.mergeLocaleMessage('en-US', {
      plugins: { [FIXTURE_NAMESPACE]: { [LABEL_FIELD]: 'English plugin' } },
    })
    expect(global.t(FIXTURE_LABEL, {}, { locale: 'zh-TW' })).toBe('简中插件')
    expect(global.t(FIXTURE_LABEL, {}, { locale: 'ja-JP' })).toBe('English plugin')
  })
})

describe('德语与瑞典语', () => {
  it.each(['de-DE', 'sv-SE'] as const)('%s 缺少词条时只回退英文', locale => {
    expect(fallbackLocales(locale)).toEqual([locale, 'en-US'])
    const { global } = createAppI18n()
    global.mergeLocaleMessage('en-US', {
      plugins: { [FIXTURE_NAMESPACE]: { [LABEL_FIELD]: 'English' } },
    })
    global.mergeLocaleMessage('zh-CN', {
      plugins: {
        [FIXTURE_NAMESPACE]: { [LABEL_FIELD]: '简中', [CHINESE_ONLY_FIELD]: '未翻译' },
      },
    })
    expect(global.t(FIXTURE_LABEL, {}, { locale })).toBe('English')
    expect(global.t(FIXTURE_CHINESE_ONLY, {}, { locale })).toBe(FIXTURE_CHINESE_ONLY)
  })
})

describe('词表', () => {
  // 词表审计检查缺键和插值，空字符串仍会让重启或撤销失败时没有提示。
  it('分身重启和撤销失败时各语言都有可显示的原因', () => {
    for (const locale of SUPPORTED_LOCALES) {
      const { errors } = desktopSession[locale]
      expect(errors.environment_reboot_required.trim()).not.toBe('')
      expect(errors.environment_reboot_recheck_failed.trim()).not.toBe('')
      expect(errors.environment_undo_failed.trim()).not.toBe('')
    }
  })

  // 复数消息，| 是有意的分隔符；其余词条里的 | 都必须转义
  const PLURAL_KEYS = new Set([
    'core.home.endfield.ongoing',
    'core.plan.count',
    'core.queue.count',
    'core.queue.flow.taskCount',
    'core.scripts.scriptCount',
    'core.scripts.userCount',
  ])

  // 这一条兜住整张词表：漏转义时 t() 会静默截断（| 后面全丢），
  // 页面上看不出报错，只是文案短了一截。
  it('除复数消息外，没有未转义的 | { } @', () => {
    const literal = /\{'[^']*'\}/g
    const param = /\{[A-Za-z_]\w*\}/g
    const offenders: string[] = []
    for (const locale of SUPPORTED_LOCALES) {
      const core = coreEntries(catalogs[locale])
      const entries = [...flatten(bootstrapMessages[locale], 'bootstrap'), ...core]
      for (const [key, value] of entries) {
        if (PLURAL_KEYS.has(key)) continue
        const rest = value.replace(literal, '').replace(param, '')
        if (/[|{}]/.test(rest) || /@[:.]/.test(rest)) {
          offenders.push(`${locale} ${key}: ${value}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })
})
