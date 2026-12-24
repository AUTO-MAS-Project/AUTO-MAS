import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { loadSceneImages } from './iconLoader'

const images: FakeImage[] = []
class FakeImage {
  naturalWidth = 320
  naturalHeight = 160
  src = ''
  crossOrigin = ''
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor() {
    images.push(this)
  }
}

const logger = { info: vi.fn(), warn: vi.fn() }
const drawImage = vi.fn()
let controller: AbortController
const primary = 'https://user:pass@img.test/private/game.png?secret=123#hidden'
const game = { key: 'game', iconUrl: primary }
const tick = (ms = 0) => vi.advanceTimersByTimeAsync(ms)

function load(modules: Parameters<typeof loadSceneImages>[1] = [game], enableRecovery = true) {
  const ready = loadSceneImages('center.ico', modules, 160, {
    signal: controller.signal,
    logger,
    enableRecovery,
  })
  images[0].onload?.()
  return ready
}

beforeEach(() => {
  vi.useFakeTimers()
  controller = new AbortController()
  vi.stubGlobal('Image', FakeImage)
  vi.stubGlobal('window', { location: { origin: 'https://app.test' } })
  vi.stubGlobal('document', {
    createElement: () => ({ getContext: () => ({ drawImage, fillRect: vi.fn() }) }),
  })
})

afterEach(() => {
  controller.abort()
  images.length = 0
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it('首轮成功时中心图保持原尺寸，卫星等比缩放，不记录日志', async () => {
  const ready = load()
  expect(images[1].crossOrigin).toBe('anonymous')
  images[1].onload?.()
  expect(await ready).toMatchObject([
    { canvas: { width: 320, height: 160 }, isFallback: false },
    { canvas: { width: 160, height: 80 }, isFallback: false },
  ])
  expect(logger.info).not.toHaveBeenCalled()
  expect(logger.warn).not.toHaveBeenCalled()
  expect(vi.getTimerCount()).toBe(0)
})

it('首屏超时先给灰图，迟到时仅恢复一次，日志隐藏凭据与路径', async () => {
  const ready = load()
  await tick(5000)
  const slot = (await ready)![1]
  expect(slot).toMatchObject({ canvas: { width: 64, height: 64 }, isFallback: true })
  const recovered = vi.fn()
  slot.onRecovered = recovered
  images[1].onload?.()
  await tick(30000)
  expect(recovered).toHaveBeenCalledExactlyOnceWith(slot.canvas)
  expect(slot.isFallback).toBe(false)
  expect(logger.warn.mock.calls[0][0]).toContain(
    'timeout key=game source=primary resource=game.png attempt=1 elapsedMs=5000'
  )
  expect(logger.info).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('late-load'))
  expect(JSON.stringify([logger.warn.mock.calls, logger.info.mock.calls])).not.toMatch(
    /user|pass|private|secret|hidden/
  )
  expect(vi.getTimerCount()).toBe(0)
})

it('主图失败立即使用备图，备图共享首屏预算，成功后不重试', async () => {
  const ready = load([{ ...game, fallbackIconUrl: 'backup.ico' }])
  await tick(4000)
  images[1].onerror?.()
  await tick(1000)
  const slot = (await ready)![1]
  expect(slot.isFallback).toBe(true)
  expect(images[2].src).toBe('backup.ico')
  images[2].onload?.()
  await tick(30000)
  expect(slot.isFallback).toBe(false)
  expect(images).toHaveLength(3)
  expect(logger.info).toHaveBeenCalledWith(expect.stringContaining('source=fallback'))
})

it('达到硬上限才放弃原请求，退避后恢复', async () => {
  const ready = load()
  await tick(15000)
  const slot = (await ready)![1]
  expect(images[1].onload).toBeNull()
  expect(logger.warn).toHaveBeenCalledWith(expect.stringContaining('hard-timeout'))
  await tick(999)
  expect(images).toHaveLength(2)
  await tick(1)
  images[2].onload?.()
  await tick()
  expect(slot.isFallback).toBe(false)
  expect(logger.info).toHaveBeenCalledWith(
    expect.stringContaining('recovered key=game source=primary resource=game.png attempt=2')
  )
})

it('相邻图标仍在等待时，已重试成功的图标进入首帧', async () => {
  const ready = load([game, { key: 'slow', iconUrl: 'slow.png' }])
  images[1].onerror?.()
  await tick(1000)
  images[3].onload?.()
  await tick(4000)
  expect((await ready)!.map(slot => slot.isFallback)).toEqual([false, false, true])
})

it('区分无尺寸和绘图失败，重复备图不重复请求，耗尽后停止', async () => {
  const url = 'data:image/png;base64,private'
  const ready = load([{ ...game, iconUrl: url, fallbackIconUrl: url }])
  images[1].naturalHeight = 0
  images[1].onload?.()
  await tick(1000)
  drawImage.mockImplementationOnce(() => {
    throw new Error('draw')
  })
  images[2].onload?.()
  await tick(3000)
  images[3].onerror?.()
  await tick(30000)
  expect((await ready)![1].isFallback).toBe(true)
  expect(images).toHaveLength(4)
  const messages = logger.warn.mock.calls.flat().join(' ')
  for (const part of ['zero-size', 'draw-error', 'exhausted', 'resource=data-uri', 'attempt=3'])
    expect(messages).toContain(part)
  expect(messages).not.toContain('private')
  expect(vi.getTimerCount()).toBe(0)
})

it('首屏取消会结清等待，解绑图片并清理计时器', async () => {
  const ready = load()
  controller.abort()
  expect(await ready).toBeNull()
  expect(images[1].onload).toBeNull()
  expect(images[1].onerror).toBeNull()
  expect(vi.getTimerCount()).toBe(0)
})

it.each(['late', 'retry', 'resolved'])('取消 %s 阶段不会回写已销毁的场景', async phase => {
  const ready = load()
  if (phase === 'retry') images[1].onerror?.()
  else await tick(5000)
  const slot = (await ready)![1]
  const recovered = vi.fn()
  slot.onRecovered = recovered
  if (phase === 'resolved') images[1].onload?.()
  controller.abort()
  expect(vi.getTimerCount()).toBe(0)
  await tick(30000)
  expect(images[1].onload).toBeNull()
  expect(recovered).not.toHaveBeenCalled()
  expect(images).toHaveLength(2)
})

it('静态场景超时后不继续后台请求，日志桥失败不影响兜底', async () => {
  logger.warn.mockRejectedValueOnce(new Error('IPC'))
  const ready = load([game], false)
  await tick(5000)
  expect((await ready)![1].isFallback).toBe(true)
  expect(images[1].onload).toBeNull()
  expect(vi.getTimerCount()).toBe(0)
})

it('重试请求的五秒超时与首屏迟到硬截止分开记录', async () => {
  const ready = load()
  images[1].onerror?.()
  await ready
  await tick(6000)
  expect(logger.warn).toHaveBeenCalledWith(
    expect.stringMatching(/图标 timeout .*attempt=2 .*reason=retry-timeout/)
  )
  expect(logger.warn).not.toHaveBeenCalledWith(expect.stringContaining('hard-timeout'))
})
