import type { BrowserWindow, IpcMainInvokeEvent } from 'electron'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vite-plus/test'
import { InitializationService } from '../services/initializationService'
import { registerInitializationHandlers, startDesktopStartup } from './initializationHandlers'
import { StartupHandoff } from '../services/startupHandoff'
import { analyticsService } from '../services/analyticsService'

type Handler = (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown
const bridge = vi.hoisted(() => ({
  handlers: new Map<string, Handler>(),
  packaged: false,
  running: false,
  stop: vi.fn(async () => ({ success: true })),
  legacyRestart: vi.fn(async () => ({ success: true })),
  listeners: new Map<string, (...args: unknown[]) => void>(),
  window: undefined as BrowserWindow | undefined,
  health: vi.fn(async () => true),
  api: undefined as Window['electronAPI'] | undefined,
  config: {
    mode: 'managed' as const,
    runtimePath: '/isolated/runtime.exe',
    appRoot: '/isolated',
    dataRoot: '/isolated',
  },
}))
vi.mock('electron', () => {
  const event = {
    sender: {
      isDestroyed: () => false,
      send: vi.fn((channel: string, payload: unknown) =>
        bridge.listeners.get(channel)?.({}, payload)
      ),
    },
  } as unknown as IpcMainInvokeEvent
  bridge.window = { webContents: event.sender } as BrowserWindow
  return {
    app: {
      getVersion: () => '5.8.0-beta.3',
      get isPackaged() {
        return bridge.packaged
      },
    },
    ipcMain: {
      handle: (channel: string, handler: Handler) => bridge.handlers.set(channel, handler),
    },
    ipcRenderer: {
      invoke: async (channel: string, ...args: unknown[]) => {
        const handler = bridge.handlers.get(channel)
        if (!handler) throw new Error(`Unexpected IPC invocation: ${channel}`)
        return handler(event, ...args)
      },
      on: (channel: string, listener: (...args: unknown[]) => void) =>
        bridge.listeners.set(channel, listener),
      removeListener: (channel: string) => bridge.listeners.delete(channel),
      removeAllListeners: (channel: string) => bridge.listeners.delete(channel),
      send: vi.fn(),
    },
    contextBridge: {
      exposeInMainWorld: (key: string, value: unknown) => {
        if (key === 'electronAPI') bridge.api = value as Window['electronAPI']
      },
    },
  }
})
vi.mock('../services', async () => ({
  InitializationService: (await import('../services/initializationService')).InitializationService,
}))
vi.mock('../services/logger', () => ({
  getLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() }),
}))
vi.mock('../services/backendService', () => ({
  BackendService: class {
    getStatus = () => ({ isRunning: bridge.running })
    setStatusCallback = vi.fn()
    stopBackend = bridge.stop
    restartBackend = bridge.legacyRestart
    checkCurrentHealth = bridge.health
  },
}))
vi.mock('../services/environmentService', () => ({
  getAppRoot: () => bridge.config.appRoot,
}))
vi.mock('../services/runtime', async importOriginal => ({
  ...(await importOriginal<typeof import('../services/runtime')>()),
  resolveRuntimeLaunchConfig: () => bridge.config,
}))
vi.mock('../services/runtimeUpdateService', () => ({
  cancelBackendUpdate: vi.fn(),
  retryBackendUpdate: vi.fn(),
  updateBackendViaRuntime: vi.fn(),
}))
vi.mock('../services/initializationAnalytics', () => ({
  observeInitializationStage: (_stage: string, _mode: string, run: () => unknown) => run(),
}))
beforeAll(async () => {
  vi.stubGlobal('window', { addEventListener: vi.fn() })
  vi.stubGlobal('process', Object.create(process, { isMainFrame: { value: true } }))
  await import('../preload')
  registerInitializationHandlers(bridge.window!)
})
afterEach(() => vi.restoreAllMocks())
afterAll(() => vi.unstubAllGlobals())

describe('initialization recovery through preload and IPC', () => {
  it.each([
    ['installPython', 'python'],
    ['pullRepository', 'repository'],
    ['installDependencies', 'dependency'],
  ] as const)(
    '%s keeps retry separate from rebuild through preload and IPC',
    async (method, stage) => {
      const retry = vi
        .spyOn(InitializationService.prototype, 'retryStageViaRuntime')
        .mockResolvedValue({ success: true })
      await bridge.api![method](false)
      expect(retry).toHaveBeenLastCalledWith(stage, expect.any(Function), 'sync')
      await bridge.api![method](true)
      expect(retry).toHaveBeenLastCalledWith(stage, expect.any(Function), 'rebuild')
    }
  )
})

it('restarts an already-running managed environment through the same startup handoff', async () => {
  bridge.packaged = true
  const records = vi.spyOn(analyticsService, 'recordMainEvent').mockImplementation(() => {})
  const run = vi.spyOn(StartupHandoff.prototype, 'run').mockImplementation(async () => {
    bridge.running = true
    return { success: true, completedStages: ['backend'] }
  })
  bridge.stop.mockImplementation(async () => {
    bridge.running = false
    return { success: true }
  })
  try {
    const showPlan = vi.fn()
    await expect(
      startDesktopStartup(
        { version: '5.8.0-beta.3', initializedVersion: '5.8.0-beta.3', autoUpdate: false },
        showPlan
      )
    ).resolves.toMatchObject({ success: true })
    expect(run).toHaveBeenCalledTimes(1)
    expect(bridge.running).toBe(true)

    await expect(bridge.api!.backendRestart('recovery')).resolves.toMatchObject({ success: true })
    expect(bridge.stop).toHaveBeenCalledOnce()
    expect(run).toHaveBeenCalledTimes(2)
    expect(bridge.legacyRestart).not.toHaveBeenCalled()
    expect(bridge.running).toBe(true)

    // An intentional restart is not suppressed by a healthy process.
    bridge.stop.mockResolvedValueOnce({ success: false })
    await expect(bridge.api!.backendRestart('manual')).resolves.toMatchObject({ success: false })
    expect(run).toHaveBeenCalledTimes(2)
    expect(bridge.running).toBe(true)

    const stopped = Promise.withResolvers<{ success: boolean }>()
    bridge.stop.mockReturnValueOnce(stopped.promise)
    const restart = bridge.api!.backendRestart('update')
    await vi.waitFor(() => expect(bridge.stop).toHaveBeenCalledTimes(3))
    await expect(bridge.api!.backendRestart('recovery')).resolves.toMatchObject({ success: false })
    expect(run).toHaveBeenCalledTimes(2)
    bridge.running = false
    stopped.resolve({ success: true })
    await expect(restart).resolves.toMatchObject({ success: true })
    expect(run).toHaveBeenCalledTimes(3)

    // The health query is opt-in, ordinary process status and intentional restarts stay independent.
    await expect(bridge.api!.backendStatus()).resolves.toMatchObject({ isRunning: true })
    expect(bridge.health).not.toHaveBeenCalled()
    await expect(bridge.api!.backendStatus(true)).resolves.toMatchObject({
      isRunning: true,
      healthy: true,
    })
    expect(bridge.health).toHaveBeenCalledOnce()
    expect(bridge.legacyRestart).not.toHaveBeenCalled()

    const receive = vi.fn()
    const unsubscribe = bridge.api!.onDesktopStartupPlanRequired(receive)
    const pendingBoot = Promise.withResolvers<{ success: boolean; completedStages: string[] }>()
    const plan = {
      operationId: 'late-plan',
      choices: [],
      changes: { uninstalls: [], resolved: [] },
    }
    run.mockImplementationOnce(async (_version, _initialized, progress) => {
      progress('', undefined, plan)
      return pendingBoot.promise
    })
    const late = bridge.api!.backendRestart('recovery')
    await vi.waitFor(() => expect(receive).toHaveBeenCalledOnce())
    expect(receive).toHaveBeenCalledWith(plan.operationId)
    expect(showPlan).toHaveBeenCalledOnce()
    await expect(bridge.api!.desktopStartupStatus()).resolves.toMatchObject({
      state: 'running',
      progress: [{ stage: 'dependency', startupPlan: plan }],
    })
    expect(bridge.running).toBe(false)
    bridge.running = true
    pendingBoot.resolve({ success: true, completedStages: ['backend'] })
    await expect(late).resolves.toMatchObject({ success: true })
    unsubscribe()
    expect(bridge.listeners.has('desktop-startup-plan-required')).toBe(false)

    run.mockResolvedValueOnce({ success: false, code: 'OPERATION_CANCELLED', completedStages: [] })
    await expect(bridge.api!.backendRestart('recovery')).resolves.toMatchObject({
      code: 'OPERATION_CANCELLED',
    })
    const restarts = records.mock.calls
      .map(([, event]) => event)
      .filter(event => event.name === 'backend_restart_finished')
    expect(restarts.map(event => event.props)).toMatchObject([
      { reason_kind: 'recovery', outcome: 'success' },
      { reason_kind: 'manual', outcome: 'failure' },
      { reason_kind: 'update', outcome: 'success' },
      { reason_kind: 'recovery', outcome: 'success' },
      { reason_kind: 'recovery', outcome: 'cancelled' },
    ])
  } finally {
    bridge.packaged = false
  }
})
