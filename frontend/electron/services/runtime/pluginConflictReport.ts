import { solveDiagnostics, type SolveDiagnostics } from './solveDiagnostics'
import type { RuntimeResultEvent } from './protocol'

export interface StartupRetry {
  allowedCascade?: string[]
  operationId: string
  uninstalls: string[]
  restoreBackupId?: string
}

export interface ConflictPlugin {
  protected?: boolean
  action?: string
  enabled?: boolean
  pluginName: string
  packageName: string
  displayName: string
  displayNameI18n?: Record<string, string>
  descriptionI18n?: Record<string, string>
  tagsI18n?: Record<string, readonly string[]>
  installedVersion: string | null
  effectiveSpecifier: string | null
  requiresDist: readonly string[]
  dependents: readonly string[]
  /** 未提供配置快照时保留未知状态。 */
  affectedData: { scripts: number; plans: number; games: number; tools?: number } | null
}

export interface PluginConflictRow {
  pluginName?: string
  packageName: string
  displayName?: string
  installedVersion?: string | null
  proposedVersion?: string
  revokedVersions?: readonly string[]
  requirements: readonly string[]
  dependents: readonly string[]
  dependencyPaths?: readonly (readonly string[])[]
  affectedData?: ConflictPlugin['affectedData']
  reason?: 'missing_version' | 'uninstall_still_referenced' | 'required_by_release'
  message?: string
}

export interface ReleaseQueryIssue {
  reason:
    | 'timeout'
    | 'not_found'
    | 'http_error'
    | 'connection_error'
    | 'invalid_manifest'
    | 'target_mismatch'
    | 'invalid_input'
    | 'invalid_registry'
    | 'invalid_response'
  packageName?: string
  version?: string
  httpStatus?: number
}

export interface PluginConflictReport {
  queryIssues?: readonly ReleaseQueryIssue[]
  diagnostics?: SolveDiagnostics
  operationId?: string
  /** 目录换入尚未确认，只允许续做原方案。 */
  retryOnly?: boolean
  choices?: readonly ConflictPlugin[]
  confirmedUninstalls?: readonly string[]
  backup?: { id: string; completedAt: string }
  dataRestored?: boolean
  lastSuccessfulStage?: string
  initialFailure?: { stage: string; code: string }
  recovery?:
    | 'not_needed'
    | 'restored_previous'
    | 'retained_new_sdk_restored_data'
    | 'retained_current'
    | 'repair_required'
  startupOutcome?:
    | 'unsolvable'
    | 'query_incomplete'
    | 'prepare_failed'
    | 'swap_failed'
    | 'startup_failed'
  outcome: 'unsolvable' | 'query_incomplete' | 'uninstall_blocked' | 'failed'
  stage: string
  code?: string
  retryable: boolean
  message: string
  conflicts: PluginConflictRow[]
}

export interface PluginPreviewTarget {
  pluginName: string
  packageName: string
  version: string
}

export interface LifecycleResult {
  name: string
  action: string
  status: string
  unloadHook?: string | null
  version?: string | null
  enabled?: boolean
}

export interface LifecyclePlan {
  blockers?: { plugin: string; reason: string }[]
  running?: Record<string, { package: string; version: string; uid: string }>
  disabled?: string[]
  operationId: string
  instanceId: string
  lock: string
  targets: Record<string, string>
  digest: string
  enabled: Record<string, boolean>
  items: {
    name: string
    version?: string | null
    mounted: boolean
    action: 'install' | 'restore' | 'reload' | 'cascade' | 'unload'
    uid: string | null
    cleanup: { type: string; uid: string; digest: string }[]
  }[]
}

export interface PluginBatchSelection {
  allowedCascade?: readonly string[]
  installs: readonly (PluginPreviewTarget & { uid: string })[]
  uninstalls: readonly string[]
}

export interface PluginBatchProgress {
  /** Runtime 上报的真实百分比（0–100），总量未知时缺省。 */
  percent?: number
  current?: number
  total?: number
  /** Runtime 当前阶段，例如下载依赖、同步环境。 */
  stage?: string
  /** 正在下载的条目或测速源 key。 */
  item?: string
  bytesPerSecond?: number
}

export interface PluginBatchSnapshot {
  transfer?: { item: string; percent?: number }
  results?: LifecycleResult[]
  cleanupPending?: boolean
  cleanupErrors?: string[]
  operationId?: string
  selection?: PluginBatchSelection
  phase:
    | 'idle'
    | 'planning'
    | 'confirm'
    | 'applying'
    | 'handoff'
    | 'done'
    | 'rolled_back'
    | 'cancelled'
    | 'failed'
    | 'repair'
  message?: string
  progress?: PluginBatchProgress
  plan?: StartupPlan
  report?: PluginConflictReport
  taskCount?: number | null
  hasBackgroundWork?: boolean
  canEnterRepair?: boolean
}

export type OnlinePluginPreview =
  | { operationId: string; choices: readonly ConflictPlugin[]; report?: PluginConflictReport }
  | { operationId: string; choices: readonly []; availability: 'runtime_unsupported' }
  | {
      operationId: string
      choices: readonly ConflictPlugin[]
      appVersion?: string
      originAppVersion?: string | null
      lifecycle?: LifecyclePlan
      changes: {
        sourceCommit?: string
        lockSha256?: string
        explicitUninstalls?: readonly string[]
        uninstalls: readonly string[]
        resolved: { packageName: string; version: string; installedVersion?: string }[]
        removed?: { packageName: string; version: string }[]
      }
    }

export type StartupPlan = Extract<OnlinePluginPreview, { changes: unknown }>

export function canPreviewStartup(report: PluginConflictReport) {
  if (report.retryOnly) return false
  return (
    report.code === 'VERSION_REVOKED' ||
    (report.stage === 'verify-takeover' && report.retryable) ||
    report.outcome === 'unsolvable' ||
    report.outcome === 'query_incomplete' ||
    report.recovery === 'retained_current' ||
    report.recovery === 'retained_new_sdk_restored_data'
  )
}

export interface SolverInputUninstallConflict {
  reason?: string
  pluginName: string
  packageName: string
  dependents: readonly {
    pluginName: string
    requirement: string | null
    path: readonly string[]
  }[]
}

/** 在线和离线预检共用 T06 返回的卸载依赖证据。 */
export function uninstallConflictReport(
  operationId: string,
  uninstallConflicts: readonly SolverInputUninstallConflict[],
  plugins: readonly ConflictPlugin[]
): PluginConflictReport {
  const pluginsByName = new Map(plugins.map(plugin => [plugin.pluginName, plugin]))
  const displayName = (name: string) => pluginsByName.get(name)?.displayName ?? name

  return {
    operationId,
    outcome: 'uninstall_blocked',
    stage: 'candidate.input',
    retryable: false,
    message: uninstallConflicts.some(item => item.reason === 'required_by_release')
      ? '选中项含本次发行必装插件，请调整卸载项后重新预览'
      : '选中的卸载项仍被保留插件依赖，请调整卸载项后重新预览',
    conflicts: uninstallConflicts.map(conflict => {
      const plugin = pluginsByName.get(conflict.pluginName)
      const dependents = conflict.dependents.length
        ? conflict.dependents.map(dep => dep.pluginName)
        : (plugin?.dependents ?? []).filter(name => pluginsByName.get(name)?.action !== 'uninstall')
      return {
        pluginName: conflict.pluginName,
        packageName: conflict.packageName,
        displayName: plugin?.displayName,
        installedVersion: plugin?.installedVersion,
        message: conflict.reason === 'required_by_release' ? '本次发行必装插件' : undefined,
        requirements: [...new Set(conflict.dependents.flatMap(dep => dep.requirement || []))],
        dependents: [...new Set(dependents.map(displayName))],
        dependencyPaths: conflict.dependents.map(dep => dep.path.map(displayName)),
        affectedData: plugin?.affectedData,
        reason:
          conflict.reason === 'required_by_release'
            ? 'required_by_release'
            : 'uninstall_still_referenced',
      }
    }),
  }
}

export class PluginConflictError extends Error {
  constructor(
    readonly report: PluginConflictReport,
    readonly preview?: OnlinePluginPreview
  ) {
    super(
      report.conflicts
        .map(row => row.message)
        .filter(Boolean)
        .join('\n') || report.message
    )
  }
}

interface UpgradeConflict {
  plugin_name?: string
  distribution?: string
  required?: string
  proposed?: string
  message: string
}

/** 对接旧升级预检；保持原有消息，同时保留已有的结构化细节。 */
export function upgradeConflictReport(
  compatible: boolean | null,
  message?: string,
  conflicts: readonly UpgradeConflict[] = []
): PluginConflictReport {
  const unsolvable = compatible === false
  return {
    outcome: unsolvable ? 'unsolvable' : 'query_incomplete',
    stage: 'preparing',
    retryable: !unsolvable,
    message: message || (unsolvable ? '插件与目标版本不兼容' : '兼容性检查未完成，请重试'),
    conflicts: unsolvable
      ? conflicts.map(item => ({
          pluginName: item.plugin_name,
          packageName: item.distribution ?? '',
          proposedVersion: item.proposed,
          requirements: item.required ? [item.required] : [],
          dependents: item.plugin_name ? [item.plugin_name] : [],
          message: item.message,
        }))
      : [],
  }
}

export const canonicalPackage = (name: string) =>
  name
    .toLowerCase()
    .replace(/[-_.]+$/, '')
    .replace(/[-_.]+/g, '-')
const PACKAGE_TOKEN = /[a-zA-Z0-9][a-zA-Z0-9_.-]*/g
export const REQUIREMENT_PACKAGE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]*/
const NO_PACKAGE =
  /(?:there (?:is no version|are no versions) of|no versions? of) ([a-zA-Z0-9][a-zA-Z0-9_.-]*)|([a-zA-Z0-9][a-zA-Z0-9_.-]*) was not found in the package registry/gi

function confirmedOutput(evidence: unknown, operationId: string): string[] {
  if (!evidence || typeof evidence !== 'object') return []
  const record = evidence as Record<string, unknown>
  if (
    record.schemaVersion !== 1 ||
    record.operationId !== operationId ||
    record.outcome !== 'unsolvable' ||
    !Array.isArray(record.sourceAttempts) ||
    !record.sourceAttempts.length
  )
    return []
  // 缺版本和查询失败的尝试由 Runtime 标为未完成，只消费确认的诊断。
  const complete = record.sourceAttempts.filter(
    a =>
      a?.tool === 'uv' && a.status === 'unsolvable' && a.queryIncomplete === false && !a.httpStatus
  )
  return complete.map(attempt =>
    [attempt.stdout, attempt.stderr].filter(value => typeof value === 'string').join('\n')
  )
}

/** 原始 uv 输出只用于匹配包名；对用户展示的是本地条目与求解结果。 */
export function candidateConflictReport(
  result: RuntimeResultEvent,
  operationId: string,
  evidence?: unknown,
  plugins: readonly ConflictPlugin[] = [],
  hostRequirements: readonly string[] = [],
  excluded: readonly string[] = []
): PluginConflictReport | undefined {
  if (result.success || result.status === 'cancelled') return
  if (!['candidate.solve', 'candidate.prepare', 'candidate.verify'].includes(result.stage)) return
  if ('operationId' in result.details && result.details.operationId !== operationId) return
  const { outcome } = result.details
  const isSolveResult =
    result.stage === 'candidate.solve' && result.details.operationId === operationId
  const report = {
    operationId,
    code: result.code,
    stage: result.stage,
    message: result.message,
  }
  if (isSolveResult && outcome === 'query_incomplete') {
    const diagnostics = solveDiagnostics(evidence, operationId)
    return {
      ...report,
      outcome: 'query_incomplete',
      retryable: true,
      conflicts: [],
      ...(diagnostics && { diagnostics }),
    }
  }
  if (!isSolveResult || outcome !== 'unsolvable' || result.code !== 'DEPENDENCY_UNSOLVABLE') {
    return { ...report, outcome: 'failed', retryable: result.retryable, conflicts: [] }
  }

  const output = confirmedOutput(evidence, operationId)
  const mentioned = new Set(
    output.flatMap(text => text.match(PACKAGE_TOKEN) ?? []).map(canonicalPackage)
  )
  const missingBySource = output.map(
    text =>
      new Set(
        Array.from(text.matchAll(NO_PACKAGE), match => canonicalPackage(match[1] ?? match[2]))
      )
  )
  const missing = [...(missingBySource[0] ?? [])].filter(name =>
    missingBySource.every(names => names.has(name))
  )
  const pluginNames = new Map(plugins.map(plugin => [plugin.pluginName, plugin.displayName]))
  const pluginPackages = new Set(plugins.map(plugin => canonicalPackage(plugin.packageName)))
  const conflicts = plugins.flatMap((plugin): PluginConflictRow[] => {
    const name = canonicalPackage(plugin.packageName)
    if (!mentioned.has(name)) return []
    const requirements = new Set(plugin.effectiveSpecifier ? [plugin.effectiveSpecifier] : [])
    for (const requirement of plugin.requiresDist) {
      const dependency = requirement.match(REQUIREMENT_PACKAGE)?.[0]
      if (dependency && mentioned.has(canonicalPackage(dependency))) requirements.add(requirement)
    }
    return [
      {
        pluginName: plugin.pluginName,
        packageName: plugin.packageName,
        displayName: plugin.displayName,
        installedVersion: plugin.installedVersion,
        requirements: [...requirements],
        dependents: plugin.dependents.map(dependent => pluginNames.get(dependent) ?? dependent),
        affectedData: plugin.affectedData,
        reason: missing.includes(name) ? 'missing_version' : undefined,
      },
    ]
  })
  const references = new Map<
    string,
    { requirements: Set<string>; dependents: Map<string, string> }
  >()
  for (const plugin of plugins) {
    for (const requirement of plugin.requiresDist) {
      const dependency = requirement.match(REQUIREMENT_PACKAGE)?.[0]
      if (!dependency) continue
      const packageName = canonicalPackage(dependency)
      if (pluginPackages.has(packageName) || !mentioned.has(packageName)) continue
      const refs = references.get(packageName) ?? {
        requirements: new Set<string>(),
        dependents: new Map<string, string>(),
      }
      refs.requirements.add(requirement)
      refs.dependents.set(plugin.pluginName, plugin.displayName)
      references.set(packageName, refs)
    }
  }
  for (const requirement of hostRequirements) {
    const dependency = requirement.match(REQUIREMENT_PACKAGE)?.[0]
    if (!dependency) continue
    const refs = references.get(canonicalPackage(dependency))
    if (!refs) continue
    refs.requirements.add(requirement)
    refs.dependents.set('', 'AUTO-MAS')
  }
  const blocked = new Set(excluded.map(canonicalPackage).filter(pkg => mentioned.has(pkg)))
  for (const packageName of new Set([...missing, ...references.keys(), ...blocked])) {
    if (pluginPackages.has(packageName)) continue
    const refs = references.get(packageName)
    const absent = missing.includes(packageName)
    if (
      !absent &&
      !blocked.has(packageName) &&
      (!refs || refs.dependents.size < 2 || refs.requirements.size < 2)
    )
      continue
    conflicts.push({
      packageName,
      requirements: [...(refs?.requirements ?? [])],
      dependents: [...(refs?.dependents.values() ?? [])],
      reason: absent ? 'missing_version' : undefined,
    })
  }
  return {
    ...report,
    outcome,
    retryable: false,
    conflicts,
  }
}
