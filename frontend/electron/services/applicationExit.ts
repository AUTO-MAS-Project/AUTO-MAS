import { desktopSessionControlToken } from './desktopSessionControl'
import type { DesktopSessionQuitPolicy } from './desktopSessionProtocol'

export type ApplicationExitReason = 'normal' | 'restart' | 'update_restart'

export interface ApplicationExitReceipt {
  instanceId: string
  preparationId: string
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
  sessionPolicy: DesktopSessionQuitPolicy = 'default'
): Promise<ApplicationExitReceipt> {
  const payload =
    sessionPolicy === 'keep'
      ? { reason, logoffSessions: false, keepSessions: true }
      : { reason, logoffSessions: sessionPolicy === 'logoff' }
  const result = (await control(endpoint, 'prepare', payload, 135000)) as {
    prepared?: unknown
    instanceId?: unknown
    preparationId?: unknown
  } | null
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
