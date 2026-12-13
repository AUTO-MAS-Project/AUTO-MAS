import type { BrowserWindow, IpcMainInvokeEvent } from 'electron'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'path'
import { pathToFileURL } from 'url'
import { beforeEach, expect, it, vi } from 'vite-plus/test'
import { registerAppUpdateHandlers } from './appUpdateHandlers'
import type { BackendService } from '../services/backendService'
import type { DesktopUpdateTarget } from '../services/instanceConfig'

const mocks = vi.hoisted(() => ({
  handle: vi.fn(),
  check: vi.fn(),
  start: vi.fn(),
  switchSource: vi.fn(),
  install: vi.fn(),
  preview: vi.fn(),
  cancelPreview: vi.fn(async () => {}),
  discardRepairCandidate: vi.fn(),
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
    start = mocks.start
    switchToCnb = mocks.switchSource
    install = mocks.install
  },
}))

vi.mock('../services/startupPluginPreview', () => ({
  StartupPluginPreview: class {
    preview = mocks.preview
    cancel = mocks.cancelPreview
  },
}))
vi.mock('../services/startupRecovery', async importOriginal => ({
  ...(await importOriginal<typeof import('../services/startupRecovery')>()),
  discardStartupRepairCandidate: mocks.discardRepairCandidate,
}))

beforeEach(() => vi.clearAllMocks())

function bridge(
  updateTarget: DesktopUpdateTarget,
  updatesEnabled = true,
  installRoot = resolve('test-install')
) {
  const mainFrame = { url: pathToFileURL(resolve('test-app/dist/index.html')).href }
  const webContents = { mainFrame }
  const window = { isDestroyed: () => false, webContents } as unknown as BrowserWindow
  const event = { sender: webContents, senderFrame: mainFrame } as unknown as IpcMainInvokeEvent
  const quit = vi.fn(async () => {})
  registerAppUpdateHandlers({
    installRoot,
    version: '5.10.0-beta.1',
    updatesEnabled,
    updateTarget,
    window: () => window,
    backendUrl: () => 'http://127.0.0.1:36164',
    backend: () => ({}) as BackendService,
    ownsBackend: () => true,
    quit,
  })
  return {
    quit,
    invoke: (name: string, ...args: unknown[]) => invoke(`app-update:${name}`, ...args),
    invokeStartupPreview: (...args: unknown[]) => invoke('plugin-preview:startup-preview', ...args),
    quitStartupRepair: (operationId: string) => invoke('plugin-preview:startup-quit', operationId),
  }

  async function invoke(name: string, ...args: unknown[]) {
    const handler = mocks.handle.mock.calls.find(([channel]) => channel === name)![1]
    return handler(event, ...args)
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

it('覆盖安装标记存在时禁止离线重新预检，安装完成后可继续', async () => {
  const root = await mkdtemp(join(tmpdir(), 'auto-mas-startup-preview-ipc-'))
  const marker = join(root, '.auto-mas-installing')
  try {
    const { invokeStartupPreview } = bridge('install', true, root)
    await writeFile(marker, '{}')
    await expect(invokeStartupPreview('operation', ['mumu'])).rejects.toMatchObject({
      code: 'STARTUP_INSTALLATION_UNFINISHED',
    })
    expect(mocks.preview).not.toHaveBeenCalled()

    await rm(marker)
    await invokeStartupPreview('operation', ['mumu'])
    expect(mocks.preview).toHaveBeenCalledExactlyOnceWith('operation', ['mumu'])
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

it('退出修复时先结束预检并仅清理当前操作，清理失败仍允许退出', async () => {
  const { quitStartupRepair, quit } = bridge('install')
  mocks.discardRepairCandidate.mockRejectedValueOnce(new Error('候选仍被占用'))
  await quitStartupRepair('startup-repair')
  expect(mocks.discardRepairCandidate).toHaveBeenCalledExactlyOnceWith(
    resolve('test-install'),
    '5.10.0-beta.1',
    'startup-repair'
  )
  expect(mocks.cancelPreview).toHaveBeenCalledBefore(mocks.discardRepairCandidate)
  expect(mocks.discardRepairCandidate).toHaveBeenCalledBefore(quit)
  expect(quit).toHaveBeenCalledOnce()
})
