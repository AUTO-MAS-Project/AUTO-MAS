import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { beginDesktopLaunchTiming, isDesktopLaunchLocalUrl } from './startupTiming'

const { info, warn } = vi.hoisted(() => ({ info: vi.fn(), warn: vi.fn() }))
vi.mock('./logger', () => ({ getLogger: () => ({ info, warn }) }))

describe('桌面启动总计', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('先等后端再等主界面，首次显示与日志用同一个时间', async () => {
    const clock = vi.spyOn(performance, 'now').mockReturnValue(800)
    const timing = beginDesktopLaunchTiming()
    timing.finishStartup({ success: true }, true)
    expect(info.mock.calls).toEqual([[`[启动计时] 桌面/本次启动开始，PID ${process.pid}`]])

    clock.mockReturnValue(1255)
    timing.markWindowUsable()
    expect(info).toHaveBeenLastCalledWith(
      `[启动计时] 桌面/本次启动流程完成，PID ${process.pid}，到主界面可用耗时 1.3 秒`
    )

    clock.mockReturnValue(8000)
    expect(await timing.takeForWindow(() => false)).toBeNull()
    expect(await timing.takeForWindow(() => true)).toBe('1.3')
    timing.markWindowUsable()
    timing.finishStartup({ success: true }, true)
    expect(await timing.takeForWindow(() => true)).toBeNull()
    expect(info).toHaveBeenCalledTimes(2)
    expect(warn).not.toHaveBeenCalled()
  })

  it('主界面先报到也会等待首条启动链，竞争领取只交一份', async () => {
    vi.spyOn(performance, 'now').mockReturnValue(4500)
    const timing = beginDesktopLaunchTiming()
    timing.markWindowUsable()
    const first = timing.takeForWindow(() => true)
    const repeat = timing.takeForWindow(() => true)
    expect(info).toHaveBeenCalledTimes(1)

    timing.finishStartup({ success: true }, false)
    expect(await Promise.all([first, repeat])).toEqual(['4.5', null])
    expect(info).toHaveBeenLastCalledWith(expect.stringContaining('（不含外部后端就绪）'))
  })

  it.each([
    ['BACKEND_HEALTH_TIMEOUT', '失败'],
    ['OPERATION_CANCELLED', '取消'],
  ])('%s 不生成提示，之后重试也不算第二次启动', async (code, state) => {
    vi.spyOn(performance, 'now').mockReturnValue(1200)
    const timing = beginDesktopLaunchTiming()
    const receipt = timing.takeForWindow(() => true)
    timing.finishStartup({ success: false, code }, true)
    timing.markWindowUsable()
    timing.finishStartup({ success: true }, true)

    expect(await receipt).toBeNull()
    expect(info).toHaveBeenCalledTimes(1)
    expect(warn).toHaveBeenCalledExactlyOnceWith(
      `[启动计时] 桌面/本次启动${state}，PID ${process.pid}，耗时 1.2 秒：${code}`
    )
  })

  it('关闭时取消还没到主界面的启动，不误写成功', async () => {
    vi.spyOn(performance, 'now').mockReturnValue(1500)
    const timing = beginDesktopLaunchTiming()
    timing.finishStartup({ success: true }, true)
    timing.cancelIfPending()
    timing.markWindowUsable()
    expect(await timing.takeForWindow(() => true)).toBeNull()
    expect(info).toHaveBeenCalledTimes(1)
    expect(warn).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('本次启动取消'))
  })
})

it('启动提示 IPC 不接收非本机开发页面或网络文件', () => {
  expect(isDesktopLaunchLocalUrl('file:///local/dist/index.html')).toBe(true)
  expect(isDesktopLaunchLocalUrl('http://127.0.0.1:5173/')).toBe(true)
  expect(isDesktopLaunchLocalUrl('http://[::1]:5173/')).toBe(true)
  expect(isDesktopLaunchLocalUrl('https://localhost.invalid/')).toBe(false)
  expect(isDesktopLaunchLocalUrl('file://example.com/dist/index.html')).toBe(false)
  expect(isDesktopLaunchLocalUrl(undefined)).toBe(false)
})
