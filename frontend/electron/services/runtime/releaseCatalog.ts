import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import {
  validPackage as packageName,
  validVersion,
  versionFloor,
  validPlugin,
  retainedImpact,
  type InstalledReleasePlugin,
} from './releaseRegistry'
import { compareVersions } from '../updateVersion'
import type { RuntimeSolverInput } from './client'
import { canonicalPackage, REQUIREMENT_PACKAGE, type ConflictPlugin } from './pluginConflictReport'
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
  signal: AbortSignal
): Promise<Record<string, unknown>> {
  let content: string
  let local = false
  const timeout = AbortSignal.timeout(10000)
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
    } catch {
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

// 启动与在线快照都按发行源中的确切版本检查文件撤包状态。
export async function checkReleaseYanks(
  pins: readonly { packageName: string; version: string }[],
  signal: AbortSignal
): Promise<Record<string, unknown>> {
  const excludedVersions: Record<string, string[]> = Object.create(null)
  const unique = new Map(
    pins.map(({ packageName, version }) => [
      canonicalPackage(packageName) + '==' + version,
      { packageName, version },
    ])
  )
  const packages = await Promise.all(
    [...unique.values()].map(async pin => {
      const name = canonicalPackage(pin.packageName)
      if (!packageName.test(name) || !validVersion(pin.version))
        return { ...pin, status: 'incomplete', reason: 'invalid_input' }
      const timeout = AbortSignal.timeout(10000)
      try {
        const response = await fetch(
          'https://pypi.org/pypi/' + name + '/' + encodeURIComponent(pin.version) + '/json',
          {
            signal: AbortSignal.any([signal, timeout]),
            redirect: 'error',
          }
        )
        if (!response.ok)
          return {
            ...pin,
            status: 'incomplete',
            reason: response.status === 404 ? 'not_found' : 'http_error',
            httpStatus: response.status,
          }
        const { urls, info } = ((await response.json()) ?? {}) as {
          urls: { yanked: boolean }[]
          info: { name: string; version: string }
        }
        if (
          typeof info?.name !== 'string' ||
          canonicalPackage(info.name) !== name ||
          info.version !== pin.version ||
          !Array.isArray(urls) ||
          !urls.length ||
          urls.some(file => typeof file?.yanked !== 'boolean')
        )
          return { ...pin, status: 'incomplete', reason: 'invalid_response' }
        const yanked = urls.every(file => file.yanked)
        if (yanked) (excludedVersions[name] ??= []).push(pin.version)
        return { ...pin, status: yanked ? 'yanked' : 'ok' }
      } catch (error) {
        signal.throwIfAborted()
        const reason =
          timeout.aborted || (error instanceof Error && error.name === 'TimeoutError')
            ? 'timeout'
            : error instanceof SyntaxError
              ? 'invalid_response'
              : 'connection_error'
        return { ...pin, status: 'incomplete', reason }
      }
    })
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
