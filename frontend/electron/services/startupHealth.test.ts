import { afterEach, expect, it, vi } from 'vite-plus/test'

import { readStartupHealth, StartupHealthTimeout } from './startupHealth'

const baseUrl = 'http://localhost'
const health = { version: 'v5.10.0-beta.1' }

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

function respondAfter(delayMs: number): typeof fetch {
  return (_url, init) =>
    new Promise<Response>((resolve, reject) => {
      const timer = setTimeout(() => resolve(Response.json(health)), delayMs)
      init?.signal?.addEventListener('abort', () => {
        clearTimeout(timer)
        reject(init.signal?.reason)
      })
    })
}

it('冷启动时允许同一次健康检查在 5 秒后返回', async () => {
  vi.useFakeTimers()
  const request = vi.fn(respondAfter(12_500))
  vi.stubGlobal('fetch', request)

  const result = readStartupHealth(baseUrl, new AbortController().signal)
  await vi.advanceTimersByTimeAsync(12_500)
  expect(request).toHaveBeenCalledTimes(1)
  await expect(result).resolves.toEqual(health)
})

it('单次请求到 30 秒才中止，随后自动重试同一后端', async () => {
  vi.useFakeTimers()
  const request = vi.fn(respondAfter(100)).mockImplementationOnce(respondAfter(40_000))
  vi.stubGlobal('fetch', request)

  const result = readStartupHealth(baseUrl, new AbortController().signal)
  const signal = request.mock.calls[0][1]?.signal
  await vi.advanceTimersByTimeAsync(29_999)
  expect(signal?.aborted).toBe(false)
  await vi.advanceTimersByTimeAsync(1)
  expect(signal?.aborted).toBe(true)
  await vi.advanceTimersByTimeAsync(1_000)
  await expect(result).resolves.toEqual(health)
  expect(request.mock.calls.map(([url]) => url)).toEqual([
    `${baseUrl}/api/core/health`,
    `${baseUrl}/api/core/health`,
  ])
})

it('持续失联时重试仍受 60 秒总时限约束', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', respondAfter(90_000))

  const result = readStartupHealth(baseUrl, new AbortController().signal)
  const check = expect(result).rejects.toBeInstanceOf(StartupHealthTimeout)
  await vi.advanceTimersByTimeAsync(60_000)
  await check
})
