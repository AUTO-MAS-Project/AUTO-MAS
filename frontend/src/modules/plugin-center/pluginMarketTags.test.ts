import { describe, expect, it } from 'vite-plus/test'
import {
  CURATED_PLUGIN_TAGS,
  MARKET_PRIMARY_TAG_IDS,
  curatedPluginTags,
  normalizePluginTags,
  primaryMarketTagTone,
  primaryTagLabel,
} from './pluginMarketTags'

const LOCALES = ['zh-CN', 'zh-TW', 'en-US', 'ja-JP', 'de-DE', 'sv-SE'] as const

describe('插件市场精选标签表', () => {
  it('覆盖 36 个市场插件，每个插件 1 个主标签、最多 2 个副标签', () => {
    const entries = Object.entries(CURATED_PLUGIN_TAGS)
    expect(entries).toHaveLength(36)
    for (const [pluginId, entry] of entries) {
      expect(entry.primary, pluginId).toBeTruthy()
      expect((entry.secondary ?? []).length, pluginId).toBeLessThanOrEqual(2)
    }
    const primaries = new Set(entries.map(([, entry]) => entry.primary))
    expect([...primaries].sort()).toEqual([
      'community',
      'emulator',
      'gameAdapter',
      'specialized',
      'tools',
    ])
  })

  it('中文标签收敛为 5 个主标签和 29 个副标签，共 34 个不同标签', () => {
    const tags = new Set<string>()
    for (const pluginId of Object.keys(CURATED_PLUGIN_TAGS)) {
      for (const tag of curatedPluginTags(pluginId, 'zh-CN') ?? []) tags.add(tag)
    }
    expect(tags.size).toBe(34)
  })

  it('主标签排第一，按当前语言输出', () => {
    expect(curatedPluginTags('bettergi_adapter', 'zh-CN')).toEqual(['专项', '原神'])
    expect(curatedPluginTags('m7a_cloud_adapter', 'zh-TW')).toEqual([
      '專項',
      '崩壞：星穹鐵道',
      '雲遊戲',
    ])
    expect(curatedPluginTags('maa_adapter', 'en-US')).toEqual(['Script Adapter', 'Arknights'])
    expect(curatedPluginTags('signflow_token', 'ja-JP')).toEqual([
      'ゲームコミュニティ',
      'トークン取得',
    ])
    expect(curatedPluginTags('bettermas', 'zh-CN')).toEqual(['工具'])
    expect(curatedPluginTags('bettermas', 'en-US')).toEqual(['Tools'])
    expect(curatedPluginTags('bettergi_adapter', 'zh_TW')).toEqual(['專項', '原神'])
  })

  it('每种界面语言下所有标签都有非空文案', () => {
    for (const locale of LOCALES) {
      for (const pluginId of Object.keys(CURATED_PLUGIN_TAGS)) {
        const tags = curatedPluginTags(pluginId, locale) ?? []
        expect(tags.length, `${pluginId}@${locale}`).toBeGreaterThan(0)
        for (const tag of tags) expect(tag.trim(), `${pluginId}@${locale}`).not.toBe('')
      }
    }
  })

  it('各语言主标签都能映射到分类色调，未收录标签回落主题色', () => {
    expect(primaryMarketTagTone('专项')).toBe('specialized')
    expect(primaryMarketTagTone('Script Adapter')).toBe('specialized')
    expect(primaryMarketTagTone('模拟器')).toBe('emulator')
    expect(primaryMarketTagTone('ゲームアダプター')).toBe('gameAdapter')
    expect(primaryMarketTagTone('Tools')).toBe('tools')
    expect(primaryMarketTagTone('Spelcommunity')).toBe('community')
    expect(primaryMarketTagTone('实用工具')).toBe('default')
    expect(primaryMarketTagTone('  工具  ')).toBe('tools')
  })

  it('主标签固定包含其他，六种语言都有文案且能反查色调', () => {
    expect(MARKET_PRIMARY_TAG_IDS).toEqual([
      'specialized',
      'emulator',
      'gameAdapter',
      'tools',
      'community',
      'other',
    ])
    expect(primaryTagLabel('other', 'zh-CN')).toBe('其他')
    expect(primaryTagLabel('other', 'en-US')).toBe('Other')
    expect(primaryTagLabel('other', 'ja-JP')).toBe('その他')
    expect(primaryMarketTagTone('其他')).toBe('other')
    expect(primaryMarketTagTone('Other')).toBe('other')
    expect(primaryMarketTagTone('その他')).toBe('other')
  })

  it('未匹配既有主标签的插件归入其他并保留原标签作为副标签', () => {
    expect(normalizePluginTags([], 'zh-CN')).toEqual(['其他'])
    expect(normalizePluginTags(['核心', 'SDK'], 'zh-CN')).toEqual(['其他', '核心', 'SDK'])
    expect(normalizePluginTags(['服务', '其他'], 'zh-CN')).toEqual(['其他', '服务'])
    expect(normalizePluginTags(['工具', '看板'], 'zh-CN')).toEqual(['工具', '看板'])
    expect(normalizePluginTags(['Tools', '看板'], 'zh-CN')).toEqual(['工具', '看板'])
    expect(normalizePluginTags(['Core'], 'en-US')).toEqual(['Other', 'Core'])
    expect(normalizePluginTags(['工具'], 'en-US')).toEqual(['Tools'])
  })

  it('未收录的插件与原型链键名返回 undefined，交给调用方回落', () => {
    expect(curatedPluginTags('demo', 'zh-CN')).toBeUndefined()
    expect(curatedPluginTags('toString', 'zh-CN')).toBeUndefined()
    expect(curatedPluginTags('__proto__', 'zh-CN')).toBeUndefined()
  })
})
