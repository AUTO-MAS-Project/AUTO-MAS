import { EventEmitter } from 'node:events'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import type { BrowserWindow } from 'electron'
import { retirePreviewWindow, waitForPreviewHost, PreviewReleased } from './sessionPreviewClose'

vi.mock('electron', () => ({ dialog: {} }))
afterEach(() => vi.useRealTimers())

function owner() {
  return Object.assign(new EventEmitter(), { isDestroyed: () => false }) as unknown as BrowserWindow
}

it('keeps transiently unavailable previews and cancels the recovery dialog on a late ACK', async () => {
  vi.useFakeTimers()
  const host = Promise.withResolvers<number>()
  const answer = Promise.withResolvers<boolean>()
  const ask = vi.fn((_signal: AbortSignal) => answer.promise)
  const release = vi.fn()
  const result = waitForPreviewHost(owner(), host.promise, ask, release)
  await vi.advanceTimersByTimeAsync(4999)
  expect(ask).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1)
  expect(ask).toHaveBeenCalledOnce()
  host.resolve(7)
  await expect(result).resolves.toBe(7)
  expect(ask.mock.calls[0][0].aborted).toBe(true)
  answer.resolve(true)
  expect(release).not.toHaveBeenCalled()
})

it('wait then force releases only the selected preview without a second host operation', async () => {
  vi.useFakeTimers()
  const host = Promise.withResolvers<number>()
  const release = vi.fn()
  const prompt = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
  const result = waitForPreviewHost(owner(), host.promise, prompt, release)
  const done = expect(result).rejects.toBeInstanceOf(PreviewReleased)
  await vi.advanceTimersByTimeAsync(5000)
  expect(release).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(5000)
  await done
  host.resolve(1)
  expect(release).toHaveBeenCalledOnce()
  expect(prompt).toHaveBeenCalledTimes(2)
})

it('does not mistake a fast network refusal for death, or an occupancy denial for a network fault', async () => {
  vi.useFakeTimers()
  const prompt = vi.fn(async () => true)
  const release = vi.fn()
  await expect(
    waitForPreviewHost(owner(), Promise.reject(new Error('session_in_use')), prompt, release)
  ).rejects.toThrow('session_in_use')
  const done = expect(
    waitForPreviewHost(owner(), Promise.reject(new TypeError('fetch failed')), prompt, release)
  ).rejects.toBeInstanceOf(PreviewReleased)
  await vi.advanceTimersByTimeAsync(4900)
  expect(release).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(100)
  await done
  expect(release).toHaveBeenCalledOnce()
})

it('immediate owner cleanup also cancels an outstanding backend wait', async () => {
  vi.useFakeTimers()
  const window = owner()
  const prompt = vi.fn()
  const release = vi.fn()
  const result = waitForPreviewHost(window, new Promise(() => {}), prompt, release)
  window.emit('closed')
  await expect(result).rejects.toBeInstanceOf(PreviewReleased)
  await vi.advanceTimersByTimeAsync(5000)
  expect(prompt).not.toHaveBeenCalled()
  expect(release).not.toHaveBeenCalled()
})

it('the 4-second native ACK timeout still offers a native force option at five seconds', async () => {
  vi.useFakeTimers()
  const pending = Promise.withResolvers<void>()
  const ask = vi.fn(async () => true)
  const release = vi.fn()
  const done = expect(
    waitForPreviewHost(owner(), pending.promise, ask, release)
  ).rejects.toBeInstanceOf(PreviewReleased)
  await vi.advanceTimersByTimeAsync(4000)
  pending.reject(new Error('local_preview_view_unconfirmed'))
  await vi.advanceTimersByTimeAsync(999)
  expect(ask).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1)
  await done
  expect(release).toHaveBeenCalledOnce()
})

it('parks the carrier once, retries finitely and retries the exact operation on explicit reopen', async () => {
  vi.useFakeTimers()
  const w = Object.assign(owner(), { hide: vi.fn() })
  const detach = vi.fn().mockRejectedValue(new Error('local_preview_view_unconfirmed'))
  const release = vi.fn()
  const retry = retirePreviewWindow(w, detach, release)
  await vi.advanceTimersByTimeAsync(300000)
  expect(detach).toHaveBeenCalledTimes(4)
  expect(release).not.toHaveBeenCalled()
  detach.mockResolvedValueOnce(undefined)
  retry()
  await vi.advanceTimersByTimeAsync(1)
  expect(release).toHaveBeenCalledOnce()
  expect(w.hide).toHaveBeenCalledOnce()
})
