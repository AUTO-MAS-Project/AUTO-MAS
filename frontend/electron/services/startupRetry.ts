import { OperationFailure } from './operationHandoffService'
import { getLogger } from './logger'
import { isRuntimeClientError } from './runtime/protocol'
import type { RuntimeRunResult } from './runtime/client'
import type { ReleaseQueryIssue } from './runtime/pluginConflictReport'
import { waitForHealthPoll } from './startupHealth'

const NETWORK_DELAYS = [2_000, 5_000, 10_000, 20_000, 30_000]
const BUSY_DELAYS = [250, 1_000, 2_000]
type RetryKind = 'network' | 'busy' | 'process'
const temporaryHttp = (status?: number) =>
  status !== undefined && [408, 429, 500, 502, 503, 504].includes(status)

export function temporaryQuery(issues?: readonly ReleaseQueryIssue[]): RetryKind | undefined {
  if (
    issues?.length &&
    issues.every(
      issue =>
        issue.reason === 'timeout' ||
        issue.reason === 'connection_error' ||
        (issue.reason === 'http_error' && temporaryHttp(issue.httpStatus))
    )
  )
    return 'network'
}

const transientTransport = new Set([
  'network',
  'network_failed',
  'network_timeout',
  'connect_failed',
  'connect_timeout',
  'dns_failed',
  'dns_timeout',
  'read_timeout',
  'proxy_failed',
])

/** 同一错误码也可能是缺包、锁损坏或制品校验失败，按 Runtime 的具体诊断分类。 */
export function preparationFailure(run: RuntimeRunResult): RetryKind | undefined {
  if (
    run.success ||
    run.signal ||
    run.exitCode === null ||
    run.protocolErrors.length ||
    !run.result.retryable ||
    run.result.status === 'cancelled'
  )
    return
  if (run.code === 'DIRECTORY_OCCUPIED' || run.code === 'MUTATION_IN_PROGRESS') return 'busy'
  const report = run.conflictReport
  if (report?.outcome === 'unsolvable' || report?.outcome === 'uninstall_blocked') return
  const sources = report?.diagnostics?.sources
  if (report?.outcome === 'query_incomplete' && sources?.length) {
    return sources.every(item =>
      item.httpStatus ? temporaryHttp(item.httpStatus) : item.reason === 'network'
    )
      ? 'network'
      : undefined
  }
  const primary = run.errors?.at(-1)
  const details = { ...run.result.details, ...primary?.details }
  if (
    run.code === 'UV_EXEC_FAILED' &&
    (primary?.stage ?? run.result.stage) === 'uv.verify' &&
    (details.failureKind === 'process_isolation_failed' ||
      details.failureKind === 'output_read_failed')
  )
    return 'process'
  const attempts = Array.isArray(details.attempts) ? details.attempts : [details]
  if (
    attempts.length &&
    attempts.every(
      attempt =>
        attempt &&
        (attempt.httpStatus
          ? temporaryHttp(attempt.httpStatus)
          : transientTransport.has(attempt.failureKind))
    )
  )
    return 'network'
}

export function temporaryError(error: unknown): RetryKind | undefined {
  if (isRuntimeClientError(error)) {
    if (error.details.processExited !== true) return
    if (error.code === 'RUNTIME_HANDSHAKE_TIMEOUT') return 'process'
    if (error.code === 'RUNTIME_SPAWN_FAILED' && isBusy('cause' in error && error.cause))
      return 'process'
  } else if (error instanceof OperationFailure) {
    if (
      error.failedStage === 'verify-takeover' &&
      error.retryable &&
      ['DIRECTORY_OCCUPIED', 'BACKEND_STILL_RUNNING', 'MUTATION_IN_PROGRESS'].includes(error.code)
    )
      return 'busy'
  } else if (isBusy(error)) return 'busy'
}

function isBusy(error: unknown) {
  return (
    error instanceof Error &&
    'code' in error &&
    (error.code === 'EBUSY' || error.code === 'EAGAIN' || error.code === 'MUTATION_IN_PROGRESS')
  )
}

/** 仅桌面启动创建。网络等待共享截止时间，单次命令和文件占用各自限次。 */
export class StartupRetries {
  private deadline?: number
  constructor(
    private readonly autoStart: boolean,
    private readonly notify: () => void
  ) {}

  remaining() {
    return this.deadline === undefined ? Infinity : Math.max(0, this.deadline - performance.now())
  }

  async wait(kind: RetryKind, stage: string, index: number, signal: AbortSignal) {
    signal.throwIfAborted()
    let delay: number
    if (kind === 'network') {
      this.deadline ??= performance.now() + (this.autoStart ? 120_000 : 30_000)
      const remaining = this.remaining()
      if (remaining <= NETWORK_DELAYS[0]) return false
      // 预留最后一次短查询的时间，临近截止时不再等满整段退避。
      delay = Math.min(
        NETWORK_DELAYS[Math.min(index, NETWORK_DELAYS.length - 1)],
        Math.floor(remaining - 1_000)
      )
    } else if (kind === 'busy') {
      if (index >= BUSY_DELAYS.length) return false
      delay = BUSY_DELAYS[index]
    } else {
      if (index > 0) return false
      delay = 1_000
    }
    getLogger('启动接管').warn(`${stage} 暂时失败（${kind}），${delay}ms 后第 ${index + 1} 次重试`)
    this.notify()
    await waitForHealthPoll(delay, signal)
    signal.throwIfAborted()
    return kind !== 'network' || this.remaining() > 0
  }
}

/** 调用方只传可重复的单步操作。失败耗尽返回原始终态，禁止重跑整个接管。 */
export async function startupStep<T>(
  retries: StartupRetries | undefined,
  signal: AbortSignal,
  stage: string,
  run: (index: number) => T | Promise<T>,
  classify?: (result: T) => RetryKind | undefined
): Promise<T> {
  if (!retries) return run(0)
  for (let index = 0; ; index++) {
    signal.throwIfAborted()
    let result: T
    try {
      result = await run(index)
    } catch (error) {
      const kind = temporaryError(error)
      if (!kind || !(await retries.wait(kind, stage, index, signal))) throw error
      continue
    }
    const kind = classify?.(result)
    if (!kind || !(await retries.wait(kind, stage, index, signal))) return result
  }
}
