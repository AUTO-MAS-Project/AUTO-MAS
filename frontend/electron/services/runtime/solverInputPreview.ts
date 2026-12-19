import { execFile } from 'node:child_process'
import { lstat, mkdir, realpath, rm } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { readBackendDocument } from '../backendConfig'
import { getLogger } from '../logger'
import type { RuntimeClient, RuntimeSolverInput } from './client'
import type { RuntimeLaunchConfig } from './launchConfig'
import {
  canonicalPackage,
  uninstallConflictReport,
  type ConflictPlugin,
  type OnlinePluginPreview,
  type PluginConflictReport,
  type PluginPreviewTarget,
  type SolverInputUninstallConflict,
} from './pluginConflictReport'
import { buildRuntimeEnv } from './runtimeEnv'

const logger = getLogger('候选环境预检')

export function resolveSolverPython(config: RuntimeLaunchConfig) {
  const repoRoot = config.repo ?? join(config.appRoot, 'repo')
  const venv =
    config.mode === 'managed' || config.reuseManagedEnvironment
      ? join(config.appRoot, 'runtime', 'environment', 'venv')
      : join(repoRoot, '.venv')
  return {
    kind: 'offline' as const,
    repoRoot,
    dataRoot: config.dataRoot,
    python:
      process.platform === 'win32'
        ? join(venv, 'Scripts', 'python.exe')
        : join(venv, 'bin', 'python'),
  }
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
      queryIncomplete?: boolean
      retryable?: boolean
    }

export type SolverInputSource =
  | { kind: 'online'; baseUrl: string }
  | {
      kind: 'offline'
      python: string
      repoRoot: string
      dataRoot: string
      stagedSourceRoot?: string
      hostSite?: string
      preflight?: boolean
    }

const INPUT_TIMEOUT = 30_000

function previewError(
  code: string,
  message: string,
  queryIncomplete = false
): Extract<SolverInputPreview, { status: 'error' }> {
  return { status: 'error', code, message, queryIncomplete, retryable: queryIncomplete }
}

/** HTTP 的 422 detail 和 CLI 的 status=error 携带同一份 T06 诊断。 */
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

/** 从本机业务后端，或从停机时仍可用的只读 CLI，取得本轮求解输入。 */
export async function readSolverInputPreview(
  source: SolverInputSource,
  request: Readonly<Record<string, unknown>>,
  signal?: AbortSignal
): Promise<SolverInputPreview> {
  signal?.throwIfAborted()
  const body = JSON.stringify(request)
  if (source.kind === 'online') {
    const timeout = AbortSignal.timeout(INPUT_TIMEOUT)
    try {
      const url = new URL('/api/plugin/solver-input', source.baseUrl)
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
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

  const args = [
    '-B',
    '-m',
    'app.plugin.solver_input',
    '--repo-root',
    source.repoRoot,
    '--data-root',
    source.dataRoot,
    '--request',
    '-',
  ]
  if (source.hostSite) args.push('--host-site', source.hostSite)
  if (source.stagedSourceRoot) args.push('--staged-source', source.stagedSourceRoot)
  return new Promise((resolve, reject) => {
    const child = execFile(
      source.python,
      source.preflight ? ['solver-input', ...args.slice(3)] : args,
      {
        cwd: source.repoRoot,
        windowsHide: true,
        encoding: 'utf8',
        timeout: INPUT_TIMEOUT,
        maxBuffer: 4 * 1024 * 1024,
        signal,
      },
      (error, stdout) => {
        if (signal?.aborted) return reject(signal.reason)
        if (error && error.code !== 1) {
          return resolve(
            previewError('SOLVER_INPUT_CLI_FAILED', '本地插件预检未能完成', error.killed)
          )
        }
        let value: unknown
        try {
          value = JSON.parse(stdout)
        } catch {
          // 包含启动错误的退出信息留在本机，界面只显示结构化结果。
        }
        resolve(decodePreview(value, error !== null))
      }
    )
    // CLI 可在开始读取前退出，最终退出结果由 execFile 回调统一处理。
    child.stdin?.on('error', () => {})
    child.stdin?.end(body, 'utf8')
  })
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

function releaseQuery(
  source: ReturnType<typeof resolveSolverPython> & { preflight?: boolean },
  args: string[],
  signal: AbortSignal
): Promise<Record<string, unknown> | undefined> {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    execFile(
      source.python,
      source.preflight ? args : ['-B', '-m', 'app.plugin.release_query', ...args],
      {
        cwd: source.repoRoot,
        env: { ...process.env, ...buildRuntimeEnv(source.dataRoot) },
        windowsHide: true,
        encoding: 'utf8',
        timeout: 70_000,
        maxBuffer: 4 * 1024 * 1024,
        signal,
      },
      (error, output) => {
        if (signal.aborted) return reject(signal.reason)
        if (error && error.code !== 1)
          return resolve({ reason: error.killed ? 'timeout' : 'query_failed' })
        try {
          const result = JSON.parse(output)
          resolve(
            result && typeof result === 'object' && !Array.isArray(result) ? result : undefined
          )
        } catch {
          resolve(undefined)
        }
      }
    )
  })
}

// 查询结果只投影白名单原因、HTTP 状态与发行包名。原始 URL、异常和代理信息不进界面。
function queryFailure(stage: string, result?: Record<string, unknown>) {
  const reasons = new Map(
    Object.entries({
      timeout: '请求超时',
      deadline: '查询超时',
      not_found: '未找到发行文件（404）',
      http_error: '服务器错误',
      connection_error: '连接失败',
      invalid_manifest: '清单格式无效',
      target_mismatch: '清单与目标版本不符',
      version_missing: '未找到指定版本',
      invalid_input: '查询参数无效',
      invalid_registry: '本地插件登记损坏',
      read_error: '读取失败',
      query_failed: '查询失败',
    })
  )
  const messages = new Set<string>()
  function collect(row: Record<string, unknown>, prefix = '') {
    if (typeof row.reason === 'string' && reasons.has(row.reason))
      messages.add(
        prefix +
          reasons.get(row.reason) +
          (typeof row.httpStatus === 'number' && row.httpStatus !== 404
            ? '（HTTP ' + row.httpStatus + '）'
            : '')
      )
    if (Array.isArray(row.attempts))
      for (const a of row.attempts) {
        if (a && typeof a === 'object')
          collect({ reason: a.reason, httpStatus: a.httpStatus }, prefix)
      }
  }
  if (result) {
    collect(result)
    if (Array.isArray(result.packages))
      for (const item of result.packages) {
        if (
          item?.status === 'incomplete' &&
          typeof item.packageName === 'string' &&
          /^[\w.-]{1,160}$/.test(item.packageName)
        ) {
          if (!item.attempts?.length) messages.add(item.packageName + ' 查询未完成')
          else collect(item, item.packageName + ' ')
        }
      }
  }
  return stage + '查询未完成（' + ([...messages].join('，') || '响应格式无效') + '），请重试'
}

/** 发行元数据只从 T02 取得；T06 在线和停机入口只接收本轮快照。 */
export async function readReleaseMetadata(
  source: ReturnType<typeof resolveSolverPython> & { preflight?: boolean },
  state: ReleaseMetadata,
  options: {
    catalogTarget?: { appVersion: string; originAppVersion?: string }
    requestedInstalls?: readonly Pick<PluginPreviewTarget, 'packageName' | 'version'>[]
    pinsOnly?: boolean
    checkYanks: boolean
  },
  signal: AbortSignal
): Promise<Extract<SolverInputPreview, { status: 'error' }> | undefined> {
  const target = options.catalogTarget
  const checkYanks = options.checkYanks && !state.yanksChecked
  const combined =
    source.preflight && target && !state.catalog && checkYanks && !options.requestedInstalls?.length
  const registry = join(source.dataRoot, 'config', 'plugin_registry.yaml')
  const excludedArgs = ['--excluded', JSON.stringify(state.excludedVersions)]
  let catalogRequest: ReturnType<typeof releaseQuery> | undefined
  let yanksRequest: ReturnType<typeof releaseQuery> | undefined
  if (target && !state.catalog) {
    const settings = readBackendDocument(source.dataRoot, 'setting.yaml', 'Config.json') as
      | { Update?: { Source?: string } }
      | undefined
    const args = ['catalog', '--target', target.appVersion]
    if (target.originAppVersion) args.push('--origin', target.originAppVersion)
    const configuredSource = settings?.Update?.Source
    const preferred =
      typeof configuredSource === 'string' ? configuredSource.toLowerCase() : undefined
    if (preferred === 'github' || preferred === 'cnb') args.push('--prefer', preferred)
    // 发行文件的哈希在接管前校验，本轮补装和预置要求仍向数据站查询。
    if (combined) {
      args[0] = 'snapshot'
      args.push('--registry', registry, ...excludedArgs)
    }
    catalogRequest = releaseQuery(source, args, signal)
  }
  if (checkYanks && !combined) {
    const args = ['yanks', ...excludedArgs]
    if (!options.pinsOnly || !options.requestedInstalls?.length) args.push('--registry', registry)
    for (const item of options.requestedInstalls ?? [])
      args.push('--package', `${item.packageName}==${item.version}`)
    yanksRequest = releaseQuery(source, args, signal)
  }
  const [snapshot, separate] = await Promise.all([catalogRequest, yanksRequest])
  const catalog = combined ? (snapshot?.catalog as Record<string, unknown> | undefined) : snapshot
  const yanks = combined ? (snapshot?.yanks as Record<string, unknown> | undefined) : separate
  const catalogError =
    catalogRequest && catalog?.status !== 'ok'
      ? previewError(
          'RELEASE_CATALOG_UNAVAILABLE',
          queryFailure('插件发行清单', catalog ?? snapshot),
          true
        )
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
      return (
        catalogError ?? previewError('YANK_QUERY_INCOMPLETE', queryFailure('插件撤包', yanks), true)
      )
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
