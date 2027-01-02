import { lstat, mkdir, realpath, rm } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { validVersion, type InstalledReleasePlugin } from './releaseRegistry'
import { localPreview, readLocalPackages } from './startupPreview'
import { fetchCatalog, checkReleaseYanks, type ReleaseQueryRetry } from './releaseCatalog'
import { getLogger } from '../logger'
import type { RuntimeClient, RuntimeSolverInput } from './client'
import type { RuntimeLaunchConfig } from './launchConfig'
import {
  canonicalPackage,
  uninstallConflictReport,
  type ConflictPlugin,
  type OnlinePluginPreview,
  type PluginConflictReport,
  type ReleaseQueryIssue,
  type PluginPreviewTarget,
  type SolverInputUninstallConflict,
} from './pluginConflictReport'

const logger = getLogger('候选环境预检')

export function localReleaseSource(config: RuntimeLaunchConfig) {
  return {
    kind: 'offline' as const,
    runtimePath: config.runtimePath,
    appRoot: config.appRoot,
    repoRoot: config.repo ?? join(config.appRoot, 'repo'),
    dataRoot: config.dataRoot,
  }
}

export type LocalSource = ReturnType<typeof localReleaseSource> & {
  stagedSourceRoot?: string
  hostSite?: string
  releaseInput?: RuntimeSolverInput
  retained?: InstalledReleasePlugin[]
  snapshot?: { installed: InstalledReleasePlugin[]; packages: Record<string, string> }
  onlinePlugins?: ReleaseMetadata['packages']
  baselineSdkVersion?: string
  hostOperationId?: string
  hostDigest?: string
}

export type SolverInputPreview =
  | {
      status: 'ok'
      readyToSolve: boolean
      baselineSdkVersion?: string | null
      installedPackages?: Record<string, string>
      solverInput: Omit<RuntimeSolverInput, 'baseline' | 'stagedSourceDir'>
      plugins: readonly ConflictPlugin[]
      uninstallConflicts: readonly SolverInputUninstallConflict[]
    }
  | {
      status: 'error'
      code: string
      message: string
      queryIssues?: readonly ReleaseQueryIssue[]
      queryIncomplete?: boolean
      retryable?: boolean
    }

export type SolverInputSource = { kind: 'online'; baseUrl: string } | LocalSource

const INPUT_TIMEOUT = 30_000

function previewError(
  code: string,
  message: string,
  queryIncomplete = false
): Extract<SolverInputPreview, { status: 'error' }> {
  return { status: 'error', code, message, queryIncomplete, retryable: queryIncomplete }
}

/** 解析在线 T06 的正常响应或 HTTP 422 诊断。 */
function decodePreview(value: unknown, failed: boolean): SolverInputPreview {
  if (value && typeof value === 'object') {
    const result = value as Record<string, unknown>
    if (
      !failed &&
      result.status === 'ok' &&
      typeof result.readyToSolve === 'boolean' &&
      result.solverInput &&
      typeof result.solverInput === 'object' &&
      Array.isArray(result.plugins) &&
      Array.isArray(result.uninstallConflicts)
    ) {
      return value as SolverInputPreview
    }
    if (failed && typeof result.code === 'string' && typeof result.message === 'string') {
      return previewError(result.code, result.message, result.queryIncomplete === true)
    }
  }
  return previewError('SOLVER_INPUT_INVALID_RESPONSE', '插件预检返回的数据无法识别')
}

/** 在线读取业务快照，启动时只读本地材料，不执行待检查环境中的代码。 */
export async function readSolverInputPreview(
  source: SolverInputSource,
  request: Readonly<Record<string, unknown>>,
  signal?: AbortSignal
): Promise<SolverInputPreview> {
  signal?.throwIfAborted()
  if (source.kind === 'online') {
    const timeout = AbortSignal.timeout(INPUT_TIMEOUT)
    try {
      const url = new URL('/api/plugin/solver-input', source.baseUrl)
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
        redirect: 'error',
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      })
      if (response.status !== 422 && !response.ok) {
        return previewError(
          'SOLVER_INPUT_HTTP_ERROR',
          `本机插件预检请求失败（HTTP ${response.status}）`,
          response.status >= 500
        )
      }
      const value: unknown = await response.json().catch((error: unknown) => {
        if (error instanceof SyntaxError) return undefined
        throw error
      })
      if (response.ok) return decodePreview(value, false)
      const detail = value && typeof value === 'object' && 'detail' in value ? value.detail : null
      return decodePreview(detail, true)
    } catch {
      signal?.throwIfAborted()
      return previewError('SOLVER_INPUT_HTTP_UNAVAILABLE', '未能取得本机插件预检结果，请重试', true)
    }
  }

  return localPreview(source, request, signal)
}

export interface ReleaseMetadata {
  catalog?: Record<string, unknown>
  excludedVersions: Record<string, string[]>
  packages?: { packageName: string; version: string }[]
  yanksChecked?: boolean
  yanksStatus?: 'ok' | 'yanked' | 'incomplete'
}

export function mergeExcludedVersions(
  target: Record<string, string[]>,
  confirmed: [string, string[]][]
) {
  for (const [name, versions] of confirmed)
    target[name] = [...new Set([...(target[name] ?? []), ...versions])]
}

// 只将本次查询的白名单字段传给界面，原始 URL、响应和代理异常不进入报告。
function queryFailure(
  code: 'RELEASE_CATALOG_UNAVAILABLE' | 'YANK_QUERY_INCOMPLETE',
  result?: Record<string, unknown>
) {
  const reasons: Record<ReleaseQueryIssue['reason'], string> = {
    timeout: '请求超时',
    not_found: '未找到发行文件',
    http_error: '服务器错误',
    connection_error: '连接失败',
    no_source: '没有可用的发行源',
    invalid_manifest: '清单格式无效',
    target_mismatch: '清单与目标版本不符',
    invalid_input: '查询参数无效',
    invalid_registry: '本地插件登记损坏',
    invalid_response: '响应格式无效',
  }
  const queryIssues: ReleaseQueryIssue[] = []
  function collect(row: Record<string, unknown>) {
    const { reason, packageName, version, httpStatus } = row
    const issue: ReleaseQueryIssue = {
      reason:
        typeof reason === 'string' && Object.hasOwn(reasons, reason)
          ? (reason as ReleaseQueryIssue['reason'])
          : 'invalid_response',
    }
    if (typeof packageName === 'string' && /^[\w.-]{1,160}$/.test(packageName)) {
      issue.packageName = packageName
      if (validVersion(version) && version.length <= 100) issue.version = version.trim()
    }
    if (
      typeof httpStatus === 'number' &&
      Number.isInteger(httpStatus) &&
      httpStatus >= 100 &&
      httpStatus < 600
    )
      issue.httpStatus = httpStatus
    queryIssues.push(issue)
  }
  if (Array.isArray(result?.packages))
    for (const item of result.packages) if (item?.status === 'incomplete') collect(item)
  if (!queryIssues.length) collect(result ?? {})
  const stage = code === 'RELEASE_CATALOG_UNAVAILABLE' ? '插件发行清单' : '插件撤包'
  const details = queryIssues.map(item =>
    [
      item.packageName,
      item.version,
      reasons[item.reason],
      item.httpStatus && 'HTTP ' + item.httpStatus,
    ]
      .filter(Boolean)
      .join(' ')
  )
  return {
    ...previewError(code, stage + '查询未完成（' + details.join('，') + '），请重试', true),
    queryIssues,
  }
}

/** 并发核对数据站字典和撤包状态，后续求解只使用本轮快照。 */
export async function readReleaseMetadata(
  source: LocalSource,
  state: ReleaseMetadata,
  options: {
    catalogTarget?: { appVersion: string; originAppVersion?: string }
    requestedInstalls?: readonly Pick<PluginPreviewTarget, 'packageName' | 'version'>[]
    pinsOnly?: boolean
    checkYanks: boolean
    retry?: ReleaseQueryRetry
  },
  signal: AbortSignal
): Promise<Extract<SolverInputPreview, { status: 'error' }> | undefined> {
  const started = performance.now()
  const target = options.catalogTarget
  const checkYanks = options.checkYanks && !state.yanksChecked
  const catalogRequest =
    target && !state.catalog
      ? fetchCatalog(source.appRoot, target, signal, options.retry?.timeoutMs)
      : undefined
  const queryYanks = async (): Promise<Record<string, unknown> | undefined> => {
    const pins = options.requestedInstalls ?? []
    let installed = source.onlinePlugins
    if (!options.pinsOnly && !installed) {
      try {
        // 首次查询和求解输入共用同一份只读快照。换入或回退后用新 source 重读。
        installed = (await readLocalPackages(source, signal)).installed
      } catch (error) {
        signal.throwIfAborted()
        return { status: 'incomplete', reason: 'invalid_registry', error }
      }
    }
    return checkReleaseYanks(
      [...(options.pinsOnly ? [] : (installed ?? [])), ...pins],
      signal,
      source,
      // 本地登记读取也占用本轮启动重试窗口。
      options.retry?.timeoutMs === undefined
        ? options.retry
        : {
            confirmed: options.retry.confirmed,
            timeoutMs: Math.max(0, options.retry.timeoutMs - (performance.now() - started)),
          }
    )
  }
  const [catalog, yanks] = await Promise.all([
    catalogRequest,
    checkYanks ? queryYanks() : undefined,
  ])
  const catalogError =
    catalogRequest && catalog?.status !== 'ok'
      ? queryFailure('RELEASE_CATALOG_UNAVAILABLE', catalog)
      : undefined
  if (catalog?.status === 'ok') state.catalog = catalog
  if (checkYanks) {
    const excluded = yanks?.excludedVersions
    if (excluded && typeof excluded === 'object' && !Array.isArray(excluded)) {
      const confirmed = Object.entries(excluded).filter(
        (entry): entry is [string, string[]] =>
          Array.isArray(entry[1]) && entry[1].every(version => typeof version === 'string')
      )
      mergeExcludedVersions(state.excludedVersions, confirmed)
    }
    if (
      (yanks?.status !== 'ok' && yanks?.status !== 'yanked') ||
      !excluded ||
      typeof excluded !== 'object' ||
      Array.isArray(excluded) ||
      !Object.values(excluded).every(
        versions => Array.isArray(versions) && versions.every(v => typeof v === 'string')
      ) ||
      (yanks.status === 'yanked' && !Object.keys(excluded).length)
    ) {
      state.yanksStatus = 'incomplete'
      // 两个查询都已结束。保留并发错误，不能用网络失败掩盖无效的本地登记。
      const local = yanks?.error as NodeJS.ErrnoException | undefined
      if (!catalogError && options.retry && (local?.code === 'EBUSY' || local?.code === 'EAGAIN'))
        throw local
      const failure = queryFailure('YANK_QUERY_INCOMPLETE', yanks)
      if (!catalogError) return failure
      return { ...catalogError, queryIssues: [...catalogError.queryIssues, ...failure.queryIssues] }
    }
    if (
      Array.isArray(yanks.packages) &&
      yanks.packages.every(p => typeof p?.packageName === 'string' && typeof p.version === 'string')
    )
      state.packages = yanks.packages
    state.yanksStatus = yanks.status
    state.yanksChecked = true
  }
  return catalogError
}

export async function solvePluginPreview(
  client: RuntimeClient,
  preview: Extract<SolverInputPreview, { status: 'ok' }>,
  options: {
    operationId: string
    attemptId: string
    baseline: RuntimeSolverInput['baseline']
    uninstalls: readonly string[]
    targetPackage?: string
    signal: AbortSignal
  }
): Promise<
  { operationId: string } & (
    | { report: PluginConflictReport }
    | { changes: Extract<OnlinePluginPreview, { changes: unknown }>['changes'] }
  )
> {
  const { operationId, attemptId, baseline, uninstalls, targetPackage, signal } = options
  if (
    !/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(attemptId) ||
    preview.solverInput.operationId !== attemptId
  )
    throw new Error('预检结果与当前操作编号不一致')
  if (!preview.readyToSolve || preview.uninstallConflicts.length)
    return {
      operationId,
      report: uninstallConflictReport(operationId, preview.uninstallConflicts, preview.plugins),
    }
  signal.throwIfAborted()
  const root = await realpath(client.appRoot)
  const stateRoot = join(root, 'runtime-state')
  const operations = join(stateRoot, 'operations')
  for (const dir of [stateRoot, operations]) {
    await mkdir(dir, { recursive: true })
    if (relative(dir, await realpath(dir))) throw new Error('预检操作目录指向其他位置')
  }
  const attempt = join(operations, attemptId)
  await mkdir(attempt)
  const owned = await lstat(attempt)
  try {
    signal.throwIfAborted()
    const run = await client.solveCandidate({
      operationId: attemptId,
      solverInput: { ...preview.solverInput, baseline },
      plugins: preview.plugins,
    })
    signal.throwIfAborted()
    if (run.conflictReport) return { operationId, report: { ...run.conflictReport, operationId } }
    if (!run.success) throw new Error(run.result.message)
    const installed = new Map(
      preview.plugins.map(item => [canonicalPackage(item.packageName), item.installedVersion])
    )
    const wheels: unknown = run.result.details.wheels
    const resolved = Array.isArray(wheels)
      ? wheels.flatMap(wheel => {
          if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string') return []
          const name = canonicalPackage(wheel.package)
          if (
            name !== targetPackage &&
            (!installed.has(name) || installed.get(name) === wheel.version)
          )
            return []
          return [{ packageName: name, version: wheel.version }]
        })
      : []
    return { operationId, changes: { uninstalls, resolved } }
  } finally {
    try {
      if (client.hasActiveSessions) await client.stop()
      // Windows 上仍在退出的 Runtime 可能还持有本次尝试目录中的文件。
      if (!client.hasActiveSessions) {
        const current = await lstat(attempt)
        if (
          current.isDirectory() &&
          current.dev === owned.dev &&
          current.ino === owned.ino &&
          !relative(attempt, await realpath(attempt))
        )
          await rm(attempt, { recursive: true, maxRetries: 3 })
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT')
        logger.warn(`预检暂存目录清理未完成（${attemptId}）：${String(error)}`)
    }
  }
}
