import { net } from 'electron'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import {
  validPackage as packageName,
  validVersion,
  sameVersion,
  versionFloor,
  validPlugin,
  retainedImpact,
  type InstalledReleasePlugin,
} from './releaseRegistry'
import { pypiSources, type PackageIndex, type PypiRuntime } from './pypiSource'
import { compareVersions } from '../updateVersion'
import type { RuntimeSolverInput } from './client'
import {
  canonicalPackage,
  REQUIREMENT_PACKAGE,
  type ConflictPlugin,
  type ReleaseQueryIssue,
} from './pluginConflictReport'
import type { SolverInputPreview } from './solverInputPreview'

const url = 'https://data.auto-mas.top/api/v1/files/auto-mas/Client/version-plugins/download'
const tag = /^v\d+\.\d+\.\d+(?:-beta\.\d+)?$/
type Entry = {
  pluginName: string
  packageName: string
  minVersion?: string | null
  configTypes?: string[]
}
interface Table {
  schema: number
  targetVersion: string | null
  pending: string[]
  presets: Entry[]
  adapters: Entry[]
  companions: Entry[]
  migrations: Record<string, string[]>
}
type Target = { appVersion: string; originAppVersion?: string }

// 数据站保存所有已发布节点。pending 尚未发布，不参与当前版本的求解。
export function sliceCatalog(table: Table, target: Target) {
  const { appVersion: end, originAppVersion: start } = target
  if (
    !tag.test(end) ||
    (start && (!tag.test(start) || compareVersions(start, end) > 0)) ||
    table?.schema !== 1 ||
    !Array.isArray(table.presets) ||
    !table.presets.length ||
    !Array.isArray(table.adapters) ||
    !Array.isArray(table.companions) ||
    !Array.isArray(table.pending) ||
    !table.migrations ||
    Array.isArray(table.migrations) ||
    typeof table.migrations !== 'object' ||
    (table.targetVersion !== null &&
      (!tag.test(table.targetVersion) || compareVersions(table.targetVersion, end) < 0))
  )
    throw new Error('invalid_manifest')
  const ids = new Set<string>()
  const names = new Set<string>()
  const types = new Set<string>()
  for (const item of [...table.presets, ...table.adapters, ...table.companions]) {
    if (
      !validPlugin(item.pluginName) ||
      typeof item.packageName !== 'string' ||
      !packageName.test(item.packageName) ||
      ids.has(item.pluginName) ||
      names.has(canonicalPackage(item.packageName)) ||
      (item.minVersion != null && !validVersion(item.minVersion)) ||
      (item.configTypes !== undefined && !Array.isArray(item.configTypes))
    )
      throw new Error('invalid_manifest')
    ids.add(item.pluginName)
    names.add(canonicalPackage(item.packageName))
    for (const type of item.configTypes ?? []) {
      if (typeof type !== 'string' || table.presets.includes(item) || types.has(type))
        throw new Error('invalid_manifest')
      types.add(type)
    }
  }
  const valid = (list: string[]) =>
    Array.isArray(list) && new Set(list).size === list.length && list.every(id => ids.has(id))
  if (!valid(table.pending)) throw new Error('invalid_manifest')
  const migrations: Record<string, string[]> = {}
  for (const [version, list] of Object.entries(table.migrations).sort(([a], [b]) =>
    compareVersions(a, b)
  )) {
    if (!tag.test(version) || !valid(list)) throw new Error('invalid_manifest')
    if (start && compareVersions(start, version) < 0 && compareVersions(version, end) <= 0)
      migrations[version] = list
  }
  return {
    status: 'ok',
    targetVersion: end,
    originVersion: start ?? null,
    presets: table.presets,
    adapters: table.adapters,
    companions: table.companions,
    migrations,
    currentNode: table.migrations[end] ?? [],
  }
}

export async function fetchCatalog(
  root: string,
  target: Target,
  signal: AbortSignal,
  timeoutMs = 60_000
): Promise<Record<string, unknown>> {
  let content: string
  let local = false
  const timeout = AbortSignal.timeout(Math.min(60_000, Math.ceil(timeoutMs)))
  let httpStatus: number | undefined
  try {
    const result = await fetch(url, {
      signal: AbortSignal.any([signal, timeout]),
    })
    if (!result.ok) {
      if (result.status < 500)
        return {
          status: 'incomplete',
          reason: result.status === 404 ? 'not_found' : 'http_error',
          httpStatus: result.status,
        }
      httpStatus = result.status
      throw new Error('unavailable')
    }
    content = await result.text()
  } catch {
    signal.throwIfAborted()
    // 旧版本内置表不能覆盖尚未安装的更高版本。
    try {
      local = true
      // 同版暖启动不会预读随包文件，实际使用备用表时仍应核对发行摘要。
      const name = 'resources/preset/version-plugins.json'
      const [data, manifest] = await Promise.all([
        readFile(join(root, name)),
        readFile(join(root, 'resources/preset/release.json'), 'utf8'),
      ])
      const release = JSON.parse(manifest)
      if (
        release.appVersion !== target.appVersion ||
        release.sha256?.[name] !== createHash('sha256').update(data).digest('hex')
      )
        return { status: 'incomplete', reason: 'invalid_manifest' }
      content = data.toString('utf8')
    } catch (error) {
      if (error instanceof SyntaxError) return { status: 'incomplete', reason: 'invalid_manifest' }
      if (httpStatus) return { status: 'incomplete', reason: 'http_error', httpStatus }
      return { status: 'incomplete', reason: timeout.aborted ? 'timeout' : 'connection_error' }
    }
  }
  try {
    const table = JSON.parse(content)
    if (
      local &&
      (table.targetVersion !== target.appVersion ||
        table.pending?.length ||
        Object.keys(table.migrations).some(node => compareVersions(node, target.appVersion) > 0))
    )
      return { status: 'incomplete', reason: 'target_mismatch' }
    return sliceCatalog(table, target)
  } catch {
    return { status: 'incomplete', reason: 'invalid_manifest' }
  }
}

// 启动和修复共用只读插件条目。缺少求解目标时只展示现状，不要求先取得目标锁。
export function localPluginEntries(
  retained: readonly InstalledReleasePlugin[],
  dataRoot?: string,
  catalog?: ReturnType<typeof sliceCatalog>,
  includePresets = false,
  uninstalls = new Set<string>(),
  constraints: readonly string[] = [],
  minimums?: Record<string, string>
) {
  const required = new Set(Object.values(catalog?.migrations ?? {}).flat())
  if (catalog && includePresets)
    for (const preset of catalog.presets) required.add(preset.pluginName)
  const available = catalog ? [...catalog.presets, ...catalog.adapters, ...catalog.companions] : []
  const installed = new Map(retained.map(p => [p.pluginName, p]))
  const entries = new Map(available.map(p => [p.pluginName, p]))
  for (const plugin of retained) {
    const item = entries.get(plugin.pluginName)
    if (
      (item && canonicalPackage(item.packageName) !== plugin.packageName) ||
      available.some(
        p =>
          canonicalPackage(p.packageName) === plugin.packageName &&
          p.pluginName !== plugin.pluginName
      )
    )
      throw new Error('保留的插件登记与目标发行清单不匹配，请核对备份')
    if (!item) entries.set(plugin.pluginName, plugin)
  }
  let impact: ReturnType<typeof retainedImpact> | undefined
  if (dataRoot) impact = retainedImpact(dataRoot, retained, available)
  if (dataRoot)
    for (const [name, counts] of impact?.counts ?? []) {
      if (counts.scripts || counts.plans || counts.games || counts.tools) required.add(name)
    }
  // 登记中的依赖用于展示，实际能否卸载由本轮目标锁裁定。
  const dependents = new Map<string, Set<string>>()
  for (const plugin of retained) {
    for (const spec of plugin.requiresDist) {
      const requirement = spec.trim().match(REQUIREMENT_PACKAGE)?.[0]
      if (!requirement) continue
      const name = canonicalPackage(requirement)
      if (name === plugin.packageName) continue
      const users = dependents.get(name) ?? new Set<string>()
      users.add(plugin.pluginName)
      dependents.set(name, users)
    }
  }
  const hostFloors = new Map<string, string[]>()
  for (const constraint of constraints) {
    const match = constraint.match(/^([a-z0-9._-]+)\s*>=\s*(\S+)$/i)
    if (!match || !validVersion(match[2])) continue
    const name = canonicalPackage(match[1])
    hostFloors.set(name, [...(hostFloors.get(name) ?? []), match[2]])
  }
  const plugins: ConflictPlugin[] = []
  for (const item of entries.values()) {
    const old = installed.get(item.pluginName)
    if (!old && !required.has(item.pluginName)) continue
    const packageName = canonicalPackage(item.packageName)
    const floor = versionFloor([
      old?.version,
      item.minVersion,
      minimums && Object.hasOwn(minimums, item.pluginName) ? minimums[item.pluginName] : undefined,
      ...(hostFloors.get(packageName) ?? []),
    ])
    // 类型不明时无法证明无引用，禁止临时移出，其他保留或升级仍可继续。
    const unknown = !!old && impact?.unknownGame && !old.gameType
    if (unknown) required.add(item.pluginName)
    const remove = !!old && uninstalls.has(item.pluginName)
    plugins.push({
      pluginName: item.pluginName,
      packageName,
      displayName: old?.displayNameI18n?.zh_CN || item.pluginName,
      displayNameI18n: old?.displayNameI18n,
      enabled: old?.enabled ?? false,
      protected: required.has(item.pluginName),
      action: remove ? 'uninstall' : old ? 'keep' : 'install',
      installedVersion: old?.version ?? null,
      effectiveSpecifier: remove ? null : packageName + floor,
      requiresDist: old?.requiresDist ?? [],
      dependents: [...(dependents.get(canonicalPackage(item.packageName)) ?? [])].sort(),
      affectedData: unknown
        ? null
        : (impact?.counts.get(item.pluginName) ??
          (old && !impact ? null : { scripts: 0, plans: 0, games: 0 })),
    })
  }
  return { plugins, required, available }
}

export function releasePreview(
  input: Pick<RuntimeSolverInput, 'target' | 'hostConstraints' | 'hostDependencies' | 'sources'>,
  request: Readonly<Record<string, unknown>>,
  retained: readonly InstalledReleasePlugin[] = [],
  dataRoot?: string,
  minimums?: Record<string, string>
): SolverInputPreview {
  const { plugins, required, available } = localPluginEntries(
    retained,
    dataRoot,
    request.catalog as ReturnType<typeof sliceCatalog>,
    request.includePresets !== false,
    new Set(request.confirmedUninstalls as string[] | undefined),
    input.hostConstraints,
    minimums
  )
  const keep = plugins.filter(p => p.action !== 'uninstall')
  const uninstallConflicts = plugins
    .filter(p => p.action === 'uninstall' && required.has(p.pluginName))
    .map(p => ({
      reason: 'required_by_release',
      pluginName: p.pluginName,
      packageName: p.packageName,
      dependents: [],
    }))
  return {
    status: 'ok',
    readyToSolve: !uninstallConflicts.length,
    plugins,
    uninstallConflicts,
    installedPackages: Object.fromEntries(retained.map(p => [p.packageName, p.version])),
    solverInput: {
      schemaVersion: 1,
      operationId: String(request.operationId),
      target: input.target,
      hostConstraints: input.hostConstraints,
      hostDependencies: input.hostDependencies,
      sources: input.sources,
      requirements: keep.map(p => p.effectiveSpecifier ?? p.packageName).sort(),
      allowSdkRanges: true,
      sdkPinnedPackages: keep
        .filter(p => available.some(item => item.pluginName === p.pluginName))
        .map(p => p.packageName)
        .sort(),
      excludedVersions: request.excludedVersions as Record<string, string[]>,
    },
  }
}

const YANK_SOURCE_TIMEOUT_MS = 3_000
const YANK_TOTAL_TIMEOUT_MS = 10_000

const HTML_COMMENT = /<!--[\s\S]*?-->/g
const SIMPLE_LINK = /<a(?=[\s/])((?:"[^"]*"|'[^']*'|[^>"'])*)>/gi
const HTML_ATTR = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g

function parseSimpleDist(filename: string): { packageName: string; version: string } | undefined {
  let dist: string
  let version: string
  if (filename.endsWith('.whl')) {
    const parts = filename.slice(0, -4).split('-')
    if (parts.length !== 5 && (parts.length !== 6 || !/^\d/.test(parts[2]))) return
    dist = parts[0]
    version = parts[1]
  } else {
    const source = /^(.+)-([^-]+)\.(?:tar\.gz|zip)$/.exec(filename)
    if (!source) return
    dist = source[1]
    version = source[2]
  }
  if (packageName.test(dist) && validVersion(version))
    return { packageName: canonicalPackage(dist), version }
}

function parseSimpleLinks(
  html: string,
  expectedPackage: string
): { version: string; yanked: boolean }[] {
  const files: { version: string; yanked: boolean }[] = []
  const cleaned = html.replace(HTML_COMMENT, '')
  for (const link of cleaned.matchAll(SIMPLE_LINK)) {
    let href: string | undefined
    let yanked = false
    for (const attr of link[1].matchAll(HTML_ATTR)) {
      const attrName = attr[1].toLowerCase()
      if (attrName === 'href') href = attr[2] ?? attr[3] ?? attr[4]
      else if (attrName === 'data-yanked') yanked = true
    }
    if (!href) continue
    const path = href.split(/[?#]/, 1)[0]
    const segment = path.slice(path.lastIndexOf('/') + 1)
    let filename = segment
    try {
      filename = decodeURIComponent(segment)
    } catch {
      // 保留原始文件名段，交给发行文件名解析决定是否忽略。
    }
    const parsed = parseSimpleDist(filename)
    if (!parsed || parsed.packageName !== expectedPackage) continue
    files.push({ version: parsed.version, yanked })
  }
  return files
}

type SimpleResult =
  | { files: ReturnType<typeof parseSimpleLinks> }
  | { reason: ReleaseQueryIssue['reason']; httpStatus?: number }

async function readSimple(
  source: PackageIndex,
  name: string,
  signal: AbortSignal,
  budget: number
): Promise<SimpleResult> {
  // 默认随系统代理请求，保留显式开启的 Node 环境变量代理。
  const request = process.env.NODE_USE_ENV_PROXY === '1' ? fetch : net.fetch
  const controller = new AbortController()
  const requestSignal = AbortSignal.any([signal, controller.signal])
  async function fetchIndex(): Promise<SimpleResult> {
    const response = await request(source.simpleUrl + name + '/', {
      headers: { Accept: 'application/vnd.pypi.simple.v1+html, text/html;q=0.9' },
      credentials: 'omit',
      cache: 'no-store',
      signal: requestSignal,
    })
    if (response.status !== 200) {
      await response.body?.cancel()
      return {
        reason: response.status === 404 ? 'not_found' : 'http_error',
        httpStatus: response.status,
      }
    }
    const files = parseSimpleLinks(await response.text(), name)
    return files.length ? { files } : { reason: 'invalid_response' }
  }

  // 网络栈可能在读取响应体时延迟处理 abort，不能让它延长单源预算。
  const timer = setTimeout(() => controller.abort(), budget)
  const aborted = new Promise<SimpleResult>(resolve => {
    requestSignal.addEventListener('abort', () => resolve({ reason: 'timeout' }), { once: true })
  })
  try {
    return await Promise.race([fetchIndex(), aborted])
  } catch (error) {
    return {
      reason:
        error instanceof Error && error.name === 'TimeoutError' ? 'timeout' : 'connection_error',
    }
  } finally {
    clearTimeout(timer)
  }
}

/** 仅在同一个启动检查点内复用已确认的版本。换入、回退和新一轮复查都要重新查询。 */
export interface ReleaseQueryRetry {
  confirmed: Map<string, 'ok' | 'yanked'>
  timeoutMs?: number
}

export const temporaryHttp = (status?: number) =>
  status !== undefined && [408, 429, 500, 502, 503, 504].includes(status)

export function isTemporaryQueryIssue(issue: ReleaseQueryIssue) {
  return (
    issue.reason === 'timeout' ||
    issue.reason === 'connection_error' ||
    (issue.reason === 'http_error' && temporaryHttp(issue.httpStatus))
  )
}

// 一轮只访问一个源，同源不同包并发。只为尚未查清的版本切源。
export async function checkReleaseYanks(
  pins: readonly { packageName: string; version: string }[],
  signal: AbortSignal,
  runtime?: PypiRuntime,
  retry?: ReleaseQueryRetry
): Promise<Record<string, unknown>> {
  type Pin = { packageName: string; version: string }
  type Outcome = Pin &
    ({ status: 'ok' | 'yanked'; source?: string } | ({ status: 'incomplete' } & ReleaseQueryIssue))
  const retryDeadline = performance.now() + (retry?.timeoutMs ?? Infinity)
  const unique = new Map<string, Pin>()
  const groups = new Map<string, Pin[]>()
  const outcomes = new Map<Pin, Outcome>()
  // 只要还有一个源可能恢复，就保留该版本的临时失败，直到任一源查清它。
  function incomplete(pin: Pin, reason: ReleaseQueryIssue['reason'], httpStatus?: number) {
    const previous = outcomes.get(pin)
    if (previous?.status === 'incomplete' && isTemporaryQueryIssue(previous)) return
    outcomes.set(pin, { ...pin, status: 'incomplete', reason, httpStatus })
  }
  const excludedVersions: Record<string, string[]> = Object.create(null)
  for (const pin of pins) {
    const name = canonicalPackage(pin.packageName)
    const key = name + '==' + pin.version
    if (unique.has(key)) continue
    unique.set(key, pin)
    if (!packageName.test(name) || !validVersion(pin.version)) {
      outcomes.set(pin, { ...pin, status: 'incomplete', reason: 'invalid_input' })
      continue
    }
    const confirmed = retry?.confirmed.get(key)
    if (confirmed) {
      if (confirmed === 'yanked') (excludedVersions[name] ??= []).push(pin.version)
      outcomes.set(pin, { ...pin, status: confirmed })
      continue
    }
    const group = groups.get(name) ?? []
    group.push(pin)
    groups.set(name, group)
  }
  signal.throwIfAborted()
  // 常规查询有独立的网络预算。启动重试还要从剩余窗口里扣除选源耗时。
  const sources = groups.size
    ? (
        await pypiSources(runtime, {
          deadline: retryDeadline,
          checkpoint: retry?.confirmed,
          signal,
        })
      ).metadataOrder
    : []
  const deadline = Math.min(retryDeadline, performance.now() + YANK_TOTAL_TIMEOUT_MS)
  for (const [index, source] of sources.entries()) {
    signal.throwIfAborted()
    if (!groups.size) break
    // 沿用受管启动的逐源查询，只在同一源内并行查包，为后续源保留时间。
    const budget = Math.min(
      YANK_SOURCE_TIMEOUT_MS,
      Math.floor((deadline - performance.now()) / (sources.length - index))
    )
    if (budget <= 0) break
    await Promise.all(
      [...groups].map(async ([name, group]) => {
        const result = await readSimple(source, name, signal, budget)
        signal.throwIfAborted()
        if ('reason' in result) {
          for (const pin of group) incomplete(pin, result.reason, result.httpStatus)
          return
        }
        const remaining: Pin[] = []
        for (const pin of group) {
          const matches = result.files.filter(file => sameVersion(file.version, pin.version))
          if (!matches.length) {
            remaining.push(pin)
            incomplete(pin, 'not_found')
            continue
          }
          const yanked = matches.every(file => file.yanked)
          if (yanked) (excludedVersions[name] ??= []).push(pin.version)
          const status = yanked ? 'yanked' : 'ok'
          retry?.confirmed.set(name + '==' + pin.version, status)
          outcomes.set(pin, { ...pin, status, source: source.key })
        }
        if (remaining.length) groups.set(name, remaining)
        else groups.delete(name)
      })
    )
  }
  signal.throwIfAborted()
  const packages = [...unique.values()].map(
    pin =>
      outcomes.get(pin) ?? {
        ...pin,
        status: 'incomplete',
        reason: sources.length ? 'timeout' : 'no_source',
      }
  )
  return {
    packages,
    excludedVersions,
    status: packages.some(p => p.status === 'incomplete')
      ? 'incomplete'
      : Object.keys(excludedVersions).length
        ? 'yanked'
        : 'ok',
  }
}
