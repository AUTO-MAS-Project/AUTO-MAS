import { readSolveDiagnostics } from './runtime/solveDiagnostics'
import { lstat, readFile } from 'node:fs/promises'
import { isProtocol, operationPattern } from './startupOperation'
import { activeManifest } from './operationHandoffService'
import type { RuntimeRunResult } from './runtime/client'
import type { RuntimeRemediation } from './runtime/protocol'
import {
  canonicalPackage,
  canPreviewStartup,
  candidateConflictReport,
  type PluginConflictReport,
  type PluginConflictRow,
} from './runtime/pluginConflictReport'

/** 只向渲染层提供本轮失败及可选插件，原始记录与证据路径留在主进程。 */
export async function readStartupConflictReport(appRoot: string) {
  const file = activeManifest(appRoot)
  let manifest: Record<string, unknown>
  try {
    const stats = await lstat(file)
    if (!stats.isFile() || stats.size > 4 * 1024 * 1024) return
    manifest = JSON.parse(await readFile(file, 'utf8'))
  } catch {
    // 旧版或首次启动可以没有操作记录，继续显示启动流程原有的失败原因。
    return
  }
  if (
    !isProtocol(manifest) ||
    manifest.status !== 'needs_repair' ||
    typeof manifest.operationId !== 'string' ||
    !operationPattern.test(manifest.operationId)
  )
    return

  const evidence = manifest.failureEvidence as Record<string, unknown> | null
  if (!evidence || typeof evidence.failedStage !== 'string' || typeof evidence.code !== 'string')
    return
  const { outcome } = evidence
  if (
    outcome !== 'unsolvable' &&
    outcome !== 'query_incomplete' &&
    outcome !== 'prepare_failed' &&
    outcome !== 'swap_failed' &&
    outcome !== 'startup_failed'
  )
    return

  const rows = new Map<string, PluginConflictRow>()
  if (outcome === 'unsolvable' || outcome === 'startup_failed') {
    if (Array.isArray(evidence.missingPackages)) {
      for (const item of evidence.missingPackages) {
        if (typeof item?.packageName !== 'string') continue
        rows.set(canonicalPackage(item.packageName), {
          packageName: item.packageName,
          pluginName: typeof item.pluginId === 'string' ? item.pluginId : undefined,
          installedVersion:
            typeof item.installedVersion === 'string' ? item.installedVersion : undefined,
          requirements: typeof item.requiredSdk === 'string' ? [item.requiredSdk] : [],
          dependents: [],
          reason: 'missing_version',
        })
      }
    }
    if (Array.isArray(evidence.conflicts)) {
      for (const item of evidence.conflicts) {
        if (typeof item?.packageName !== 'string') continue
        const row: PluginConflictRow = rows.get(canonicalPackage(item.packageName)) ?? {
          packageName: item.packageName,
          requirements: [],
          dependents: [],
        }
        // 老记录只有包名和原因，新记录还保留该轮求解时的依赖与数据用量。
        if (typeof item.pluginName === 'string') row.pluginName = item.pluginName
        if (typeof item.displayName === 'string') row.displayName = item.displayName
        if (typeof item.installedVersion === 'string') row.installedVersion = item.installedVersion
        if (typeof item.proposedVersion === 'string') row.proposedVersion = item.proposedVersion
        if (
          Array.isArray(item.requirements) &&
          item.requirements.every((v: unknown) => typeof v === 'string')
        ) {
          row.requirements = [...new Set<string>([...row.requirements, ...item.requirements])]
        }
        if (
          Array.isArray(item.dependents) &&
          item.dependents.every((v: unknown) => typeof v === 'string')
        ) {
          row.dependents = item.dependents
        }
        if (
          Array.isArray(item.dependencyPaths) &&
          item.dependencyPaths.every(
            (parts: unknown) =>
              Array.isArray(parts) && parts.every(part => typeof part === 'string')
          )
        ) {
          row.dependencyPaths = item.dependencyPaths
        }
        const data = item.affectedData
        if (
          data &&
          [data.scripts, data.plans, data.games].every(n => Number.isSafeInteger(n) && n >= 0)
        ) {
          row.affectedData = { scripts: data.scripts, plans: data.plans, games: data.games }
        }
        if (item.reason === 'missing_version') row.reason = 'missing_version'
        else if (typeof item.reason === 'string') row.message = item.reason
        if (typeof item.message === 'string') row.message = item.message
        rows.set(canonicalPackage(item.packageName), row)
      }
    }
  }

  if (Array.isArray(evidence.revokedPackages)) {
    for (const item of evidence.revokedPackages) {
      if (typeof item?.packageName !== 'string' || typeof item.version !== 'string') continue
      const name = canonicalPackage(item.packageName)
      const row = rows.get(name) ?? { packageName: name, requirements: [], dependents: [] }
      row.revokedVersions = [...new Set([...(row.revokedVersions ?? []), item.version])]
      rows.set(name, row)
    }
  }
  const recovery = evidence.recoveryResult
  const initial = evidence.initialFailure as { stage?: unknown; code?: unknown } | undefined
  const report: PluginConflictReport = {
    initialFailure:
      typeof initial?.stage === 'string' &&
      typeof initial.code === 'string' &&
      (initial.stage !== evidence.failedStage || initial.code !== evidence.code)
        ? { stage: initial.stage, code: initial.code }
        : undefined,
    operationId: manifest.operationId,
    retryOnly: manifest.stage === 'swapping',
    stage: evidence.failedStage,
    dataRestored: typeof evidence.dataRestored === 'boolean' ? evidence.dataRestored : undefined,
    lastSuccessfulStage:
      typeof evidence.lastSuccessfulStage === 'string' ? evidence.lastSuccessfulStage : undefined,
    code: evidence.code,
    startupOutcome: outcome,
    ...(outcome === 'query_incomplete' &&
      !!evidence.diagnostics && { diagnostics: readSolveDiagnostics(evidence.diagnostics) }),
    recovery:
      recovery === 'not_needed' ||
      recovery === 'restored_previous' ||
      recovery === 'retained_new_sdk_restored_data' ||
      recovery === 'retained_current' ||
      recovery === 'repair_required'
        ? recovery
        : undefined,
    outcome: outcome === 'unsolvable' || outcome === 'query_incomplete' ? outcome : 'failed',
    retryable: evidence.retryable === true,
    message: '',
    conflicts: [...rows.values()],
  }
  const backup = evidence.backup as { id?: string; completedAt?: string } | undefined
  if (
    backup?.id &&
    operationPattern.test(backup.id) &&
    backup.completedAt &&
    Number.isFinite(Date.parse(backup.completedAt))
  )
    report.backup = { id: backup.id, completedAt: backup.completedAt }
  if (canPreviewStartup(report) && Array.isArray(evidence.choices)) {
    report.choices = evidence.choices.flatMap(item => {
      if (
        !item ||
        ![item.pluginName, item.packageName, item.displayName, item.installedVersion].every(
          v => typeof v === 'string'
        ) ||
        (item.affectedData?.tools !== undefined &&
          (!Number.isSafeInteger(item.affectedData.tools) || item.affectedData.tools < 0)) ||
        (item.affectedData !== null &&
          !['scripts', 'plans', 'games'].every(
            k => Number.isSafeInteger(item.affectedData?.[k]) && item.affectedData[k] >= 0
          ))
      )
        return []
      const { pluginName, packageName, displayName, installedVersion, affectedData } = item
      return [
        {
          pluginName,
          packageName,
          displayName,
          installedVersion,
          affectedData: affectedData && {
            scripts: affectedData.scripts,
            plans: affectedData.plans,
            games: affectedData.games,
            tools: affectedData.tools ?? 0,
          },
          protected: item.protected === true,
          requiresDist: Array.isArray(item.requiresDist)
            ? item.requiresDist.filter((s: unknown) => typeof s === 'string')
            : [],
          dependents: Array.isArray(item.dependents)
            ? item.dependents.filter((s: unknown) => typeof s === 'string')
            : [],
          effectiveSpecifier: null,
        },
      ]
    })
    const confirmed = (manifest.userDecisions as { confirmedUninstalls?: unknown } | null)
      ?.confirmedUninstalls
    if (Array.isArray(confirmed)) {
      report.confirmedUninstalls = report.choices
        .filter(choice => confirmed.includes(choice.pluginName))
        .map(choice => choice.pluginName)
    }
  }
  return report
}

/** 保留失败边界的事实；进程退出只能由本机 RuntimeClient 确认。 */
export interface StartupFailureContext {
  command?: string
  processExited?: boolean
  stage?: string
  failureKind?: string
  windowsError?: number
  businessDeferred?: boolean
  activationRequested?: true
  conflictReport?: PluginConflictReport
}

export function runtimeFailureContext(result: RuntimeRunResult): StartupFailureContext {
  const primary = result.errors.at(-1)
  const details = { ...result.result.details, ...primary?.details }
  const operationId = typeof details.operationId === 'string' ? details.operationId : undefined
  const stage = primary?.stage ?? result.result.stage
  return {
    command: result.hello.command,
    processExited: true,
    stage,
    failureKind: typeof details.failureKind === 'string' ? details.failureKind : undefined,
    windowsError: typeof details.windowsError === 'number' ? details.windowsError : undefined,
    businessDeferred:
      details.businessDeferred === true &&
      !result.signal &&
      !result.protocolErrors.length &&
      result.result.status !== 'cancelled',
    conflictReport:
      result.conflictReport ??
      (operationId
        ? candidateConflictReport({ ...result.result, stage, details }, operationId)
        : undefined),
  }
}

interface StartupFailure {
  code?: string
  retryable?: boolean
  remediation?: RuntimeRemediation[]
  runtimeFailure?: StartupFailureContext
  networkUnavailable?: true
}

/** 只重放已有准备与启动操作，不将普通重试升级为重建或权限修复。 */
export function canRetryStartup(result: StartupFailure): boolean {
  if (
    !result.retryable ||
    result.runtimeFailure?.activationRequested ||
    result.runtimeFailure?.processExited === false
  )
    return false
  const context = result.runtimeFailure
  if (context?.failureKind === 'start_failed' && [5, 740].includes(context.windowsError ?? 0)) {
    return false
  }
  switch (result.code) {
    case 'RUNTIME_LATEST_UNAVAILABLE':
    case 'RUNTIME_BINARY_DOWNLOAD_FAILED':
      return result.networkUnavailable === true
    case 'RUNTIME_HANDSHAKE_TIMEOUT':
      return ['workspace check', 'bootstrap', 'environment ensure', 'dependencies sync'].includes(
        context?.command ?? ''
      )
    case 'UV_EXEC_FAILED':
      return (
        context?.stage === 'uv.verify' &&
        ['process_isolation_failed', 'output_read_failed'].includes(context.failureKind ?? '')
      )
    case 'NETWORK_UNAVAILABLE':
    case 'MIRROR_EXHAUSTED':
    case 'UV_DOWNLOAD_FAILED':
    case 'PYTHON_INSTALL_FAILED':
    case 'DEPENDENCY_SYNC_FAILED':
      return (
        result.remediation?.some(value =>
          ['retry', 'retry-other-mirror', 'retry-sync'].includes(value)
        ) === true
      )
    case 'BACKEND_HEALTH_TIMEOUT':
    case 'BACKEND_EXITED_BEFORE_READY':
    case 'BACKEND_SPAWN_FAILED':
      return context?.businessDeferred === true
    default:
      return false
  }
}
