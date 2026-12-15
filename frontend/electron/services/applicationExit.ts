import { desktopSessionControlToken } from './desktopSessionControl'

export type ApplicationExitReason = 'normal' | 'restart' | 'update_restart'

export interface ApplicationExitReceipt {
  instanceId: string
  preparationId: string
}

async function control(
  endpoint: string,
  action: 'prepare' | 'abort',
  body: object,
  timeout: number
): Promise<unknown> {
  const url = new URL('/internal/execution-session/quit/' + action, endpoint)
  if (url.protocol !== 'http:' || !['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname))
    throw new Error('无法核验本机后端')
  const response = await fetch(url, {
    method: 'POST',
    redirect: 'error',
    signal: AbortSignal.timeout(timeout),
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
  reason: ApplicationExitReason
): Promise<ApplicationExitReceipt> {
  const result = (await control(endpoint, 'prepare', { reason }, 135000)) as {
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
