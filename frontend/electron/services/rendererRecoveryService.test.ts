import type { BrowserWindow } from 'electron'
import { EventEmitter } from 'node:events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { analyticsService } from './analyticsService'
import { attachRendererRecovery, RENDERER_RELOAD_TIMEOUT_MS } from './rendererRecoveryService'
import { beginDesktopLaunchTiming } from './startupTiming'

const reports = vi.hoisted(() => ({
  crash: vi.fn(),
  reload: vi.fn(),
  send: vi.fn(async () => {}),
  startupInfo: vi.fn(),
  startupWarn: vi.fn(),
}))
vi.mock('./logger', () => ({
  getLogger: (name: string) =>
    name === '启动计时'
      ? { info: reports.startupInfo, warn: reports.startupWarn }
      : { info: vi.fn(), error: vi.fn() },
}))
vi.mock('./sentry', () => ({
  captureMainRendererCrash: reports.crash,
  beginMainRendererReload: () => reports.reload,
}))
vi.mock('./analyticsService', async () => {
  const { AnalyticsService } = await import('./analytics')
  return {
    analyticsService: new AnalyticsService({
      isAllowed: () => true,
      systemProps: () => ({
        isDebug: false,
        locale: 'test',
        osName: 'Windows',
        osVersion: 'test',
        engineName: 'Chromium',
        engineVersion: 'test',
        appVersion: 'test',
        sdkVersion: 'test',
      }),
      send: reports.send,
    }),
  }
})

class TestWindow extends EventEmitter {
  webContents = Object.assign(new EventEmitter(), {
    mainFrame: { processId: 10, routingId: 20 },
    reload: vi.fn(() => this.webContents.emit('did-start-loading')),
  })
  isDestroyed = () => false
  hooks = new Map<number, (wParam: Buffer) => void>()
  hookWindowMessage = (message: number, callback: (wParam: Buffer) => void) => {
    this.hooks.set(message, callback)
  }
}

let win: TestWindow
let recovery: ReturnType<typeof attachRendererRecovery>
let quitting: boolean
let crashHistory: number[]
let onGiveUp: () => void
const attachRecovery = (history = crashHistory) =>
  attachRendererRecovery(win as unknown as BrowserWindow, {
    crashHistory: history,
    isQuitting: () => quitting,
    onRendererGone: vi.fn(),
    onReload: vi.fn(),
    onGiveUp: () => onGiveUp(),
  })
const originalPlatform = Object.getOwnPropertyDescriptor(process, 'platform')!
const crash = () =>
  win.webContents.emit('render-process-gone', {}, { reason: 'killed', exitCode: 1073807364 })
const ready = () => {
  win.webContents.emit('did-finish-load')
  recovery.rendererReady(win.webContents.mainFrame)
}
const flushTelemetry = async () => {
  for (let i = 0; i < 8; i++) await Promise.resolve()
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  Object.defineProperty(process, 'platform', { value: 'win32' })
  analyticsService.setEnabled(false)
  analyticsService.setEnabled(true)
  win = new TestWindow()
  quitting = false
  crashHistory = []
  onGiveUp = vi.fn()
  recovery = attachRecovery()
})
afterEach(() => {
  win.emit('closed')
  analyticsService.setEnabled(false)
  Object.defineProperty(process, 'platform', originalPlatform)
  vi.useRealTimers()
})

describe('渲染进程恢复结果', () => {
  it('启动阶段耗尽重载次数结案为失败，后续重载消息或退出不能再结案', async () => {
    const timing = beginDesktopLaunchTiming()
    onGiveUp = timing.rendererRecoveryGaveUp
    timing.finishStartup({ success: true }, true)
    const receipt = timing.takeForWindow(() => true)

    for (let attempt = 0; attempt < 3; attempt++) crash()
    expect(win.webContents.reload).toHaveBeenCalledTimes(3)
    expect(reports.startupWarn).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1251)
    crash()
    crash()

    expect(reports.startupInfo).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining('本次启动开始')
    )
    expect(reports.startupWarn).toHaveBeenCalledExactlyOnceWith(
      `[启动计时] 桌面/本次启动失败，PID ${process.pid}，耗时 1.3 秒：RENDERER_RECOVERY_GAVE_UP`
    )
    ready()
    timing.markWindowUsable()
    timing.cancelIfPending()
    expect(await receipt).toBeNull()
    expect(reports.startupWarn).toHaveBeenCalledTimes(1)
    expect(win.webContents.reload).toHaveBeenCalledTimes(3)
  })

  it.each([true, false])(
    '已进入主界面后的崩溃不改变启动结果（后端先完成：%s）',
    async backendFirst => {
      const timing = beginDesktopLaunchTiming()
      onGiveUp = timing.rendererRecoveryGaveUp
      if (backendFirst) timing.finishStartup({ success: true }, true)
      crash()
      ready()
      timing.markWindowUsable()
      for (let attempt = 0; attempt < 3; attempt++) crash()
      if (!backendFirst) timing.finishStartup({ success: true }, true)

      expect(await timing.takeForWindow(() => true)).toMatch(/^\d+\.\d$/)
      // 普通刷新没有 render-process-gone，也不会重播启动提示。
      win.webContents.reload()
      ready()
      expect(await timing.takeForWindow(() => true)).toBeNull()
      expect(reports.startupInfo).toHaveBeenCalledTimes(2)
      expect(reports.startupWarn).not.toHaveBeenCalled()
    }
  )

  it('启动期间普通退出仍然是取消，既不重载也不提示成功', async () => {
    const timing = beginDesktopLaunchTiming()
    onGiveUp = timing.rendererRecoveryGaveUp
    quitting = true
    crash()
    timing.cancelIfPending()
    expect(win.webContents.reload).not.toHaveBeenCalled()
    expect(await timing.takeForWindow(() => true)).toBeNull()
    expect(reports.startupWarn).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining('本次启动取消')
    )
  })

  it('再次退出先结束旧尝试，连续退出最多重载三次', async () => {
    crash()
    crash()
    expect(reports.reload).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ outcome: 'failure', resultKind: 'renderer_gone' })
    )
    const firstWindow = win
    win.emit('closed')
    win = new TestWindow()
    recovery = attachRecovery()
    crash()
    crash()
    expect(firstWindow.webContents.reload).toHaveBeenCalledTimes(2)
    expect(win.webContents.reload).toHaveBeenCalledTimes(1)
    expect(reports.crash).toHaveBeenLastCalledWith(
      expect.objectContaining({ action: 'give-up', crashCount: 4 })
    )
    ready()
    expect(reports.reload).toHaveBeenCalledTimes(3)

    win.emit('closed')
    win = new TestWindow()
    const sessionCrashHistory: number[] = []
    recovery = attachRecovery(sessionCrashHistory)
    reports.crash.mockClear()
    reports.reload.mockClear()
    win.webContents.emit('render-process-gone', {}, { reason: 'clean-exit', exitCode: 0 })
    expect(reports.crash).not.toHaveBeenCalled()
    expect(win.webContents.reload).not.toHaveBeenCalled()
    expect(sessionCrashHistory).toEqual([])

    win.emit('query-session-end')
    crash()
    expect(recovery.isSessionEnding()).toBe(true)
    expect(reports.crash).not.toHaveBeenCalled()
    expect(win.webContents.reload).not.toHaveBeenCalled()
    win.hooks.get(0x0016)!(Buffer.alloc(8))
    expect(recovery.isSessionEnding()).toBe(false)
    expect(win.webContents.reload).toHaveBeenCalledTimes(1)
    expect(reports.crash).toHaveBeenCalledTimes(1)
    win.emit('session-end')
    crash()
    ready()
    expect(reports.reload).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ outcome: 'cancelled', resultKind: 'session_end' })
    )
    expect(reports.crash).toHaveBeenCalledTimes(1)
    expect(win.webContents.reload).toHaveBeenCalledTimes(1)

    win.webContents.emit('render-process-gone', {}, { reason: 'clean-exit', exitCode: 0 })
    win.hooks.get(0x0016)!(Buffer.alloc(8))
    expect(recovery.isSessionEnding()).toBe(false)
    expect(win.webContents.reload).toHaveBeenCalledTimes(2)
    expect(reports.crash).toHaveBeenCalledTimes(1)
    ready()
    expect(reports.reload).toHaveBeenLastCalledWith(
      expect.objectContaining({ outcome: 'success', resultKind: 'ready' })
    )

    crash()
    expect(win.webContents.reload).toHaveBeenCalledTimes(3)
    quitting = true
    vi.advanceTimersByTime(RENDERER_RELOAD_TIMEOUT_MS)
    expect(reports.reload).toHaveBeenLastCalledWith(
      expect.objectContaining({ outcome: 'cancelled', resultKind: 'app_quitting' })
    )
    crash()
    ready()
    expect(win.webContents.reload).toHaveBeenCalledTimes(3)
    expect(reports.crash).toHaveBeenCalledTimes(2)
    expect(reports.reload).toHaveBeenCalledTimes(3)
    await flushTelemetry()
    expect(vi.getTimerCount()).toBe(0)
  })
})
