import type {
  PluginReleaseNote,
  PluginCatalogDocument,
  PluginCatalogGetOut,
  PluginConfigDocument,
  ConfigEntry_ui,
  PluginRegistryDocument,
  PluginRegistryGetOut,
} from '@/api'
import { declarativeGroups } from '@/plugin-panel/declarative/declarativeLayout'
import { marketPluginIconSrc, pluginIconSrc } from '@/core/plugins/pluginIcon'
import {
  getPluginAdapterBinding,
  type PluginAdapterBinding,
} from '@/core/plugins/pluginScriptTypes'
import { isRemoteWeb } from '@/core/runtime/environment'
import { pluginActionHint, pluginToggleChecked } from './configActions'
import {
  curatedPluginTags,
  isMarketPrimaryTagId,
  normalizePluginTags,
  primaryMarketTagTone,
  type MarketPrimaryTagId,
} from './pluginMarketTags'

/**
 * 插件中心的视图模型与缺声明回落。
 *
 * 插件作者可能什么都不声明（没有显示名、描述、作者、许可证、链接、标签，也没有前端入口），
 * 各页签一律经这里整理后再展示，不各写各的回落。本模块只做纯计算，不读 i18n 实例、不发请求。
 */

export type PluginCategory = 'core' | 'specialized' | 'extension' | 'local'
export type InstalledFilter = 'all' | 'official' | 'update' | 'fault'
export const INSTALLED_FILTERS: readonly InstalledFilter[] = ['all', 'official', 'update', 'fault']
export type InstalledStatusFilter = 'all' | 'enabled' | 'disabled' | 'update' | 'fault'
export const INSTALLED_STATUS_FILTERS: readonly InstalledStatusFilter[] = [
  'all',
  'enabled',
  'disabled',
  'update',
  'fault',
]
export type MarketFilter = 'all' | 'specialized' | 'extension'
export const MARKET_FILTERS: readonly MarketFilter[] = ['all', 'specialized', 'extension']
/** 前端预设的「装机必备」推荐插件标识，按展示顺序排列。 */
export const FEATURED_PLUGIN_IDS: readonly string[] = [
  'general_emulator_adapter',
  'win_process_adapter',
]
export type DisableScope = 'scripts' | 'games' | 'plans' | 'tools'
export type LifecycleAction = 'enable' | 'disable' | 'reload' | 'uninstall'

/** 启停、重载、卸载的按钮文案键。写成字面量而不是拼接，词条审计才查得出失效的 core.plugins.* 键。 */
export const LIFECYCLE_LABEL_KEYS: Record<LifecycleAction, string> = {
  enable: 'core.plugins.enable',
  disable: 'core.plugins.disable',
  reload: 'core.plugins.reload',
  uninstall: 'core.plugins.uninstall',
}

/** 插件自带词条 `plugins.<pluginId>.<field>`；没有词条时返回 undefined。 */
export interface PluginTextSource {
  text(pluginId: string, field: 'display_name' | 'description'): string | undefined
  tags(pluginId: string): string[] | undefined
}

export interface PluginModelContext {
  /** 核心插件使用的应用图标地址。 */
  appIcon: string
  /** 当前界面语言，用于选择精选标签的本地化文案。 */
  locale: string
  texts: PluginTextSource
}

export const PLUGIN_ICON_TONES = ['primary', 'success', 'warning', 'neutral'] as const
export type PluginIconTone = (typeof PLUGIN_ICON_TONES)[number]
export type PluginIcon =
  | { kind: 'image'; src: string; fallback?: PluginIconFallback }
  | PluginIconFallback

type PluginIconFallback =
  | { kind: 'initial'; text: string; tone: PluginIconTone }
  | { kind: 'generic'; tone: PluginIconTone }

export type PluginStatusTone = 'success' | 'processing' | 'warning' | 'error' | 'default'
/** labelKey 为 null 时显示 raw（后端给了不认识的状态值）。 */
export interface PluginStatus {
  labelKey: string | null
  raw: string
  tone: PluginStatusTone
}

export type PluginLinkKind = 'docs' | 'homepage' | 'repository'
export interface PluginLink {
  kind: PluginLinkKind
  href: string
}
export type PluginPublisher = 'official' | 'local' | 'thirdParty'
export type PluginCodeDriftState = 'needs_reload' | 'package_removed' | null
export interface PluginDiagnostic {
  labelKey: string
  value: string
}

interface PluginCommonView {
  releaseNotes: PluginReleaseNote[]
  /** 条目 uid：已安装为注册表 uid，市场为目录 uid；命令目标即此 uid。 */
  uid: string
  /** 插件标识（plugin_name），缺失时为 null。 */
  pluginId: string | null
  name: string
  description: string | null
  version: string | null
  author: string | null
  license: string | null
  tags: string[]
  /** 主标签归一化后的分类；不在既有主标签内的插件统一为 other。 */
  primaryTagId: MarketPrimaryTagId
  packageName: string | null
  links: PluginLink[]
  /** 注册表或目录里的 requires_dist 原文。 */
  dependencies: string[]
  official: boolean
  publisher: PluginPublisher | null
  category: PluginCategory
  icon: PluginIcon
  binding: PluginAdapterBinding | null
  ui: ConfigEntry_ui | null | undefined
}

export interface MarketEntryView extends PluginCommonView {
  kind: 'market'
  updateNotes: PluginReleaseNote[]
  installedNotes: PluginReleaseNote[]
  /** 已安装版本；缺失按未安装处理。 */
  installedVersion: string | null
  installed: boolean
  /** 只取后端 update_available === true，前端不比较版本号。 */
  updateAvailable: boolean
  /** 当前发行包大小（字节）；统计接口暂不可用时为 null。 */
  sizeBytes: number | null
  /** PyPI 累计下载次数（不含镜像）；未收录时为 null。 */
  totalDownloads: number | null
  document: PluginCatalogDocument
}

export interface InstalledPluginView extends PluginCommonView {
  kind: 'installed'
  core: boolean
  local: boolean
  /** 注册表 source 原值；为空时不判官方、不显示来源。 */
  source: string | null
  enabled: boolean
  state: string
  status: PluginStatus
  fault: boolean
  error: string | null
  drift: PluginCodeDriftState
  disableImpact: DisableScope[]
  diagnostics: PluginDiagnostic[]
  /** 市场里同插件标识且后端判可更新的条目。 */
  upgrade: MarketEntryView | null
  document: PluginRegistryDocument
}

export type PluginView = InstalledPluginView | MarketEntryView

// ---------- 基础回落 ----------

/** 取第一个去空白后非空的字符串。 */
export function firstText(...values: unknown[]): string | null {
  for (const value of values) {
    if (typeof value !== 'string') continue
    const text = value.trim()
    if (text) return text
  }
  return null
}

const textList = (value: unknown): string[] =>
  Array.isArray(value) ? value.flatMap(item => firstText(item) ?? []) : []

/** 副标题只拼有值的部分，不出现开头、结尾或连续的分隔符。 */
export function joinSegments(parts: readonly unknown[], separator = ' · '): string {
  return parts.flatMap(part => firstText(part) ?? []).join(separator)
}

/** 只认 http / https 绝对地址，其余当作没有。 */
function safeHttpUrl(value: unknown): string | null {
  const text = firstText(value)
  if (!text) return null
  try {
    const url = new URL(text)
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : null
  } catch {
    return null
  }
}

function pluginLinks(info: {
  docs_url?: string | null
  homepage?: string | null
  repository?: string | null
}): PluginLink[] {
  const links: Array<[PluginLinkKind, unknown]> = [
    ['docs', info.docs_url],
    ['homepage', info.homepage],
    ['repository', info.repository],
  ]
  return links.flatMap(([kind, value]) => {
    const href = safeHttpUrl(value)
    return href ? [{ kind, href }] : []
  })
}

/**
 * 名称依次取插件词条、注册表显示名、市场目录里同一插件的名称、插件标识、条目 uid。
 * 目录名称只给已安装条目兜底：装着的旧版本没声明显示名、目录里的新版本声明了。
 */
function resolvePluginName(
  uid: string,
  info: { plugin_name?: string | null; display_name?: string | null },
  texts: PluginTextSource,
  catalogName?: string | null
): string {
  const pluginId = firstText(info.plugin_name)
  // 没声明显示名时后端拿插件标识顶上，这种不算显示名，让给后面的兜底。
  const declared = (value: unknown) => {
    const text = firstText(value)
    return text && text !== pluginId ? text : undefined
  }
  return (
    firstText(
      declared(pluginId ? texts.text(pluginId, 'display_name') : undefined),
      declared(info.display_name),
      catalogName
    ) ??
    pluginId ??
    uid
  )
}

function resolveDescription(
  info: { plugin_name?: string | null; description?: string | null },
  texts: PluginTextSource
): string | null {
  const pluginId = firstText(info.plugin_name)
  return firstText(pluginId ? texts.text(pluginId, 'description') : undefined, info.description)
}

/** 标签优先取本地精选标签表（主标签在前、副标签在后），不在表里再回落插件词条与目录标签。 */
function resolveTags(
  info: { plugin_name?: string | null; tags?: readonly string[] | null },
  texts: PluginTextSource,
  locale?: string
): string[] {
  const pluginId = firstText(info.plugin_name)
  if (pluginId) {
    const curated = curatedPluginTags(pluginId, locale)
    if (curated) return curated
  }
  const localized = pluginId ? texts.tags(pluginId) : undefined
  return normalizePluginTags(localized ? textList(localized) : textList(info.tags), locale)
}

function resolvePrimaryTagId(tags: readonly string[]): MarketPrimaryTagId {
  const tone = primaryMarketTagTone(primaryTag(tags) ?? '')
  return tone === 'default' ? 'other' : tone
}

/** 同一个标识每次落到同一种颜色（FNV-1a）。 */
function pluginIconTone(key: string): PluginIconTone {
  let hash = 0x811c9dc5
  for (let index = 0; index < key.length; index += 1) {
    hash ^= key.charCodeAt(index)
    hash = Math.imul(hash, 0x01000193) >>> 0
  }
  return PLUGIN_ICON_TONES[hash % PLUGIN_ICON_TONES.length]
}

/** 首字母取显示名第一个字符（英文转大写），显示名为空取插件标识首字符。 */
function pluginInitial(displayName: unknown, pluginId: unknown): string | null {
  const source = firstText(displayName) ?? firstText(pluginId)
  if (!source) return null
  return Array.from(source)[0].toUpperCase()
}

/** 优先使用插件自己的头像，再回退到应用图标、名称首字符或通用图标。 */
export function resolvePluginIcon(input: {
  uid: string
  pluginId: string | null
  displayName: string | null
  core: boolean
  appIcon: string
  imageSrc?: string
}): PluginIcon {
  const tone = pluginIconTone(input.pluginId ?? input.uid)
  const text = pluginInitial(input.displayName, input.pluginId)
  const fallback: PluginIconFallback = text
    ? { kind: 'initial', text, tone }
    : { kind: 'generic', tone }
  if (input.imageSrc) return { kind: 'image', src: input.imageSrc, fallback }
  if (input.core && firstText(input.appIcon)) return { kind: 'image', src: input.appIcon }
  return fallback
}

const KNOWN_TRANSITIONS = new Set(['loading', 'enabling', 'reloading', 'disabling', 'unloading'])

/** 状态不认识时显示原值、用中性颜色；缺失按未加载。 */
export function pluginStatus(state: unknown, drift: PluginCodeDriftState = null): PluginStatus {
  const raw = firstText(state) ?? 'unloaded'
  if (drift === 'package_removed')
    return { labelKey: 'bootstrap.pluginBatch.removedKept', raw, tone: 'default' }
  if (raw === 'fault_load' || raw === 'fault_runtime')
    return { labelKey: 'core.plugins.status.fault', raw, tone: 'error' }
  if (KNOWN_TRANSITIONS.has(raw))
    return { labelKey: `core.plugins.state.${raw}`, raw, tone: 'processing' }
  if (raw === 'enabled')
    return drift === 'needs_reload'
      ? { labelKey: 'core.plugins.status.needsReload', raw, tone: 'warning' }
      : { labelKey: 'core.plugins.status.enabled', raw, tone: 'success' }
  if (raw === 'disabled') return { labelKey: 'core.plugins.status.disabled', raw, tone: 'default' }
  if (raw === 'unloaded') return { labelKey: 'core.plugins.status.unloaded', raw, tone: 'default' }
  return { labelKey: null, raw, tone: 'default' }
}

function codeDrift(value: unknown): PluginCodeDriftState {
  return value === 'needs_reload' || value === 'package_removed' ? value : null
}

/** 已知来源给词条键；不认识的来源返回 null，由调用方显示原值；来源为空时整段不显示。 */
export function sourceLabelKey(source: string | null): string | null {
  return source && ['local', 'installed', 'market', 'package'].includes(source)
    ? `core.plugins.source.${source}`
    : null
}

/** PyPI 将大小写及连续的点、下划线、连字符视为同一发行包名。 */
function packageKey(name: string | null) {
  return name?.toLowerCase().replace(/[-_.]+/g, '-')
}

const disableScopes = (value: unknown): DisableScope[] =>
  Array.isArray(value)
    ? value.filter(
        (scope): scope is DisableScope =>
          scope === 'scripts' || scope === 'games' || scope === 'plans' || scope === 'tools'
      )
    : []

// ---------- 条目整理 ----------

function documentsOf<T>(
  result: { order?: Array<{ uid: string }>; data?: Record<string, T> } | null | undefined
): Array<[string, T | undefined]> {
  const data = result?.data ?? {}
  const uids = result?.order?.length ? result.order.map(item => item.uid) : Object.keys(data)
  return uids.map(uid => [uid, data[uid]])
}

function isSpecializedAdapter(
  document: PluginRegistryDocument | undefined,
  binding: PluginAdapterBinding | null
): boolean {
  return document?.isAdapter ?? Boolean(binding || disableScopes(document?.disableImpact).length)
}

export function toMarketViews(
  catalog: PluginCatalogGetOut | null | undefined,
  registry: PluginRegistryGetOut | null | undefined,
  context: PluginModelContext
): MarketEntryView[] {
  const registryById = new Map<string, PluginRegistryDocument>()
  for (const [, document] of documentsOf(registry)) {
    const id = firstText(document?.info?.plugin_name)
    if (id && document && document.info?.code_drift !== 'package_removed')
      registryById.set(id, document)
  }
  return documentsOf(catalog).map(([uid, document]) => {
    const info = document?.info ?? {}
    const pluginId = firstText(info.plugin_name)
    const installedDocument = pluginId ? registryById.get(pluginId) : undefined
    const binding = getPluginAdapterBinding(installedDocument)
    const packageName = firstText(info.package_name)
    const organization = firstText(info.publisher_organization)
    const official = organization === 'auto-mas'
    const installedVersion = firstText(info.installed_version)
    const tags = resolveTags(info, context.texts, context.locale)
    return {
      kind: 'market',
      releaseNotes: (info.changelog ?? []).filter(
        note => note.version === info.changelog_versions?.target
      ),
      installedNotes: (info.changelog ?? []).filter(
        note => note.version === info.changelog_versions?.installed
      ),
      updateNotes: (info.changelog ?? []).filter(note =>
        info.changelog_versions?.updates?.includes(note.version)
      ),
      uid,
      pluginId,
      name: resolvePluginName(uid, info, context.texts),
      description: resolveDescription(info, context.texts),
      version: firstText(info.version),
      author: firstText(info.author),
      license: firstText(info.license),
      tags,
      primaryTagId: resolvePrimaryTagId(tags),
      packageName,
      links: pluginLinks(info),
      dependencies: textList(info.requires_dist),
      official,
      publisher: official ? 'official' : organization ? 'thirdParty' : null,
      category: isSpecializedAdapter(installedDocument, binding) ? 'specialized' : 'extension',
      icon: resolvePluginIcon({
        uid,
        pluginId,
        displayName: firstText(
          pluginId ? context.texts.text(pluginId, 'display_name') : undefined,
          info.display_name
        ),
        core: false,
        imageSrc: marketPluginIconSrc(info.icon_png) ?? binding?.logo,
        appIcon: context.appIcon,
      }),
      binding,
      ui: document?.ui,
      installedVersion,
      installed: installedVersion !== null,
      updateAvailable: info.update_available === true,
      sizeBytes:
        typeof info.size_bytes === 'number' &&
        Number.isFinite(info.size_bytes) &&
        info.size_bytes > 0
          ? info.size_bytes
          : null,
      totalDownloads:
        typeof info.total_downloads === 'number' &&
        Number.isFinite(info.total_downloads) &&
        info.total_downloads >= 0
          ? info.total_downloads
          : null,
      document: document ?? { uid, ui: {} },
    }
  })
}

function diagnosticsOf(info: NonNullable<PluginRegistryDocument['info']>): PluginDiagnostic[] {
  const items: Array<[string, unknown]> = [
    ['core.plugins.attribute.importName', info.import_name],
    ['core.plugins.attribute.lifecycle', info.lifecycle_context],
    ['core.plugins.attribute.codeDrift', info.code_drift],
    ['core.plugins.attribute.requires', textList(info.requires).join(', ')],
    ['core.plugins.attribute.wants', textList(info.wants).join(', ')],
    ['core.plugins.attribute.error', info.last_error],
  ]
  return items.flatMap(([labelKey, value]) => {
    const text = firstText(value)
    return text ? [{ labelKey, value: text }] : []
  })
}

export function toInstalledViews(
  registry: PluginRegistryGetOut | null | undefined,
  market: readonly MarketEntryView[],
  context: PluginModelContext
): InstalledPluginView[] {
  // 来源缺失的登记只用于保留配置供恢复，不算已安装条目。
  const installed = documentsOf(registry).filter(
    ([, document]) => document?.info?.code_drift !== 'package_removed'
  )
  return installed.map(([uid, document]) => {
    const info = document?.info ?? {}
    const pluginId = firstText(info.plugin_name)
    const binding = getPluginAdapterBinding(document)
    const core = info.is_core === true
    const source = firstText(info.source)
    const local = info.is_local === true || source === 'local'
    const packageName = firstText(info.package_name)
    const disableImpact = disableScopes(document?.disableImpact)
    const drift = codeDrift(info.code_drift)
    const status = pluginStatus(info.state, drift)
    const catalogEntry = pluginId ? market.find(entry => entry.pluginId === pluginId) : undefined
    const distributionPublisher =
      packageName &&
      catalogEntry &&
      packageKey(packageName) === packageKey(catalogEntry.packageName)
        ? catalogEntry.publisher
        : null
    const publisher: PluginPublisher | null = core
      ? 'official'
      : local
        ? 'local'
        : source === 'installed'
          ? distributionPublisher
          : null
    // 目录条目自己也没有名称时它的 name 就是插件标识，不算兜底。
    const catalogName = catalogEntry && catalogEntry.name !== pluginId ? catalogEntry.name : null
    const name = resolvePluginName(uid, info, context.texts, catalogName)
    const tags = resolveTags(info, context.texts, context.locale)
    return {
      kind: 'installed',
      // 两份查询可独立刷新，只有目录中记录的安装身份仍匹配时才回看该版。
      releaseNotes:
        source === 'installed' &&
        !local &&
        !core &&
        packageName &&
        catalogEntry &&
        packageKey(packageName) === packageKey(catalogEntry.packageName) &&
        info.version === catalogEntry.installedVersion &&
        drift !== 'package_removed'
          ? catalogEntry.installedNotes
          : [],
      uid,
      pluginId,
      name,
      description: resolveDescription(info, context.texts),
      version: firstText(info.version),
      author: firstText(info.author),
      license: firstText(info.license),
      tags,
      primaryTagId: resolvePrimaryTagId(tags),
      packageName,
      links: pluginLinks(info),
      dependencies: textList(info.requires_dist),
      official: publisher === 'official',
      publisher,
      category: core
        ? 'core'
        : local
          ? 'local'
          : isSpecializedAdapter(document, binding)
            ? 'specialized'
            : 'extension',
      icon: resolvePluginIcon({
        uid,
        pluginId,
        displayName: name === pluginId || name === uid ? null : name,
        core,
        imageSrc: binding?.logo ?? pluginIconSrc(document?.iconPng),
        appIcon: context.appIcon,
      }),
      binding,
      ui: document?.ui,
      core,
      local,
      source,
      enabled: info.enabled === true,
      state: status.raw,
      status,
      fault: status.tone === 'error',
      error: firstText(info.last_error),
      drift,
      disableImpact,
      diagnostics: diagnosticsOf(info),
      upgrade:
        (pluginId && market.find(entry => entry.pluginId === pluginId && entry.updateAvailable)) ||
        null,
      document: document ?? { uid, ui: {} },
    }
  })
}

// ---------- 详情字段 ----------

export type DetailFieldKey =
  | 'author'
  | 'license'
  | 'publisher'
  | 'source'
  | 'packageName'
  | 'tags'
  | 'dependencies'

/**
 * 详情里有值的字段，缺哪项不显示哪项。已安装有来源时把包名并进「来源」；
 * 市场条目、或已安装但来源为空时单列「包名」，不因来源缺失把包名一起丢掉。
 */
export function detailFieldKeys(view: PluginView): DetailFieldKey[] {
  const source = view.kind === 'installed' && view.source !== null
  const present: Record<DetailFieldKey, boolean> = {
    author: view.author !== null,
    license: view.license !== null,
    publisher: view.publisher !== null,
    source,
    packageName: !source && view.packageName !== null,
    tags: view.tags.length > 0,
    dependencies: view.dependencies.length > 0,
  }
  return (Object.keys(present) as DetailFieldKey[]).filter(key => present[key])
}

// ---------- 用量与停用拦截 ----------

export interface UsageScript {
  uid: string
  name: string
  scriptType: string
  /** 账号数；读不到时为 null。 */
  accounts: number | null
}

export interface PluginUsageSource {
  state: 'loading' | 'error' | 'ready'
  scripts: readonly UsageScript[]
  /** 计划表按配置类型计数；读不到时为 null。 */
  planCounts: Readonly<Record<string, number>> | null
}

/**
 * 用量来源状态。current 表示本次进入插件中心后已成功取到过托管列表；
 * 跨页缓存里的旧数据不算，一律按加载中处理，不能据此放行停用与卸载。
 */
export function usageSourceState(input: {
  failed: boolean
  current: boolean
}): PluginUsageSource['state'] {
  if (input.failed) return 'error'
  return input.current ? 'ready' : 'loading'
}

export type PluginUsage =
  /** 不带数据的普通插件。 */
  | { kind: 'none' }
  /** 能对上托管类型，但托管列表还没加载完。 */
  | { kind: 'pending' }
  /** 能对上托管类型，但托管列表加载失败。 */
  | { kind: 'failed' }
  /** 对不上托管类型，后端说停用有数据影响（第三方专项）。 */
  | { kind: 'impactOnly'; scopes: DisableScope[] }
  | {
      kind: 'counted'
      scripts: UsageScript[]
      scriptCount: number
      accountCount: number | null
      planCount: number | null
    }

export function pluginUsage(
  view: Pick<InstalledPluginView, 'binding' | 'disableImpact'>,
  source: PluginUsageSource
): PluginUsage {
  const binding = view.binding
  if (!binding)
    return view.disableImpact.length
      ? { kind: 'impactOnly', scopes: [...view.disableImpact] }
      : { kind: 'none' }
  if (source.state === 'loading') return { kind: 'pending' }
  if (source.state === 'error') return { kind: 'failed' }
  const scripts = source.scripts.filter(script => script.scriptType === binding.scriptType)
  const accounts = scripts.map(script => script.accounts)
  return {
    kind: 'counted',
    scripts,
    scriptCount: scripts.length,
    accountCount: accounts.every(count => count !== null)
      ? accounts.reduce<number>((sum, count) => sum + (count ?? 0), 0)
      : null,
    planCount:
      binding.planConfigType && source.planCounts
        ? (source.planCounts[binding.planConfigType] ?? 0)
        : null,
  }
}

export type UsageSegmentKey =
  | 'core.plugins.usage.scripts'
  | 'core.plugins.usage.accounts'
  | 'core.plugins.usage.plans'
export interface UsageSegment {
  key: UsageSegmentKey
  count: number
}

/** 只有确定的正数才显示，拿不到或为 0 的段不显示。 */
export function usageSegments(usage: PluginUsage): UsageSegment[] {
  if (usage.kind !== 'counted') return []
  const segments: Array<[UsageSegmentKey, number | null]> = [
    ['core.plugins.usage.scripts', usage.scriptCount],
    ['core.plugins.usage.accounts', usage.accountCount],
    ['core.plugins.usage.plans', usage.planCount],
  ]
  return segments.flatMap(([key, count]) => (count ? [{ key, count }] : []))
}

/** 连带范围里的一个专项及其用量。 */
export interface CascadeUsage {
  view: { pluginId: string; name: string }
  usage: PluginUsage
}

/** 会被一并停用、名下还有托管或计划表的专项。 */
export interface CascadeInUse {
  pluginId: string
  name: string
  scripts: number
  plans: number
}

export type LifecycleDecision =
  /** 有托管在用，前端拦住，列出在用托管。 */
  | { kind: 'blockedInUse'; scripts: UsageScript[] }
  /** 会连带停用的专项名下还有托管或计划表，前端拦住，列出这些专项（后端同样拒绝）。 */
  | { kind: 'blockedCascade'; plugins: CascadeInUse[] }
  /** 用量还不知道，先拦住并提示重试，不当成没有托管。 */
  | { kind: 'blockedUnknown'; reason: 'loading' | 'failed' }
  /** 照现有流程确认后执行；scopes 为后端给的影响范围（可能为空）。 */
  | { kind: 'confirm'; scopes: DisableScope[] }
  | { kind: 'direct' }

/**
 * 停用与卸载的拦截判断；按钮能否点仍由界面提示决定，见 actionHint。
 * cascade 为连带范围里各专项的用量（见 lifecycleCascadeUsage），用量不明同样先拦住。
 */
export function lifecycleDecision(
  action: 'disable' | 'uninstall',
  view: Pick<InstalledPluginView, 'disableImpact'>,
  usage: PluginUsage,
  cascade: readonly CascadeUsage[] = []
): LifecycleDecision {
  if (usage.kind === 'pending') return { kind: 'blockedUnknown', reason: 'loading' }
  if (usage.kind === 'failed') return { kind: 'blockedUnknown', reason: 'failed' }
  if (usage.kind === 'counted' && usage.scriptCount > 0)
    return { kind: 'blockedInUse', scripts: usage.scripts }
  if (cascade.some(item => item.usage.kind === 'pending'))
    return { kind: 'blockedUnknown', reason: 'loading' }
  if (cascade.some(item => item.usage.kind === 'failed'))
    return { kind: 'blockedUnknown', reason: 'failed' }
  const plugins = cascade.flatMap(({ view: item, usage: used }) => {
    if (used.kind !== 'counted') return []
    const plans = used.planCount ?? 0
    return used.scriptCount > 0 || plans > 0
      ? [{ pluginId: item.pluginId, name: item.name, scripts: used.scriptCount, plans }]
      : []
  })
  if (plugins.length) return { kind: 'blockedCascade', plugins }
  if (action === 'uninstall') return { kind: 'confirm', scopes: [...view.disableImpact] }
  return view.disableImpact.length
    ? { kind: 'confirm', scopes: [...view.disableImpact] }
    : { kind: 'direct' }
}

/** 停用或卸载时后端会一并拆掉的下游插件（disableCascade / uninstallCascade）。 */
export function lifecycleCascade(
  action: 'disable' | 'uninstall',
  view: Pick<InstalledPluginView, 'document'>
): string[] {
  const names = action === 'disable' ? view.document.disableCascade : view.document.uninstallCascade
  return [...(names ?? [])]
}

/** 连带范围里能对上托管类型的专项及其用量，交给 lifecycleDecision 判断要不要拦。 */
export function lifecycleCascadeUsage(
  action: 'disable' | 'uninstall',
  view: Pick<InstalledPluginView, 'document'>,
  installed: readonly InstalledPluginView[],
  usageOf: (view: InstalledPluginView) => PluginUsage
): CascadeUsage[] {
  const names = new Set(lifecycleCascade(action, view))
  return installed.flatMap(item =>
    item.binding && item.pluginId !== null && names.has(item.pluginId)
      ? [{ view: { pluginId: item.pluginId, name: item.name }, usage: usageOf(item) }]
      : []
  )
}

/** 停用或卸载会一并删除的托管（名称）与计划表（张数）：本插件及连带范围里各专项名下的。 */
export function lifecycleAffected(
  action: 'disable' | 'uninstall',
  view: Pick<InstalledPluginView, 'pluginId' | 'document'>,
  installed: readonly InstalledPluginView[],
  usageOf: (view: InstalledPluginView) => PluginUsage
): { scripts: string[]; plans: number } {
  const names = new Set([view.pluginId, ...lifecycleCascade(action, view)])
  const scripts: string[] = []
  let plans = 0
  for (const item of installed) {
    if (!item.binding || !names.has(item.pluginId)) continue
    const usage = usageOf(item)
    if (usage.kind !== 'counted') continue
    scripts.push(...usage.scripts.map(script => script.name))
    plans += usage.planCount ?? 0
  }
  return { scripts, plans }
}

// ---------- 操作可见性（只读后端界面提示） ----------

/** 网页端插件环境只读：安装（含升级）与卸载要在主机桌面完成，网关也会拒绝。 */
const REMOTE_HIDDEN_ACTIONS = new Set<LifecycleAction | 'install'>(['install', 'uninstall'])

export function actionHint(view: Pick<PluginView, 'ui'>, action: LifecycleAction | 'install') {
  if (isRemoteWeb && REMOTE_HIDDEN_ACTIONS.has(action)) return undefined
  return pluginActionHint(view.ui, 'info', action)
}
export const actionVisible = (view: Pick<PluginView, 'ui'>, action: LifecycleAction | 'install') =>
  actionHint(view, action) !== undefined
export const actionEditable = (view: Pick<PluginView, 'ui'>, action: LifecycleAction | 'install') =>
  actionHint(view, action)?.editable === true

/** 不带数据的普通插件用行内开关启停；带数据的走「更多」菜单。 */
export function usesInlineToggle(view: Pick<InstalledPluginView, 'binding' | 'disableImpact'>) {
  return view.binding === null && view.disableImpact.length === 0
}

export interface ToggleState {
  visible: boolean
  checked: boolean
  /** 切换时要提交的命令。 */
  action: 'enable' | 'disable'
  editable: boolean
}

export function toggleState(view: Pick<InstalledPluginView, 'ui' | 'enabled'>): ToggleState {
  const checked = pluginToggleChecked(view.ui, view.enabled)
  const action = checked ? 'disable' : 'enable'
  return {
    visible: actionVisible(view, 'enable') || actionVisible(view, 'disable'),
    checked,
    action,
    editable: actionEditable(view, action),
  }
}

/** 「更新至 x」按钮文案；目录条目没有版本号时回落为「升级」。 */
export function updateActionLabel(version: string | null): {
  key: 'core.plugins.updateTo' | 'core.plugins.upgrade'
  params: { version?: string }
} {
  return version
    ? { key: 'core.plugins.updateTo', params: { version } }
    : { key: 'core.plugins.upgrade', params: {} }
}

export type MarketAction = 'update' | 'install' | 'installed'
/** 市场按钮：可更新 → 更新至；已安装 → 已安装；否则安装。 */
export function marketAction(
  entry: Pick<MarketEntryView, 'installed' | 'updateAvailable'>
): MarketAction {
  if (entry.updateAvailable) return 'update'
  return entry.installed ? 'installed' : 'install'
}

// ---------- 搜索、筛选、分组 ----------

/** 不区分大小写，匹配名称、简介、插件标识、包名、作者与标签；空查询全部通过。 */
export function matchesSearch(view: PluginView, query: string): boolean {
  const needle = query.trim().toLowerCase()
  if (!needle) return true
  return [view.name, view.description, view.pluginId, view.packageName, view.author, ...view.tags]
    .flatMap(value => firstText(value) ?? [])
    .some(value => value.toLowerCase().includes(needle))
}

export function matchesInstalledFilter(view: InstalledPluginView, filter: InstalledFilter) {
  if (filter === 'official') return view.official
  if (filter === 'update') return view.upgrade !== null
  if (filter === 'fault') return view.fault
  return true
}

export function matchesInstalledStatus(
  view: Pick<InstalledPluginView, 'state' | 'fault' | 'upgrade'>,
  filter: InstalledStatusFilter
) {
  if (filter === 'enabled') return view.state === 'enabled'
  if (filter === 'disabled') return view.state === 'disabled' || view.state === 'unloaded'
  if (filter === 'update') return view.upgrade !== null
  if (filter === 'fault') return view.fault
  return true
}

export function matchesMarketFilter(view: MarketEntryView, filter: MarketFilter) {
  if (filter === 'specialized') return view.category === 'specialized'
  if (filter === 'extension') return view.category !== 'specialized'
  return true
}

/** 主标签固定排在标签列表第一位；过滤空标签后取第一项。 */
function primaryTag(tags: readonly string[]): string | null {
  for (const raw of tags) {
    const tag = raw.trim()
    if (tag) return tag
  }
  return null
}

/** 标签筛选只匹配归一化后的主标签；可传主标签 id 或任意界面语言的主标签文案。 */
export function matchesPrimaryTag(
  view: Pick<PluginView, 'tags' | 'primaryTagId'>,
  selectedTag: string | null | undefined
) {
  const needle = firstText(selectedTag)
  if (!needle) return true
  const tone = isMarketPrimaryTagId(needle) ? needle : primaryMarketTagTone(needle)
  if (tone !== 'default') return view.primaryTagId === tone
  return primaryTag(view.tags) === needle
}

export const matchesMarketTag = (
  view: Pick<MarketEntryView, 'tags' | 'primaryTagId'>,
  selectedTag: string | null | undefined
) => matchesPrimaryTag(view, selectedTag)

export const matchesInstalledTag = (
  view: Pick<InstalledPluginView, 'tags' | 'primaryTagId'>,
  selectedTag: string | null | undefined
) => matchesPrimaryTag(view, selectedTag)

/** 装机必备推荐条目：仅展示尚未安装的预设官方插件，按 FEATURED_PLUGIN_IDS 顺序返回。 */
export function featuredMarketEntries(market: readonly MarketEntryView[]): MarketEntryView[] {
  const byId = new Map<string, MarketEntryView>()
  for (const entry of market) {
    if (entry.pluginId && !entry.installed) byId.set(entry.pluginId, entry)
  }
  return FEATURED_PLUGIN_IDS.flatMap(id => {
    const entry = byId.get(id)
    return entry ? [entry] : []
  })
}

export interface PluginGroup {
  /** 归一化主标签；未匹配既有主标签的插件统一归入 other。 */
  tagId: MarketPrimaryTagId
  views: InstalledPluginView[]
}

/** 按主标签分组，组内与组间均保持首次出现的顺序，空组不出现。 */
export function groupInstalled(views: readonly InstalledPluginView[]): PluginGroup[] {
  const groups = new Map<MarketPrimaryTagId, InstalledPluginView[]>()
  for (const view of views) {
    const bucket = groups.get(view.primaryTagId)
    if (bucket) bucket.push(view)
    else groups.set(view.primaryTagId, [view])
  }
  return [...groups.entries()].map(([tagId, items]) => ({
    tagId,
    views: items,
  }))
}

// ---------- 市场栅格 ----------

export const MARKET_CARD_MIN_WIDTH = 300
export const MARKET_CARD_GAP = 16

/**
 * 取容器能放下的最大列数；末行只剩一张时，取不少于 2 列、末行不再只剩一张的最大列数，
 * 找不到就保持最大列数，不退成单列。
 */
export function marketColumnCount(
  containerWidth: number,
  cardCount: number,
  minCardWidth = MARKET_CARD_MIN_WIDTH,
  gap = MARKET_CARD_GAP
): number {
  const width = Number.isFinite(containerWidth) ? Math.max(containerWidth, 0) : 0
  const max = Math.max(1, Math.floor((width + gap) / (minCardWidth + gap)))
  for (let columns = max; columns >= 2; columns -= 1) {
    if (cardCount <= columns || cardCount % columns !== 1) return columns
  }
  return max
}

// ---------- 更新 ----------

export interface PluginUpdateView {
  /** 市场条目，安装命令提交它的 uid。 */
  entry: MarketEntryView
  installed: InstalledPluginView | null
  /** 现版本；拿不到时为 null，不显示。 */
  fromVersion: string | null
  toVersion: string | null
}

/** 可更新列表只看后端给的 update_available，按目录顺序。 */
export function updatableEntries(
  market: readonly MarketEntryView[],
  installed: readonly InstalledPluginView[]
): PluginUpdateView[] {
  return market
    .filter(entry => entry.updateAvailable)
    .map(entry => {
      const record =
        (entry.pluginId && installed.find(view => view.pluginId === entry.pluginId)) || null
      return {
        entry,
        installed: record,
        fromVersion: entry.installedVersion ?? record?.version ?? null,
        toVersion: entry.version,
      }
    })
}

// ---------- 设置入口 ----------

export type SettingsVisibility = 'visible' | 'hidden' | 'unknown' | 'loading'

/** 插件中心按表单实际能渲染的分组展示设置入口。 */
export const pluginSettingsGroups = (config?: PluginConfigDocument | null) =>
  declarativeGroups(config?.ui)

/** 确定没有可见设置才隐藏；读失败时仍给入口，由设置页显示失败与重试。 */
export const showSettingsEntry = (visibility: SettingsVisibility) =>
  visibility === 'visible' || visibility === 'unknown'

/** 包内声明了设置页的插件（如更好的MAS）即使停用也保留管理入口，其余按配置可见性判断。 */
export const showPluginSettingsEntry = (
  view: Pick<InstalledPluginView, 'document'>,
  visibility: SettingsVisibility
) => view.document.hasSettingsUi === true || showSettingsEntry(visibility)

// ---------- 安装阶段 ----------

export type InstallPhase =
  | 'queued'
  | 'running'
  | 'waiting'
  | 'restarting'
  | 'recovering'
  | 'succeeded'
  | 'failed'
  | 'cancelled'

export const isInstallPhaseActive = (phase: InstallPhase | null | undefined) =>
  phase === 'queued' ||
  phase === 'running' ||
  phase === 'waiting' ||
  phase === 'restarting' ||
  phase === 'recovering'

/** 需要重启后端的阶段：等待当前任务结束、重启中、恢复原环境。 */
export const isInstallRestartPhase = (phase: InstallPhase | null | undefined) =>
  phase === 'waiting' || phase === 'restarting' || phase === 'recovering'

export function installPhaseLabelKey(phase: InstallPhase, upgrade: boolean): string {
  // 前缀写全：只拼到 `core.plugins.` 的话，词条审计会把整个 core.plugins.* 都当成在用。
  if (isInstallRestartPhase(phase))
    return upgrade
      ? `core.plugins.upgradeProgress.${phase}`
      : `core.plugins.installProgress.${phase}`
  if (phase === 'running')
    return `core.plugins.installPhase.${upgrade ? 'upgrading' : 'installing'}`
  return `core.plugins.installPhase.${phase}`
}
