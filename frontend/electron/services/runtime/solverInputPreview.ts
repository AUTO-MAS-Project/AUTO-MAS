import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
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
  signal?: AbortSignal,
  moduleRoot?: string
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
  if (source.stagedSourceRoot) args.push('--staged-source', source.stagedSourceRoot)
  return new Promise((resolve, reject) => {
    const child = execFile(
      source.python,
      args,
      {
        cwd: moduleRoot ?? source.repoRoot,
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
  yanksChecked?: boolean
  yanksStatus?: 'ok' | 'yanked'
}

export async function readHotUpdateBaseline(
  source: ReturnType<typeof resolveSolverPython>,
  signal: AbortSignal,
  moduleRoot = source.repoRoot
) {
  const script = `
import json, site, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from app.plugin.runtime.solver_input import read_registry_records_from_file, resolve_target_sdk

sdk = resolve_target_sdk(repo_root=Path.cwd(), host_site_dirs=tuple(map(Path, site.getsitepackages())))
records = read_registry_records_from_file(Path(sys.argv[1]))
plugins = sorted([
    (item.plugin_name, item.package_name, item.version, item.source, item.enabled,
     item.import_name, item.code_drift, sorted(item.requires_dist), sorted(item.requires), item.config_types)
    for item in records if item.source in ("installed", "local") and item.code_drift != "package_removed"
])
print(json.dumps({"sdkVersion": str(sdk.version), "plugins": plugins}))
`
  const result = await new Promise<{ sdkVersion?: unknown; plugins?: unknown }>(
    (resolve, reject) => {
      execFile(
        source.python,
        ['-B', '-c', script, join(source.dataRoot, 'config', 'plugin_registry.yaml'), moduleRoot],
        {
          cwd: source.repoRoot,
          windowsHide: true,
          encoding: 'utf8',
          timeout: INPUT_TIMEOUT,
          maxBuffer: 4 * 1024 * 1024,
          signal,
        },
        (error, output) => {
          if (error) return reject(error)
          try {
            resolve(JSON.parse(output))
          } catch (error) {
            reject(error)
          }
        }
      )
    }
  )
  if (typeof result?.sdkVersion !== 'string' || !Array.isArray(result.plugins))
    throw new Error('无法核验当前 SDK 和插件基线')
  const packages = new Map<string, string>()
  for (const row of result.plugins) {
    if (!Array.isArray(row) || typeof row[0] !== 'string' || typeof row[1] !== 'string')
      throw new Error('当前插件基线格式无效')
    if (row[3] === 'installed') packages.set(canonicalPackage(row[1]), row[0])
  }
  const installedPluginsDigest =
    'sha256:' + createHash('sha256').update(JSON.stringify(result.plugins), 'utf8').digest('hex')
  return { sdkVersion: result.sdkVersion, installedPluginsDigest, packages }
}

function releaseQuery(
  source: ReturnType<typeof resolveSolverPython>,
  args: string[],
  signal: AbortSignal
): Promise<Record<string, unknown> | undefined> {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    execFile(
      source.python,
      ['-B', '-m', 'app.plugin.release_query', ...args],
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
        if (error && error.code !== 1) return resolve(undefined)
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

/** 发行元数据只从 T02 取得；T06 在线和停机入口只接收本轮快照。 */
export async function readReleaseMetadata(
  source: ReturnType<typeof resolveSolverPython>,
  state: ReleaseMetadata,
  options: {
    catalogTarget?: { appVersion: string; originAppVersion?: string; manifest?: string }
    requestedInstalls?: readonly PluginPreviewTarget[]
    rollback?: { appRoot: string; operationId: string }
    candidateOnly?: boolean
    checkYanks: boolean
  },
  signal: AbortSignal
): Promise<Extract<SolverInputPreview, { status: 'error' }> | undefined> {
  const target = options.catalogTarget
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
    if (target.manifest) args.push('--manifest', target.manifest, '--fallback')
    const catalog = await releaseQuery(source, args, signal)
    if (catalog?.status !== 'ok')
      return previewError(
        'RELEASE_CATALOG_UNAVAILABLE',
        '未能取得目标版本的插件发行清单，请重试',
        true
      )
    state.catalog = catalog
  }
  if (options.checkYanks && !state.yanksChecked) {
    const rollback = options.rollback
    const args = ['yanks']
    if (rollback)
      args.push(
        '--rollback-app-root',
        rollback.appRoot,
        '--rollback-data-root',
        source.dataRoot,
        '--rollback-operation-id',
        rollback.operationId
      )
    else if (!options.candidateOnly)
      args.push('--registry', join(source.dataRoot, 'config', 'plugin_registry.yaml'))
    else if (!options.requestedInstalls?.length) {
      state.yanksStatus = 'ok'
      state.yanksChecked = true
      return
    }
    args.push('--excluded', JSON.stringify(state.excludedVersions))
    for (const item of options.requestedInstalls ?? [])
      args.push('--package', `${item.packageName}==${item.version}`)
    const yanks = await releaseQuery(source, args, signal)
    const excluded = yanks?.excludedVersions
    if (excluded && typeof excluded === 'object' && !Array.isArray(excluded)) {
      const confirmed = Object.entries(excluded).filter(
        (entry): entry is [string, string[]] =>
          Array.isArray(entry[1]) && entry[1].every(version => typeof version === 'string')
      )
      for (const [name, versions] of confirmed)
        state.excludedVersions[name] = [
          ...new Set([...(state.excludedVersions[name] ?? []), ...versions]),
        ]
    }
    if (yanks?.status !== 'ok' && yanks?.status !== 'yanked')
      return previewError('YANK_QUERY_INCOMPLETE', '未能查清插件撤包状态，请重试', true)
    state.yanksStatus = yanks.status
    state.yanksChecked = true
  }
}

export async function solvePluginPreview(
  client: Pick<RuntimeClient, 'appRoot' | 'solveCandidate' | 'hasActiveSessions' | 'stop'>,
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
