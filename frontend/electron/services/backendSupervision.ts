// Runtime 链路等待 state:running 的兜底上限。正常情况下 Runtime 自己的健康超时会先给出
// BACKEND_HEALTH_TIMEOUT，这个上限只防止 Runtime 既不就绪也不给终态时把启动流程挂死。
export const RUNTIME_READY_TIMEOUT_MS = 180000
// 插件镜像解析和安装各有超时；这里等待业务终态，不占 Runtime 的核心健康期限。
export const BUSINESS_READY_TIMEOUT_MS = 30 * 60 * 1000
// 监督后端统一保留原有 30 秒清理窗口，覆盖旧 off 生产用户迁入 managed 的情况。
export const BACKEND_SHUTDOWN_SECONDS = 30

export interface BackendStopResult {
  /** 是否确认后端进程已退出。 */
  success: boolean
  error?: string
  /** 停机超过正常清理期限并进入了强制回收。 */
  forced?: true
  warning?: string
}

export class BackendStopUnconfirmed extends Error {
  constructor(readonly result: BackendStopResult) {
    super(result.error || '无法确认后端已退出')
  }
}

export interface BackendBusinessHealth {
  businessStatus?: string
  backgroundStatus?: string
  backgroundError?: string
  businessMessage?: string | null
}

export function isBackendBusinessReady(health: BackendBusinessHealth): boolean {
  const status = health.businessStatus ?? health.backgroundStatus
  if (status === 'ready') return true
  if (status === 'starting' || status === 'running') return false
  if (status === 'failed' || status === 'cancelled')
    throw new Error(health.backgroundError || '插件或业务初始化失败')
  throw new Error('业务初始化状态无效')
}

/** 分别保留后端 stdout 与 stderr，失败时按相同格式交给界面。 */
export function formatStartupLogs(
  stdoutLines: readonly string[],
  stderrLines: readonly string[]
): string | undefined {
  const sections: string[] = []
  const stdout = stdoutLines.join('\n').trimEnd()
  const stderr = stderrLines.join('\n').trimEnd()

  if (stdout) {
    sections.push(`[stdout]\n${stdout}`)
  }

  if (stderr) {
    sections.push(`[stderr]\n${stderr}`)
  }

  return sections.length > 0 ? sections.join('\n\n') : undefined
}
