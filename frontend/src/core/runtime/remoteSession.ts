import axios from 'axios'

/**
 * 远程网页的会话保存在主机进程的内存里：会话到期、或主机上的 AUTO-MAS 重启后，
 * 网关对接口返回带专用头的 401。只认这个头才回登录页，后端业务自己的 401
 * （例如分享站未登录）照常交给页面处理；连不上主机则由连接层持续重连，不清会话。
 */
export const SESSION_STATE_HEADER = 'x-auto-mas-remote-session'
export const EXPIRED_LOGIN_PATH = '/login?expired=1'

interface HeaderSource {
  get(name: string): string | null
}

export function sessionExpired(status: number | undefined, headers: HeaderSource | null): boolean {
  return status === 401 && headers?.get(SESSION_STATE_HEADER) === 'expired'
}

let redirecting = false

/** 回登录页；登录成功后整页重新加载，任务快照与历史都会重新读取。 */
export function redirectToLogin(): void {
  if (redirecting) return
  redirecting = true
  window.location.replace(EXPIRED_LOGIN_PATH)
}

/** 在加载应用前安装：生成的 API 客户端走 axios，插件面板等直接用 fetch。 */
export function installRemoteSessionGuard(): void {
  axios.interceptors.response.use(undefined, (error: unknown) => {
    const response = axios.isAxiosError(error) ? error.response : undefined
    const headers = response?.headers
    if (
      sessionExpired(response?.status, {
        get: name => (typeof headers?.[name] === 'string' ? (headers[name] as string) : null),
      })
    ) {
      redirectToLogin()
    }
    return Promise.reject(error)
  })

  const fetchFromWindow = window.fetch.bind(window)
  window.fetch = async (...args: Parameters<typeof fetch>) => {
    const response = await fetchFromWindow(...args)
    if (sessionExpired(response.status, response.headers)) redirectToLogin()
    return response
  }
}
