import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import axios, { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios'

const expiredHeaders = { 'x-auto-mas-remote-session': 'expired' }

function answer(status: number, headers: Record<string, string> = {}) {
  return new Response('{}', { status, headers })
}

async function setup(fetchAnswer: Response) {
  const replace = vi.fn()
  vi.stubGlobal('window', { location: { replace }, fetch: vi.fn(async () => fetchAnswer) })
  const session = await import('./remoteSession')
  session.installRemoteSessionGuard()
  return { replace, session }
}

describe('远程网页会话失效', () => {
  beforeEach(() => {
    vi.resetModules()
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    axios.interceptors.response.clear()
  })

  it('只有网关带标记的 401 才回登录页，业务自己的 401 不算', async () => {
    const { session } = await setup(answer(200))
    expect(session.sessionExpired(401, new Headers(expiredHeaders))).toBe(true)
    expect(session.sessionExpired(401, new Headers())).toBe(false)
    expect(session.sessionExpired(502, new Headers(expiredHeaders))).toBe(false)
  })

  it('fetch 遇到会话失效时跳到带提示的登录页，只跳一次', async () => {
    const { replace } = await setup(answer(401, expiredHeaders))
    await window.fetch('/api/plugin/schedule_planner/state')
    await window.fetch('/api/queue/get')
    expect(replace).toHaveBeenCalledTimes(1)
    expect(replace).toHaveBeenCalledWith('/login?expired=1')
  })

  it('连不上或业务 401 时不清会话、不跳转', async () => {
    const { replace } = await setup(answer(401))
    await window.fetch('/api/share/status')
    expect(replace).not.toHaveBeenCalled()
  })

  it('生成的 API 客户端（axios）同样回登录页，并把错误交还给调用方', async () => {
    const { replace } = await setup(answer(200))
    const adapter = async (config: InternalAxiosRequestConfig) => {
      throw new AxiosError('expired', 'ERR_BAD_REQUEST', config, null, {
        data: {},
        status: 401,
        statusText: 'Unauthorized',
        headers: new AxiosHeaders(expiredHeaders),
        config,
      })
    }
    await expect(axios.post('/api/queue/get', {}, { adapter })).rejects.toBeInstanceOf(AxiosError)
    expect(replace).toHaveBeenCalledWith('/login?expired=1')
  })
})
