import { afterEach, expect, it, vi } from 'vite-plus/test'
import { abortApplicationExit, prepareApplicationExit } from './applicationExit'

afterEach(() => vi.unstubAllGlobals())

it('缺少完整凭证或地址不在本机时拒绝提交退出', async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json({ prepared: true, instanceId: 'i' }))
  vi.stubGlobal('fetch', fetch)
  await expect(prepareApplicationExit('https://example.com', 'normal')).rejects.toThrow()
  expect(fetch).not.toHaveBeenCalled()
  await expect(prepareApplicationExit('http://127.0.0.1:49821', 'normal')).rejects.toThrow()
})

it('撤销必须绑定本次预检的后端、请求与原因，并验证明确确认', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ aborted: false }))
  vi.stubGlobal('fetch', fetch)
  await expect(
    abortApplicationExit('http://127.0.0.1:49821', 'restart', {
      instanceId: 'instance-a',
      preparationId: 'preparation-b',
    })
  ).rejects.toThrow()
  expect(fetch).toHaveBeenCalledExactlyOnceWith(
    new URL('http://127.0.0.1:49821/internal/execution-session/quit/abort'),
    expect.objectContaining({
      method: 'POST',
      body: '{"reason":"restart","instanceId":"instance-a","preparationId":"preparation-b"}',
    })
  )
})
