import type {
  PluginConflictReport,
  PluginBatchSelection,
} from '../../../electron/services/runtime/pluginConflictReport'

/** 只在本次报告同时点名卸载项和现有依赖者时，提示这条引用关系。 */
export function batchFailureReport(
  report?: PluginConflictReport,
  selection?: PluginBatchSelection
) {
  if (
    !report ||
    report.outcome !== 'unsolvable' ||
    !selection?.uninstalls.length ||
    !report.choices
  )
    return report
  const involved = new Set(report.conflicts.map(c => c.pluginName))
  const removed = new Set(selection.uninstalls)
  const references = report.choices.flatMap(p =>
    removed.has(p.pluginName) && involved.has(p.pluginName)
      ? p.dependents
          .filter(
            name =>
              involved.has(name) &&
              !removed.has(name) &&
              report.choices?.some(c => c.pluginName === name && c.installedVersion)
          )
          .map(dependent => ({ plugin: p.pluginName, dependent }))
      : []
  )
  return references.length ? { ...report, diagnostics: { sources: [], references } } : report
}

/** 展示分类不参与求解，未完成的查询不生成可卸载项。 */
export function failureKind(report: PluginConflictReport) {
  const { code, stage, outcome, diagnostics, conflicts } = report
  if (code === 'LEGACY_INSTALLATION_INCOMPLETE') return 'legacyHandoff'
  if (report.recovery === 'repair_required' || report.retryOnly) return 'repair'
  switch (code) {
    case 'UPDATE_STATE_AMBIGUOUS':
      return 'updateState'
    case 'BACKEND_EXIT_UNCONFIRMED':
    case 'RESUME_UNCONFIRMED':
      return 'backendExit'
    case 'DIRECTORY_OCCUPIED':
      return 'swap'
    case 'UV_CHECKSUM_MISMATCH':
      return 'verify'
    case 'UNINSTALL_CONFIG_IN_USE':
      return 'used'
    case 'UNINSTALL_SELECTION_CHANGED':
    case 'CATALOG_SELECTION_CHANGED':
    case 'BASELINE_CHANGED':
    case 'STAGED_SOURCE_CHANGED':
      return 'changed'
    case 'CANNOT_UNINSTALL_CORE':
      return 'protected'
    case 'MISSING_PLUGIN_REQUIRED':
      return 'missing'
    case 'SDK_VERSION_MISMATCH':
      return 'sdk'
    case 'RELEASE_CATALOG_UNAVAILABLE':
      return 'catalog'
    case 'YANK_QUERY_INCOMPLETE':
      return 'yanks'
    case 'VERSION_REVOKED':
      return 'revoked'
    case 'SOLVER_INPUT_HTTP_UNAVAILABLE':
    case 'SOLVER_INPUT_HTTP_ERROR':
      return 'backend'
    case 'BACKUP_TIMEOUT':
      return 'backupTimeout'
    case 'BACKUP_INVALID':
      return 'backup'
  }
  if (outcome === 'query_incomplete') {
    if (diagnostics?.sources.some(s => s.reason === 'access')) return 'access'
    if (diagnostics?.sources.some(s => s.reason === 'limited')) return 'limited'
    if (stage === 'yanks' || stage === 'catalog') return stage
    const sources = diagnostics?.sources
    if (sources?.length && sources.every(s => s.reason === 'tool')) return 'tool'
    if (sources?.length && sources.every(s => s.reason === 'artifact')) return 'artifact'
    return 'network'
  }
  if (conflicts.some(c => c.reason === 'required_by_release')) return 'protected'
  if (
    code === 'UNINSTALL_BLOCKED' ||
    outcome === 'uninstall_blocked' ||
    conflicts.some(c => c.reason === 'uninstall_still_referenced')
  )
    return 'linked'
  if (outcome === 'unsolvable') {
    if (conflicts.some(c => c.packageName === 'auto-mas-core')) return 'compatibility'
    if (conflicts.some(c => c.reason === 'missing_version')) return 'version'
    if (diagnostics?.references.length) return 'linked'
    return 'conflict'
  }
  if (stage === 'lifecycle' || code === 'PLUGIN_LIFECYCLE_FAILED') return 'lifecycle'
  if (
    stage === 'candidate.verify' ||
    code === 'CANDIDATE_INVALID' ||
    code === 'CANDIDATE_VERIFY_FAILED'
  )
    return 'verify'
  if (stage.startsWith('backup') || stage === 'backing_up') return 'backup'
  if (stage === 'candidate.prepare' || report.startupOutcome === 'prepare_failed') return 'prepare'
  if (report.startupOutcome === 'swap_failed') return 'swap'
  if (report.startupOutcome === 'startup_failed') return 'startup'
  return 'other'
}

export function isPreviewFailure(report: PluginConflictReport) {
  return (
    !report.recovery &&
    !report.retryOnly &&
    ['candidate.input', 'candidate.solve', 'catalog', 'yanks'].includes(report.stage)
  )
}
