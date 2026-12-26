import { afterEach, expect, it, vi } from 'vite-plus/test'
import {
  abortApplicationExit,
  BackupQuitWait,
  prepareApplicationExit,
  readPendingApplicationExit,
} from './applicationExit'

afterEach(() => vi.unstubAllGlobals())

it('只在等待备份时提示可取消，等待截止或取消后不再请求退出', async () => {
  vi.useFakeTimers()
  try {
    const notify = vi.fn()
    const wait = new BackupQuitWait(notify)
    const first = wait.retry()
    expect(notify).toHaveBeenLastCalledWith(true, true)
    await vi.advanceTimersByTimeAsync(2000)
    expect(await first).toBe(true)
    expect(wait.cancel).toBeUndefined()
    expect(notify).toHaveBeenLastCalledWith(false, false)
    const next = wait.retry()
    expect(notify).toHaveBeenLastCalledWith(true, false)
    wait.cancel?.()
    expect(await next).toBe(false)
    expect(wait.stopped).toBe('cancelled')
    expect(notify).toHaveBeenLastCalledWith(false, false)

    const bounded = new BackupQuitWait(notify)
    const pending = bounded.retry()
    await vi.advanceTimersByTimeAsync(300_000)
    await pending
    expect(await bounded.retry()).toBe(false)
    expect(bounded.stopped).toBe('timeout')
  } finally {
    vi.useRealTimers()
  }
})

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

it('拒绝非本机端点和无效的自动退出交接，不发布部分凭证', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValue(
      Response.json({ pending: true, reason: 'update_restart', instanceId: 'current' })
    )
  vi.stubGlobal('fetch', fetch)
  const { signal } = new AbortController()
  await expect(readPendingApplicationExit('http://example.com', signal)).rejects.toThrow()
  expect(fetch).not.toHaveBeenCalled()
  await expect(readPendingApplicationExit('http://127.0.0.1:49821', signal)).rejects.toThrow()
})
