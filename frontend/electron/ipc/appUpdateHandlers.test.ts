import type { BrowserWindow, IpcMainInvokeEvent } from 'electron'
import { resolve } from 'path'
import { pathToFileURL } from 'url'
import { beforeEach, expect, it, vi } from 'vite-plus/test'
import { registerAppUpdateHandlers } from './appUpdateHandlers'
import type { BackendService } from '../services/backendService'
import type { AppUpdateEvent } from '../services/appUpdateTypes'
import type { DesktopUpdateTarget } from '../services/instanceConfig'

const mocks = vi.hoisted(() => ({
  handle: vi.fn(),
  check: vi.fn(),
  start: vi.fn(),
  confirm: vi.fn(),
  stopTasks: vi.fn(),
  switchSource: vi.fn(),
  install: vi.fn(),
  publish: undefined as ((event: AppUpdateEvent) => void) | undefined,
}))

vi.mock('electron', () => ({
  app: { getAppPath: () => resolve('test-app') },
  ipcMain: { handle: mocks.handle },
}))
vi.mock('../services/analyticsService', () => ({
  analyticsService: {},
  refreshAnalyticsPreference: vi.fn(),
}))
vi.mock('../services/instanceConfig', () => ({ getDevelopmentServerUrl: () => undefined }))
vi.mock('../services/appUpdateService', () => ({
  checkAppUpdate: mocks.check,
  AppUpdateService: class {
    constructor(_root: string, _base: () => string, publish: (event: AppUpdateEvent) => void) {
      mocks.publish = publish
    }

    start = mocks.start
    confirm = mocks.confirm
    stopTasks = mocks.stopTasks
    switchToCnb = mocks.switchSource
    install = mocks.install
  },
}))

beforeEach(() => vi.clearAllMocks())

function bridge(updateTarget: DesktopUpdateTarget, updatesEnabled = true, testFullUpgrade = false) {
  const mainFrame = { url: pathToFileURL(resolve('test-app/dist/index.html')).href }
  const send = vi.fn()
  const webContents = { mainFrame, send }
  const window = { isDestroyed: () => false, webContents } as unknown as BrowserWindow
  const event = { sender: webContents, senderFrame: mainFrame } as unknown as IpcMainInvokeEvent
  const quit = vi.fn(async () => {})
  const recordFailure = vi.fn()
  registerAppUpdateHandlers({
    installRoot: resolve('test-install'),
    versions: () => ({ version: '5.9.0', initializedVersion: '5.9.0' }),
    testFullUpgrade,
    updatesEnabled,
    updateTarget,
    window: () => window,
    backendUrl: () => 'http://127.0.0.1:36164',
    backend: () => ({}) as BackendService,
    ownsBackend: () => true,
    quit,
    recordUpgradeShutdownFailure: recordFailure,
  })
  return {
    quit,
    recordFailure,
    send,
    invoke: async (name: string, ...args: unknown[]) => {
      const handler = mocks.handle.mock.calls.find(
        ([channel]) => channel === `app-update:${name}`
      )![1]
      return handler(event, ...args)
    },
  }
}

it('拥有后端的开发模式也必须在访问更新服务前拒绝桌面更新', async () => {
  const { invoke, quit } = bridge('developer', false)
  await expect(invoke('check', { currentVersion: 'v5.9.0', settings: {} })).resolves.toMatchObject({
    code: 403,
    message: expect.stringContaining('请退出开发后端模式'),
  })
  await expect(invoke('start', 'v5.9.0', {})).rejects.toThrow('请退出开发后端模式')
  await expect(invoke('switch')).rejects.toThrow('请退出开发后端模式')
  await expect(invoke('install')).rejects.toThrow('请退出开发后端模式')
  for (const action of [mocks.check, mocks.start, mocks.switchSource, mocks.install, quit]) {
    expect(action).not.toHaveBeenCalled()
  }
})

it('正常启动仍可安装已有更新并退出', async () => {
  const { invoke, quit } = bridge('install')
  expect(mocks.handle.mock.calls.map(([name]) => name)).not.toContain('app-update:confirm')
  await expect(invoke('start', 'v5.10.0', {})).resolves.toEqual({ code: 200 })
  expect(quit).not.toHaveBeenCalled()
  await expect(invoke('install')).resolves.toEqual({ code: 200 })
  expect(mocks.install).toHaveBeenCalledOnce()
  expect(quit).toHaveBeenCalledOnce()
})

it('源码启动只允许查询，不等交安装器到开发工作区', async () => {
  const { invoke, quit } = bridge('disabled', false)
  await expect(invoke('check', { currentVersion: 'v5.9.0', settings: {} })).resolves.toMatchObject({
    code: 403,
    message: expect.stringContaining('源码启动时不支持安装应用更新'),
  })
  await expect(invoke('start', 'v5.9.0', {})).rejects.toThrow('源码启动时不支持安装应用更新')
  await expect(invoke('switch')).rejects.toThrow('源码启动时不支持安装应用更新')
  await expect(invoke('install')).rejects.toThrow('源码启动时不支持安装应用更新')
  for (const action of [mocks.start, mocks.switchSource, mocks.install, quit]) {
    expect(action).not.toHaveBeenCalled()
  }
})

it('系统不支持应用内更新时给出对应提示', async () => {
  const { invoke } = bridge('install', false)
  await expect(invoke('check', { currentVersion: 'v5.9.0', settings: {} })).resolves.toMatchObject({
    code: 403,
    message: expect.stringContaining('当前系统不支持应用内更新'),
  })
  await expect(invoke('install')).rejects.toThrow('当前系统不支持应用内更新')
})

it('联调模式同样禁止开发后端确认升级或停止任务', async () => {
  const { invoke } = bridge('developer', false, true)
  await expect(invoke('confirm', {})).rejects.toThrow('请退出开发后端模式')
  await expect(invoke('stop-tasks', 'op')).rejects.toThrow('请退出开发后端模式')
  expect(mocks.confirm).not.toHaveBeenCalled()
  expect(mocks.stopTasks).not.toHaveBeenCalled()
})

it('显式联调才注册确认，禁止直接安装或退出', async () => {
  const { invoke, quit } = bridge('install', true, true)
  const input = { operationId: 'test', revision: 'r1', policy: 'wait' }
  await invoke('confirm', input)
  expect(mocks.confirm).toHaveBeenCalledExactlyOnceWith(input)
  expect(mocks.handle.mock.calls.map(([channel]) => channel)).not.toContain('app-update:install')
  expect(quit).not.toHaveBeenCalled()
})

it('通知主窗口前先令初始化 IPC 返回升级退出失败', () => {
  const { send, recordFailure } = bridge('install', true, true)
  const event: AppUpdateEvent = {
    type: 'backend-repair',
    snapshot: {
      status: 'failed',
      message: '无法确认后端正常退出',
      version: 'v5.10.0',
      source: null,
      downloaded_size: 0,
      file_size: 0,
      speed: 0,
      file: null,
    },
  }
  mocks.publish!(event)
  expect(recordFailure).toHaveBeenCalledExactlyOnceWith(event.snapshot.message)
  expect(recordFailure).toHaveBeenCalledBefore(send)
  expect(send).toHaveBeenCalledExactlyOnceWith('app-update:event', event)
})
