import { desktopSessionControlToken } from './desktopSessionControl'
import type { DesktopSessionQuitPolicy } from './desktopSessionProtocol'

export const QUIT_PREPARE_TIMEOUT_MS = 135_000

export type ApplicationExitReason = 'normal' | 'restart' | 'update_restart'

export interface ApplicationExitReceipt {
  instanceId: string
  preparationId: string
}

/** 仅在两次退出预检之间允许取消等待，不打断已经发出的预检或备份。 */
export class BackupQuitWait {
  private deadline?: number
  stopped?: 'cancelled' | 'timeout'
  cancel?: () => void

  constructor(private readonly notify: (waiting: boolean, first: boolean) => void) {}

  async retry(): Promise<boolean> {
    const first = this.deadline === undefined
    this.deadline ??= performance.now() + 5 * 60_000
    if (performance.now() >= this.deadline) {
      this.stopped = 'timeout'
      return false
    }
    this.notify(true, first)
    try {
      return await new Promise<boolean>(resolve => {
        const timer = setTimeout(() => resolve(true), 2000)
        this.cancel = () => {
          clearTimeout(timer)
          this.stopped = 'cancelled'
          resolve(false)
        }
      })
    } finally {
      this.cancel = undefined
      this.notify(false, false)
    }
  }
}

async function control(
  endpoint: string,
  action: 'prepare' | 'abort' | 'pending' | 'claim',
  body: object,
  timeout: number,
  cancellation?: AbortSignal
): Promise<unknown> {
  const url = new URL('/internal/execution-session/quit/' + action, endpoint)
  if (url.protocol !== 'http:' || !['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname))
    throw new Error('无法核验本机后端')
  const deadline = AbortSignal.timeout(timeout)
  const response = await fetch(url, {
    method: 'POST',
    redirect: 'error',
    cache: 'no-store',
    signal: cancellation ? AbortSignal.any([deadline, cancellation]) : deadline,
    headers: {
      'content-type': 'application/json',
      'x-mas-desktop-session': desktopSessionControlToken,
    },
    body: JSON.stringify(body),
  })
  if (!response.ok) throw new Error('无法确认桌面分身已安全收尾')
  return response.json()
}

export async function prepareApplicationExit(
  endpoint: string,
  reason: ApplicationExitReason,
  sessionPolicy: DesktopSessionQuitPolicy = 'default',
  waitForBackup?: () => Promise<boolean>
): Promise<ApplicationExitReceipt> {
  const payload =
    sessionPolicy === 'keep'
      ? { reason, logoffSessions: false, keepSessions: true }
      : { reason, logoffSessions: sessionPolicy === 'logoff' }
  const prepare = () =>
    control(endpoint, 'prepare', payload, QUIT_PREPARE_TIMEOUT_MS) as Promise<{
      prepared?: unknown
      code?: unknown
      instanceId?: unknown
      preparationId?: unknown
    } | null>
  let result = await prepare()
  // 仅在后端明确拒绝且未签发凭证时重试。断线、凭证不全和其他拒绝仍立即停止。
  while (result?.prepared === false && result.code === 'backup_in_progress') {
    if (!(await waitForBackup?.())) throw new Error('正在备份操作数据，尚未退出')
    result = await prepare()
  }
  if (
    result?.prepared !== true ||
    typeof result.instanceId !== 'string' ||
    !result.instanceId ||
    typeof result.preparationId !== 'string' ||
    !result.preparationId
  )
    throw new Error('无法确认桌面分身已安全收尾')
  return { instanceId: result.instanceId, preparationId: result.preparationId }
}

export async function abortApplicationExit(
  endpoint: string,
  reason: ApplicationExitReason,
  receipt: ApplicationExitReceipt
): Promise<void> {
  const response = (await control(endpoint, 'abort', { reason, ...receipt }, 5000)) as {
    aborted?: unknown
  } | null
  if (response?.aborted !== true) throw new Error('后端未撤销本次退出预检')
}

export interface AutomaticApplicationExit extends ApplicationExitReceipt {
  reason: 'normal' | 'restart'
}

export interface OwnedAutomaticApplicationExit {
  receipt: AutomaticApplicationExit
  generation: symbol
}

export async function readPendingApplicationExit(
  endpoint: string,
  cancellation: AbortSignal
): Promise<AutomaticApplicationExit | null> {
  const result = (await control(endpoint, 'pending', {}, 2000, cancellation)) as {
    pending?: unknown
    reason?: unknown
    instanceId?: unknown
    preparationId?: unknown
  } | null
  if (result?.pending === false) return null
  if (
    result?.pending !== true ||
    (result.reason !== 'normal' && result.reason !== 'restart') ||
    typeof result.instanceId !== 'string' ||
    !result.instanceId ||
    typeof result.preparationId !== 'string' ||
    !result.preparationId
  )
    throw new Error('无效的自动退出交接')
  return {
    reason: result.reason,
    instanceId: result.instanceId,
    preparationId: result.preparationId,
  }
}

export async function claimApplicationExit(
  endpoint: string,
  receipt: AutomaticApplicationExit
): Promise<boolean> {
  const response = (await control(endpoint, 'claim', receipt, 5000)) as {
    claimed?: unknown
  } | null
  return response?.claimed === true
}
