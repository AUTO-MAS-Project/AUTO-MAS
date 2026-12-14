import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vite-plus/test'
import deDE from './bootstrap/de-DE.json'
import svSE from './bootstrap/sv-SE.json'
import enUS from './bootstrap/en-US.json'
import jaJP from './bootstrap/ja-JP.json'
import zhCN from './bootstrap/zh-CN.json'
import zhTW from './bootstrap/zh-TW.json'
import { fallbackLocales, i18n, normalizeLocale, type LocaleMessages } from './index'
import desktopSession from '../../electron/services/desktopSessionMessages.json'

const flatten = (node: unknown, prefix = ''): [string, string][] =>
  typeof node === 'string'
    ? [[prefix, node]]
    : Object.entries(node as Record<string, unknown>).flatMap(([k, v]) =>
        flatten(v, prefix ? `${prefix}.${k}` : k)
      )

const coreEntries = (filename: string): [string, string][] =>
  Object.entries(
    JSON.parse(
      readFileSync(new URL(`../../../res/i18n/${filename}.json`, import.meta.url), 'utf8')
    ) as Record<string, string>
  )

const catalogEntries = (
  locale: keyof typeof desktopSession,
  bootstrap: unknown,
  core: [string, string][]
): [string, string][] => [
  ...flatten(bootstrap, 'bootstrap'),
  ...flatten(desktopSession[locale], 'bootstrap.desktopSession'),
  ...core,
]

const coreZhCN = coreEntries('zh_CN')
const coreZhTW = coreEntries('zh_TW')
const zhEntries = catalogEntries('zh-CN', zhCN, coreZhCN)
const zhTwEntries = catalogEntries('zh-TW', zhTW, coreZhTW)
// 简体中文是源语言；所有语言的消息语法都需要校验。
const TRANSLATIONS = [
  ['zh-TW', zhTwEntries],
  ['en-US', catalogEntries('en-US', enUS, coreEntries('en'))],
  ['ja-JP', catalogEntries('ja-JP', jaJP, coreEntries('ja'))],
  ['de-DE', catalogEntries('de-DE', deDE, coreEntries('de_DE'))],
  ['sv-SE', catalogEntries('sv-SE', svSE, coreEntries('sv_SE'))],
] as const

describe('繁体中文', () => {
  it.each([
    ['zh-TW', 'zh-TW'],
    ['zh-Hant', 'zh-TW'],
    ['zh-Hant-HK', 'zh-TW'],
    ['zh-Hant-SG', 'zh-TW'],
    ['zh_HK', 'zh-TW'],
    ['zh-MO', 'zh-TW'],
    ['zh-Hans-TW', 'zh-CN'],
    ['zh-CN', 'zh-CN'],
    ['zh-SG', 'zh-CN'],
    ['ja', 'ja-JP'],
    ['de_AT', 'de-DE'],
    ['de', 'de-DE'],
    ['sv-FI', 'sv-SE'],
    ['sv', 'sv-SE'],
    ['fr-FR', 'en-US'],
  ])('将 %s 归一为 %s', (input, expected) => {
    expect(normalizeLocale(input)).toBe(expected)
  })

  it('逐项核对宿主、启动页和原生弹窗词表的键与插值', () => {
    const params = (value: string) => value.match(/\{[A-Za-z_]\w*\}/g)?.sort() ?? []
    const schema = (entries: [string, string][]) =>
      Object.fromEntries(entries.map(([key, value]) => [key, params(value)]))
    expect(schema(coreZhTW)).toEqual(schema(coreZhCN))
    expect(schema(flatten(zhTW))).toEqual(schema(flatten(zhCN)))
    expect(schema(flatten(desktopSession['zh-TW']))).toEqual(
      schema(flatten(desktopSession['zh-CN']))
    )
  })

  it('显示繁中文案，缺词时回退到简中', () => {
    expect(zhTW.locale['zh-TW']).toBe('繁體中文')
    expect(fallbackLocales('zh-TW')).toEqual(['zh-TW', 'zh-CN', 'en-US'])
    expect(fallbackLocales('ja-JP')).toEqual(['ja-JP', 'en-US'])
    expect(fallbackLocales('en-US')).toEqual(['en-US'])
    expect(i18n.global.t('bootstrap.locale.zh-TW', {}, { locale: 'zh-TW' })).toBe('繁體中文')
    const original = i18n.global.getLocaleMessage('zh-CN')
    const originalEnglish = i18n.global.getLocaleMessage('en-US')
    try {
      i18n.global.setLocaleMessage<LocaleMessages>('zh-CN', {
        ...original,
        plugins: { fixture: { label: '简中插件' } },
      })
      i18n.global.setLocaleMessage<LocaleMessages>('en-US', {
        ...originalEnglish,
        plugins: { fixture: { label: 'English plugin' } },
      })
      expect(i18n.global.t('plugins.fixture.label', {}, { locale: 'zh-TW' })).toBe('简中插件')
      expect(i18n.global.t('plugins.fixture.label', {}, { locale: 'ja-JP' })).toBe('English plugin')
    } finally {
      i18n.global.setLocaleMessage('zh-CN', original)
      i18n.global.setLocaleMessage('en-US', originalEnglish)
    }
  })
})

describe('德语与瑞典语', () => {
  it.each(['de-DE', 'sv-SE'] as const)('%s 缺少词条时只回退英文', locale => {
    expect(fallbackLocales(locale)).toEqual([locale, 'en-US'])
    const english = i18n.global.getLocaleMessage('en-US')
    const chinese = i18n.global.getLocaleMessage('zh-CN')
    try {
      i18n.global.setLocaleMessage<LocaleMessages>('en-US', {
        ...english,
        plugins: { fixture: { label: 'English' } },
      })
      i18n.global.setLocaleMessage<LocaleMessages>('zh-CN', {
        ...chinese,
        plugins: { fixture: { label: '简中', chineseOnly: '未翻译' } },
      })
      expect(i18n.global.t('plugins.fixture.label', {}, { locale })).toBe('English')
      expect(i18n.global.t('plugins.fixture.chineseOnly', {}, { locale })).toBe(
        'plugins.fixture.chineseOnly'
      )
    } finally {
      i18n.global.setLocaleMessage('en-US', english)
      i18n.global.setLocaleMessage('zh-CN', chinese)
    }
  })
})

describe('词表', () => {
  // 复数消息，| 是有意的分隔符；其余词条里的 | 都必须转义
  const PLURAL_KEYS = new Set([
    'core.home.endfield.ongoing',
    'core.plan.count',
    'core.queue.count',
    'core.scripts.userCount',
  ])

  // 这一条兜住整张词表：漏转义时 t() 会静默截断（| 后面全丢），
  // 页面上看不出报错，只是文案短了一截。
  it('除复数消息外，没有未转义的 | { } @', () => {
    const literal = /\{'[^']*'\}/g
    const param = /\{[A-Za-z_]\w*\}/g
    const offenders: string[] = []
    for (const [locale, entries] of [['zh-CN', zhEntries], ...TRANSLATIONS] as const) {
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
