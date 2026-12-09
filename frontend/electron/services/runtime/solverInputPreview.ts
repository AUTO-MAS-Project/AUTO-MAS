import { execFile } from 'node:child_process'
import type { SolverInputPreview } from './client'

export type SolverInputSource =
  | { kind: 'online'; baseUrl: string; checkYanks?: boolean; resolveCatalog?: boolean }
  | {
      kind: 'offline'
      python: string
      repoRoot: string
      dataRoot: string
      stagedSourceRoot?: string
      checkYanks?: boolean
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
      const excluded = result.excludedVersions
      return {
        ...previewError(result.code, result.message, result.queryIncomplete === true),
        excludedVersions:
          excluded && typeof excluded === 'object' && !Array.isArray(excluded)
            ? Object.fromEntries(
                Object.entries(excluded).flatMap(([name, versions]) =>
                  Array.isArray(versions) && versions.every(version => typeof version === 'string')
                    ? [[name, versions]]
                    : []
                )
              )
            : undefined,
      }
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
    const timeout = AbortSignal.timeout(
      INPUT_TIMEOUT + (source.checkYanks ? 60_000 : 0) + (source.resolveCatalog ? 25_000 : 0)
    )
    try {
      const url = new URL('/api/plugin/solver-input', source.baseUrl)
      if (source.checkYanks) url.searchParams.set('checkYanks', 'true')
      if (source.resolveCatalog) url.searchParams.set('resolveCatalog', 'true')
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
  if (source.checkYanks) args.push('--check-yanks')
  return new Promise((resolve, reject) => {
    const child = execFile(
      source.python,
      args,
      {
        cwd: source.repoRoot,
        windowsHide: true,
        encoding: 'utf8',
        timeout: source.checkYanks ? INPUT_TIMEOUT + 60_000 : INPUT_TIMEOUT,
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
