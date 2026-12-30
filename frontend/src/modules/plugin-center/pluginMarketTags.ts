import { normalizeLocale, type AppLocale } from '../../../electron/utils/appLocale'

/**
 * 插件市场精选标签表。
 *
 * 市场目录的原始标签由各插件 README 的 tags_i18n 汇总而来，粒度不齐、重复较多。
 * 这里按插件标识把每个插件统一收敛为「1 个主标签 + 最多 2 个副标签」，
 * 前端展示与筛选都优先用本表；不在表里的插件（新上架、本地插件等）继续回落插件词条或目录标签。
 */

/** 主标签：每个插件有且只有一个，固定排在标签列表第一位。 */
export type MarketPrimaryTagId =
  | 'specialized'
  | 'emulator'
  | 'gameAdapter'
  | 'tools'
  | 'community'
  | 'other'

/** 副标签：跟在主标签之后，每个插件最多两个。 */
export type MarketSecondaryTagId =
  | 'blueArchive'
  | 'genshin'
  | 'starRail'
  | 'reverse1999'
  | 'arknights'
  | 'endfield'
  | 'infinityNikki'
  | 'stellaSora'
  | 'azurPromilia'
  | 'okManager'
  | 'neverness'
  | 'wutheringWaves'
  | 'zzz'
  | 'cloudGaming'
  | 'maaFramework'
  | 'universal'
  | 'ldplayer'
  | 'modAvd'
  | 'mumu'
  | 'failureReplay'
  | 'reminder'
  | 'monthlyPass'
  | 'cleanup'
  | 'unattended'
  | 'mcp'
  | 'core'
  | 'gacha'
  | 'dailyNotes'
  | 'tokenAccess'

export type MarketTagId = MarketPrimaryTagId | MarketSecondaryTagId

type TagLabel = Readonly<Record<AppLocale, string>>

/** 标签 id 到六种界面语言的文案；键顺序与 AppLocale 一致。 */
const TAG_LABELS: Readonly<Record<MarketTagId, TagLabel>> = {
  specialized: {
    'zh-CN': '专项',
    'zh-TW': '專項',
    'en-US': 'Script Adapter',
    'ja-JP': 'スクリプトアダプター',
    'de-DE': 'Skriptadapter',
    'sv-SE': 'Skriptadapter',
  },
  emulator: {
    'zh-CN': '模拟器',
    'zh-TW': '模擬器',
    'en-US': 'Emulator',
    'ja-JP': 'エミュレーター',
    'de-DE': 'Emulator',
    'sv-SE': 'Emulator',
  },
  gameAdapter: {
    'zh-CN': '游戏适配',
    'zh-TW': '遊戲適配',
    'en-US': 'Game Adapter',
    'ja-JP': 'ゲームアダプター',
    'de-DE': 'Spieladapter',
    'sv-SE': 'Speladapter',
  },
  tools: {
    'zh-CN': '工具',
    'zh-TW': '工具',
    'en-US': 'Tools',
    'ja-JP': 'ツール',
    'de-DE': 'Werkzeuge',
    'sv-SE': 'Verktyg',
  },
  community: {
    'zh-CN': '游戏社区',
    'zh-TW': '遊戲社群',
    'en-US': 'Game Community',
    'ja-JP': 'ゲームコミュニティ',
    'de-DE': 'Spiel-Community',
    'sv-SE': 'Spelcommunity',
  },
  other: {
    'zh-CN': '其他',
    'zh-TW': '其他',
    'en-US': 'Other',
    'ja-JP': 'その他',
    'de-DE': 'Sonstige',
    'sv-SE': 'Övrigt',
  },
  blueArchive: {
    'zh-CN': '蔚蓝档案',
    'zh-TW': '蔚藍檔案',
    'en-US': 'Blue Archive',
    'ja-JP': 'ブルーアーカイブ',
    'de-DE': 'Blue Archive',
    'sv-SE': 'Blue Archive',
  },
  genshin: {
    'zh-CN': '原神',
    'zh-TW': '原神',
    'en-US': 'Genshin Impact',
    'ja-JP': '原神',
    'de-DE': 'Genshin Impact',
    'sv-SE': 'Genshin Impact',
  },
  starRail: {
    'zh-CN': '崩坏：星穹铁道',
    'zh-TW': '崩壞：星穹鐵道',
    'en-US': 'Honkai: Star Rail',
    'ja-JP': '崩壊：スターレイル',
    'de-DE': 'Honkai: Star Rail',
    'sv-SE': 'Honkai: Star Rail',
  },
  reverse1999: {
    'zh-CN': '重返未来：1999',
    'zh-TW': '重返未來：1999',
    'en-US': 'Reverse: 1999',
    'ja-JP': 'リバース：1999',
    'de-DE': 'Reverse: 1999',
    'sv-SE': 'Reverse: 1999',
  },
  arknights: {
    'zh-CN': '明日方舟',
    'zh-TW': '明日方舟',
    'en-US': 'Arknights',
    'ja-JP': 'アークナイツ',
    'de-DE': 'Arknights',
    'sv-SE': 'Arknights',
  },
  endfield: {
    'zh-CN': '明日方舟：终末地',
    'zh-TW': '明日方舟：終末地',
    'en-US': 'Arknights: Endfield',
    'ja-JP': 'アークナイツ：エンドフィールド',
    'de-DE': 'Arknights: Endfield',
    'sv-SE': 'Arknights: Endfield',
  },
  infinityNikki: {
    'zh-CN': '无限暖暖',
    'zh-TW': '無限暖暖',
    'en-US': 'Infinity Nikki',
    'ja-JP': 'インフィニティニキ',
    'de-DE': 'Infinity Nikki',
    'sv-SE': 'Infinity Nikki',
  },
  stellaSora: {
    'zh-CN': '星塔旅人',
    'zh-TW': '星塔旅人',
    'en-US': 'Stella Sora',
    'ja-JP': 'ステラソラ',
    'de-DE': 'Stella Sora',
    'sv-SE': 'Stella Sora',
  },
  azurPromilia: {
    'zh-CN': '蓝色星原：旅谣',
    'zh-TW': '藍色星原：旅謠',
    'en-US': 'Azur Promilia',
    'ja-JP': 'アズールプロミリア',
    'de-DE': 'Azur Promilia',
    'sv-SE': 'Azur Promilia',
  },
  okManager: {
    'zh-CN': 'OK 管家',
    'zh-TW': 'OK 管家',
    'en-US': 'OK-Manager',
    'ja-JP': 'OK 管家',
    'de-DE': 'OK-Manager',
    'sv-SE': 'OK-Manager',
  },
  neverness: {
    'zh-CN': '异环',
    'zh-TW': '異環',
    'en-US': 'Neverness to Everness',
    'ja-JP': 'Neverness to Everness',
    'de-DE': 'Neverness to Everness',
    'sv-SE': 'Neverness to Everness',
  },
  wutheringWaves: {
    'zh-CN': '鸣潮',
    'zh-TW': '鳴潮',
    'en-US': 'Wuthering Waves',
    'ja-JP': '鳴潮',
    'de-DE': 'Wuthering Waves',
    'sv-SE': 'Wuthering Waves',
  },
  zzz: {
    'zh-CN': '绝区零',
    'zh-TW': '絕區零',
    'en-US': 'Zenless Zone Zero',
    'ja-JP': 'ゼンレスゾーンゼロ',
    'de-DE': 'Zenless Zone Zero',
    'sv-SE': 'Zenless Zone Zero',
  },
  cloudGaming: {
    'zh-CN': '云游戏',
    'zh-TW': '雲遊戲',
    'en-US': 'Cloud Gaming',
    'ja-JP': 'クラウドゲーミング',
    'de-DE': 'Cloud-Gaming',
    'sv-SE': 'Cloud Gaming',
  },
  maaFramework: {
    'zh-CN': 'MaaFramework',
    'zh-TW': 'MaaFramework',
    'en-US': 'MaaFramework',
    'ja-JP': 'MaaFramework',
    'de-DE': 'MaaFramework',
    'sv-SE': 'MaaFramework',
  },
  universal: {
    'zh-CN': '通用',
    'zh-TW': '通用',
    'en-US': 'Universal',
    'ja-JP': '汎用',
    'de-DE': 'Universal',
    'sv-SE': 'Universal',
  },
  ldplayer: {
    'zh-CN': '雷电',
    'zh-TW': '雷電',
    'en-US': 'LDPlayer',
    'ja-JP': 'LDPlayer',
    'de-DE': 'LDPlayer',
    'sv-SE': 'LDPlayer',
  },
  modAvd: {
    'zh-CN': 'ModAVD',
    'zh-TW': 'ModAVD',
    'en-US': 'ModAVD',
    'ja-JP': 'ModAVD',
    'de-DE': 'ModAVD',
    'sv-SE': 'ModAVD',
  },
  mumu: {
    'zh-CN': 'MuMu',
    'zh-TW': 'MuMu',
    'en-US': 'MuMu',
    'ja-JP': 'MuMu',
    'de-DE': 'MuMu',
    'sv-SE': 'MuMu',
  },
  failureReplay: {
    'zh-CN': '失败回放',
    'zh-TW': '失敗回放',
    'en-US': 'Failure Replay',
    'ja-JP': '失敗時のリプレイ',
    'de-DE': 'Wiederholung bei Fehlern',
    'sv-SE': 'Repris vid fel',
  },
  reminder: {
    'zh-CN': '提醒',
    'zh-TW': '提醒',
    'en-US': 'Reminder',
    'ja-JP': 'リマインダー',
    'de-DE': 'Erinnerung',
    'sv-SE': 'Påminnelse',
  },
  monthlyPass: {
    'zh-CN': '月卡',
    'zh-TW': '月卡',
    'en-US': 'Monthly Pass',
    'ja-JP': '月額パス',
    'de-DE': 'Monatspass',
    'sv-SE': 'Månadspass',
  },
  cleanup: {
    'zh-CN': '清理',
    'zh-TW': '清理',
    'en-US': 'Cleanup',
    'ja-JP': 'クリーンアップ',
    'de-DE': 'Bereinigung',
    'sv-SE': 'Rensning',
  },
  unattended: {
    'zh-CN': '无人值守',
    'zh-TW': '無人值守',
    'en-US': 'Unattended',
    'ja-JP': '無人運用',
    'de-DE': 'Unbeaufsichtigt',
    'sv-SE': 'Obemannad',
  },
  mcp: {
    'zh-CN': 'MCP',
    'zh-TW': 'MCP',
    'en-US': 'MCP',
    'ja-JP': 'MCP',
    'de-DE': 'MCP',
    'sv-SE': 'MCP',
  },
  core: {
    'zh-CN': '核心',
    'zh-TW': '核心',
    'en-US': 'Core',
    'ja-JP': 'コア',
    'de-DE': 'Kern',
    'sv-SE': 'Kärna',
  },
  gacha: {
    'zh-CN': '抽卡记录',
    'zh-TW': '抽卡紀錄',
    'en-US': 'Gacha Records',
    'ja-JP': 'ガチャ記録',
    'de-DE': 'Gacha-Verlauf',
    'sv-SE': 'Gachahistorik',
  },
  dailyNotes: {
    'zh-CN': '日常便笺',
    'zh-TW': '日常便箋',
    'en-US': 'Daily Notes',
    'ja-JP': '日常メモ',
    'de-DE': 'Tägliche Notizen',
    'sv-SE': 'Dagliga anteckningar',
  },
  tokenAccess: {
    'zh-CN': 'Token 获取',
    'zh-TW': 'Token 取得',
    'en-US': 'Token Access',
    'ja-JP': 'トークン取得',
    'de-DE': 'Token-Zugriff',
    'sv-SE': 'Tokenåtkomst',
  },
}

export interface CuratedPluginTagEntry {
  primary: MarketPrimaryTagId
  /** 最多两项；没有副标签时省略。 */
  secondary?: readonly MarketSecondaryTagId[]
}

/** 插件标识（plugin_name）到主/副标签的映射。 */
export const CURATED_PLUGIN_TAGS: Readonly<Record<string, CuratedPluginTagEntry>> = {
  // 专项适配：脚本类插件，主标签统一为「专项」，副标签为对应游戏或框架
  baah_adapter: { primary: 'specialized', secondary: ['blueArchive'] },
  bettergi_adapter: { primary: 'specialized', secondary: ['genshin'] },
  m7a_adapter: { primary: 'specialized', secondary: ['starRail'] },
  m7a_cloud_adapter: { primary: 'specialized', secondary: ['starRail', 'cloudGaming'] },
  m9a_adapter: { primary: 'specialized', secondary: ['reverse1999'] },
  maa_adapter: { primary: 'specialized', secondary: ['arknights'] },
  maaend_adapter: { primary: 'specialized', secondary: ['endfield'] },
  maafw_adapter: { primary: 'specialized', secondary: ['maaFramework'] },
  maanikki_adapter: { primary: 'specialized', secondary: ['infinityNikki'] },
  mss_adapter: { primary: 'specialized', secondary: ['stellaSora'] },
  okap_adapter: { primary: 'specialized', secondary: ['azurPromilia'] },
  ok_manager: { primary: 'specialized', secondary: ['okManager'] },
  oknte_adapter: { primary: 'specialized', secondary: ['neverness'] },
  okww_adapter: { primary: 'specialized', secondary: ['wutheringWaves'] },
  sra_adapter: { primary: 'specialized', secondary: ['starRail'] },
  src_adapter: { primary: 'specialized', secondary: ['starRail'] },
  whimbox_adapter: { primary: 'specialized', secondary: ['infinityNikki'] },
  zzzod_adapter: { primary: 'specialized', secondary: ['zzz'] },
  // 模拟器适配
  general_emulator_adapter: { primary: 'emulator', secondary: ['universal'] },
  ldplayer_adapter: { primary: 'emulator', secondary: ['ldplayer'] },
  mod_avd_adapter: { primary: 'emulator', secondary: ['modAvd'] },
  mumu_adapter: { primary: 'emulator', secondary: ['mumu'] },
  // 游戏适配
  hypergryph_launcher: { primary: 'gameAdapter', secondary: ['endfield'] },
  win_process_adapter: { primary: 'gameAdapter', secondary: ['universal'] },
  // 工具：BetterMas 只保留主标签「工具」
  bettermas: { primary: 'tools' },
  maafw_project_update: { primary: 'tools', secondary: ['maaFramework'] },
  mcp: { primary: 'tools', secondary: ['mcp'] },
  obs_replay: { primary: 'tools', secondary: ['failureReplay'] },
  periodic_event_reminder: { primary: 'tools', secondary: ['reminder', 'monthlyPass'] },
  running_overview: { primary: 'tools' },
  storage_cleaner: { primary: 'tools', secondary: ['cleanup'] },
  virtual_display: { primary: 'tools', secondary: ['unattended'] },
  // 游戏社区
  signflow: { primary: 'community', secondary: ['core'] },
  signflow_gacha: { primary: 'community', secondary: ['gacha'] },
  signflow_notes: { primary: 'community', secondary: ['dailyNotes'] },
  signflow_token: { primary: 'community', secondary: ['tokenAccess'] },
}

export type MarketTagTone = MarketPrimaryTagId | 'default'

/** 主标签筛选的固定顺序；未收录插件统一归入最后的「其他」。 */
export const MARKET_PRIMARY_TAG_IDS: readonly MarketPrimaryTagId[] = [
  'specialized',
  'emulator',
  'gameAdapter',
  'tools',
  'community',
  'other',
]

const PRIMARY_TAG_TONES = new Map<string, MarketPrimaryTagId>(
  MARKET_PRIMARY_TAG_IDS.flatMap(id =>
    Object.values(TAG_LABELS[id]).map(label => [label, id] as const)
  )
)

export function isMarketPrimaryTagId(value: unknown): value is MarketPrimaryTagId {
  return typeof value === 'string' && MARKET_PRIMARY_TAG_IDS.includes(value as MarketPrimaryTagId)
}

export function primaryMarketTagTone(tag: string): MarketTagTone {
  return PRIMARY_TAG_TONES.get(tag.trim()) ?? 'default'
}

export function primaryTagLabel(id: MarketPrimaryTagId, locale?: string): string {
  return TAG_LABELS[id][normalizeLocale(locale)]
}

/**
 * 未收录插件也必须有固定主标签：首标签已是任何语言的既有主标签（含其他）时原样保留，
 * 否则把「其他」放到第一位，原有标签继续作为副标签展示。
 */
export function normalizePluginTags(tags: readonly string[], locale?: string): string[] {
  const cleaned = tags.flatMap(tag => {
    const text = tag.trim()
    return text ? [text] : []
  })
  const tone = cleaned.length ? primaryMarketTagTone(cleaned[0]) : 'default'
  if (tone !== 'default') {
    const label = primaryTagLabel(tone, locale)
    return [label, ...cleaned.slice(1).filter(tag => tag !== label)]
  }
  const other = primaryTagLabel('other', locale)
  return [other, ...cleaned.filter(tag => tag !== other)]
}

export function curatedPluginTags(pluginId: string, locale?: string): string[] | undefined {
  if (!Object.prototype.hasOwnProperty.call(CURATED_PLUGIN_TAGS, pluginId)) return undefined
  const entry = CURATED_PLUGIN_TAGS[pluginId]
  const resolved = normalizeLocale(locale)
  const ids: MarketTagId[] = [entry.primary, ...(entry.secondary ?? [])]
  return ids.map(id => TAG_LABELS[id][resolved])
}
