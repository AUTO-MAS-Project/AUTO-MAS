import { desktopSessionControlToken } from './desktopSessionControl'

/** 查找同一托管的日志样例，直接使用主进程已有的本机后端凭据。 */
export async function resolveGeneralLogPreview(
  baseUrl: string,
  scriptId: string,
  logPath: string,
  logPathFormat: string
): Promise<string> {
  const url = new URL('/api/scripts/general-log-preview', baseUrl)
  if (
    url.protocol !== 'http:' ||
    !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) ||
    url.username ||
    url.password
  ) {
    throw new Error('日志预览定位仅限本机桌面宿主')
  }
  const response = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Mas-Desktop-Session': desktopSessionControlToken,
    },
    body: JSON.stringify({ scriptId, logPath, logPathFormat }),
    redirect: 'error',
    signal: AbortSignal.timeout(8000),
  })
  const result: { code?: number; message?: string; path?: string; detail?: string } =
    await response.json()
  if (!response.ok) throw new Error(result.detail || `日志预览定位失败 (${response.status})`)
  if (result.code !== 200 || !result.path) throw new Error(result.message)
  return result.path
}
