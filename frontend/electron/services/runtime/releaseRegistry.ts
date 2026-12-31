import { readFile, readdir } from 'node:fs/promises'
import { join } from 'node:path'
import { parse } from 'yaml'
import { readBackendDocumentStrict } from '../backendConfig'
import { canonicalPackage } from './pluginConflictReport'

export const validPackage = /^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$/i
// 与 packaging.version.Version 的公开版本、预发布、修订、开发及本地后缀保持同一语法。
const version =
  /^\s*v?(?:(\d+)!)?(\d+(?:\.\d+)*)(?:[-_.]?(alpha|a|beta|b|preview|pre|c|rc)[-_.]?(\d*))?(?:-(\d+)|[-_.]?(?:post|rev|r)[-_.]?(\d*))?(?:[-_.]?dev[-_.]?(\d*))?(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?\s*$/i
export function validVersion(value: unknown): value is string {
  return typeof value === 'string' && version.test(value)
}

// 与在线预览的 Version.public 一致。范围下限不含本地构建号，原始已装版本仍参与撤包检查。
function publicVersion(value: string) {
  const match = version.exec(value.toLowerCase())
  if (!match) throw new Error('插件版本下限无效')
  const [, epochText, releaseText, pre, preNumber, revision, postText, devText] = match
  const epoch = BigInt(epochText ?? 0)
  const release = releaseText.split('.').map(BigInt)
  const label = !pre ? '' : pre.startsWith('a') ? 'a' : pre.startsWith('b') ? 'b' : 'rc'
  const post = revision ?? postText
  const text =
    (epoch ? epoch + '!' : '') +
    release.join('.') +
    (label ? label + BigInt(preNumber) : '') +
    (post === undefined ? '' : '.post' + BigInt(post)) +
    (devText === undefined ? '' : '.dev' + BigInt(devText))
  // 纯 dev 早于 alpha。相同预发布或修订版本中，有 dev 后缀的版本排在无后缀版本之前。
  const phase =
    !label && post === undefined && devText !== undefined ? -1 : ['a', 'b', 'rc', ''].indexOf(label)
  const suffix = [
    BigInt(phase),
    BigInt(preNumber ?? 0),
    BigInt(post ?? -1),
    devText === undefined ? 1n : 0n,
    BigInt(devText ?? 0),
  ]
  const local = value.trim().toLowerCase().split('+')[1]?.split(/[-_.]/) ?? []
  return { epoch, release, suffix, local, text }
}

// 公开版本相等时，先按本地构建号选出原版本，再去掉构建号，保留其发行段精度。
function compareLocal(left: string[], right: string[]) {
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const a = left[i],
      b = right[i]
    if (a === b) continue
    const numericA = /^\d+$/.test(a),
      numericB = /^\d+$/.test(b)
    if (numericA !== numericB) return numericA ? 1n : -1n
    if (!numericA) return a > b ? 1n : -1n
    const delta = BigInt(a) - BigInt(b)
    if (delta) return delta
  }
  return BigInt(left.length - right.length)
}

function compareParts(left: bigint[], right: bigint[]) {
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    const delta = (left[i] ?? 0n) - (right[i] ?? 0n)
    if (delta) return delta
  }
  return 0n
}

export function sameVersion(left: string, right: string) {
  const a = publicVersion(left)
  const b = publicVersion(right)
  return (
    a.epoch === b.epoch &&
    compareParts(a.release, b.release) === 0n &&
    compareParts(a.suffix, b.suffix) === 0n &&
    compareLocal(a.local, b.local) === 0n
  )
}

export function versionFloor(versions: (string | null | undefined)[]) {
  let highest: ReturnType<typeof publicVersion> | undefined
  for (const value of versions) {
    if (!value) continue
    const next = publicVersion(value)
    if (
      !highest ||
      (next.epoch - highest.epoch ||
        compareParts(next.release, highest.release) ||
        compareParts(next.suffix, highest.suffix) ||
        compareLocal(next.local, highest.local)) > 0n
    )
      highest = next
  }
  return highest ? '>=' + highest.text : ''
}

export function validPlugin(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    /^(?!\.{1,2}$)[^/\\:*?"<>|\s]+$/.test(value) &&
    ![...value].some(char => char.charCodeAt(0) < 32)
  )
}

export type InstalledReleasePlugin = {
  pluginName: string
  packageName: string
  version: string
  requiresDist: string[]
  enabled?: boolean
  displayNameI18n?: Record<string, string>
  configTypes?: string[]
  gameType?: string
}

// 与 registry_read.registry_infos 一致。停用项仍属于已装发行包，未登记和登记损坏必须区分。
export async function readReleaseRegistry(
  dataRoot: string,
  missing?: Map<string, string>
): Promise<InstalledReleasePlugin[] | undefined> {
  const raw = await readFile(join(dataRoot, 'config/plugin_registry.yaml'), 'utf8').catch(
    (err: NodeJS.ErrnoException) => {
      if (err.code !== 'ENOENT') throw err
      return undefined
    }
  )
  if (raw === undefined) return undefined
  const invalid = () => new Error('插件登记不完整，请恢复同一份配置备份后重试')
  let document
  try {
    document = parse(raw, { maxAliasCount: 100 })
  } catch {
    throw invalid()
  }
  if (
    !Array.isArray(document?.order) ||
    !document.data ||
    typeof document.data !== 'object' ||
    Array.isArray(document.data)
  )
    throw invalid()
  const keys = new Set(Object.keys(document.data))
  const ids = new Set<string>()
  const packages = new Set<string>()
  const result: InstalledReleasePlugin[] = []
  for (const row of document.order) {
    if (typeof row?.uid !== 'string' || row.type !== 'PluginRecord' || !keys.delete(row.uid))
      throw invalid()
    const info = document.data[row.uid]?.info
    if (!info || typeof info !== 'object' || Array.isArray(info)) throw invalid()
    if (info.source === undefined || info.source === '' || info.source === 'local') continue
    if (
      info.source !== 'installed' ||
      typeof info.package_name !== 'string' ||
      !validPackage.test(info.package_name) ||
      !validPlugin(info.plugin_name)
    )
      throw invalid()
    const packageName = canonicalPackage(info.package_name)
    if ((packageName === 'auto-mas-core') !== (info.plugin_name === 'auto_mas_core'))
      throw invalid()
    if (packageName === 'auto-mas-core') continue
    if (ids.has(info.plugin_name) || packages.has(packageName)) throw invalid()
    ids.add(info.plugin_name)
    packages.add(packageName)
    if (info.code_drift === 'package_removed') {
      missing?.set(info.plugin_name, packageName)
      continue
    }
    if (!validVersion(info.version)) throw invalid()
    const types = info.config_types
    const names = types && typeof types === 'object' ? Object.values(types) : []
    result.push({
      pluginName: info.plugin_name,
      packageName,
      version: info.version.trim(),
      enabled: info.enabled === true,
      displayNameI18n: info.display_name_i18n,
      configTypes: names.filter((name): name is string => typeof name === 'string' && !!name),
      gameType: typeof types?.game === 'string' ? types.game : undefined,
      requiresDist: Array.isArray(info.requires_dist)
        ? info.requires_dist.filter((item: unknown) => typeof item === 'string')
        : [],
    })
  }
  if (keys.size) throw invalid()
  return result
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

const LEGACY_HANDOFF_ARTIFACTS = new Set([
  'site-packages.previous',
  'site-packages.failed',
  'site-packages.pending',
  'installation.tmp',
])
const LEGACY_INSTALL_STATES = new Set(['waiting_restart', 'applying', 'failed', 'succeeded'])

export class LegacyHandoffError extends Error {
  readonly code = 'LEGACY_INSTALLATION_INCOMPLETE'
}

// 与 Python check_legacy_installation 同口径：拒绝把未完成的旧交接现场盲迁进受管环境。
async function assertNoLegacyHandoff(root: string, signal?: AbortSignal): Promise<void> {
  let entries: string[]
  try {
    entries = await readdir(root)
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === 'ENOENT') return
    throw new LegacyHandoffError(`无法检查旧版插件目录 ${root}：${String(err)}`, { cause: err })
  }
  // 断电可能发生在目录换入与进度落盘之间，不能仅凭终态记录忽略备份。
  for (const name of entries) {
    if (LEGACY_HANDOFF_ARTIFACTS.has(name) || name.startsWith('.publish-')) {
      throw new LegacyHandoffError(
        `旧版插件安装仍有交接文件 ${join(root, name)}，请先核对并恢复旧环境`
      )
    }
  }
  if (!entries.includes('installation.json')) return
  const record = join(root, 'installation.json')
  let state: unknown
  try {
    const parsed = JSON.parse(await readFile(record, { encoding: 'utf8', signal })) as {
      progress?: { state?: unknown } | null
    }
    state = parsed?.progress?.state
    if (typeof state !== 'string' || !LEGACY_INSTALL_STATES.has(state)) {
      throw new Error(`未知安装状态 ${JSON.stringify(state)}`)
    }
  } catch (err) {
    signal?.throwIfAborted()
    throw new LegacyHandoffError(`旧版插件安装记录 ${record} 损坏或不可读：${String(err)}`, {
      cause: err,
    })
  }
  if (state === 'waiting_restart' || state === 'applying') {
    throw new LegacyHandoffError(
      `旧版插件安装未完成（${state}），请先用旧版完成安装或恢复：${record}`
    )
  }
}

// 只读发行元数据，禁止在待检查的环境中执行代码。换入失败时登记可能仍是旧版本。
export async function installedSnapshot(
  site: string,
  dataRoot: string,
  retained: readonly InstalledReleasePlugin[],
  signal?: AbortSignal
) {
  const plugins = new Map(retained.map(item => [item.packageName, item]))
  const packages = new Map<string, string>()
  const managed = join(
    site,
    process.platform === 'win32' ? '../..' : '../../..',
    'auto-mas-managed-plugins.marker'
  )
  const missing = (err: NodeJS.ErrnoException) => {
    if (err.code !== 'ENOENT') throw err
    return undefined
  }
  const paths = [site]
  if ((await readFile(managed).catch(missing)) === undefined) {
    await assertNoLegacyHandoff(join(dataRoot, 'plugins/pypi'), signal)
    paths.unshift(join(dataRoot, 'plugins/pypi/site-packages'))
  }
  for (const path of paths) {
    const entries = await readdir(path, { withFileTypes: true }).catch(missing)
    const metadata = await Promise.all(
      (entries ?? [])
        .filter(entry => entry.isDirectory() && entry.name.endsWith('.dist-info'))
        .map(entry => readFile(join(path, entry.name, 'METADATA'), { encoding: 'utf8', signal }))
    )
    for (const raw of metadata) {
      const header = raw.split(/\r?\n\r?\n/, 1)[0].replace(/\r?\n[ \t]+/g, ' ')
      const name = header.match(/^Name:[ \t]*(.+)$/im)?.[1]?.trim()
      const version = header.match(/^Version:[ \t]*(.+)$/im)?.[1]?.trim()
      if (!name || !validPackage.test(name) || !validVersion(version))
        throw new Error('无法核对现役环境的发行包元数据')
      const packageName = canonicalPackage(name)
      if (packageName === 'auto-mas-core' || packages.has(packageName)) continue
      packages.set(packageName, version)
      const old = plugins.get(packageName)
      const tags = header.match(/^Keywords:[ \t]*(.+)$/im)?.[1]?.split(/[,\s]+/) ?? []
      const ids = tags.filter(t => t.startsWith('auto-mas-id:'))
      if (!old && !tags.includes('auto-mas-plugin')) continue
      const pluginName = ids.length === 1 ? ids[0].slice('auto-mas-id:'.length) : old?.pluginName
      if (!validPlugin(pluginName) || (old && old.pluginName !== pluginName))
        throw new Error('发行包与插件登记身份不一致')
      const requiresDist = Array.from(header.matchAll(/^Requires-Dist:[ \t]*(.+)$/gim), m =>
        m[1].trim()
      )
      plugins.set(packageName, { ...old, packageName, pluginName, version, requiresDist })
    }
  }
  const installed = [...plugins.values()]
  if (new Set(installed.map(p => p.pluginName)).size !== installed.length)
    throw new Error('多个发行包使用同一插件标识')
  return { installed, packages: Object.fromEntries(packages) }
}

// 只读取宿主集合索引，不加载插件。损坏的索引不能显示为零影响。
export function retainedImpact(
  dataRoot: string,
  retained: readonly InstalledReleasePlugin[],
  catalog: readonly { pluginName: string; configTypes?: string[] }[]
) {
  const owners = new Map<string, string>()
  const games = new Map<string, string>()
  for (const entry of catalog)
    for (const kind of entry.configTypes ?? []) owners.set(kind, entry.pluginName)
  for (const plugin of retained) {
    if (plugin.gameType) {
      if (!games.has(plugin.gameType)) games.set(plugin.gameType, plugin.pluginName)
      continue
    }
    for (const kind of plugin.configTypes ?? [])
      if (!owners.has(kind)) owners.set(kind, plugin.pluginName)
  }
  // 与 Python game_config_owners 一致，已登记类型优先于旧版游戏映射。
  for (const [kind, name] of Object.entries({
    MuMuGame: 'mumu_adapter',
    LDPlayerGame: 'ldplayer_adapter',
    ModAvdGame: 'mod_avd_adapter',
    GeneralGame: 'general_emulator_adapter',
    WinProcessGame: 'win_process_adapter',
  }))
    if (!games.has(kind)) games.set(kind, name)
  let unknownGame = false
  const counts = new Map<
    string,
    { scripts: number; plans: number; games: number; tools?: number }
  >()
  for (const [bucket, legacy] of [
    ['scripts', 'ScriptConfig.json'],
    ['plans', 'PlanConfig.json'],
    ['games', undefined],
    ['tools', undefined],
  ] as const) {
    const doc = readBackendDocumentStrict(
      dataRoot,
      bucket === 'tools' ? 'plugin_tools.yaml' : bucket + '.yaml',
      legacy
    )
    if (doc === undefined) continue
    if (!isRecord(doc) || !Array.isArray(doc.order) || !isRecord(doc.data))
      throw new Error('配置集合索引无效')
    for (const item of doc.order) {
      if (
        !isRecord(item) ||
        typeof item.type !== 'string' ||
        typeof item.uid !== 'string' ||
        !isRecord(doc.data[item.uid])
      )
        throw new Error('配置集合缺少登记项或正文')
      const owner = (bucket === 'games' ? games : owners).get(item.type)
      if (!owner) {
        if (bucket === 'games') unknownGame = true
        continue
      }
      const count = counts.get(owner) ?? { scripts: 0, plans: 0, games: 0 }
      count[bucket] = (count[bucket] ?? 0) + 1
      counts.set(owner, count)
    }
  }
  return { counts, unknownGame }
}
