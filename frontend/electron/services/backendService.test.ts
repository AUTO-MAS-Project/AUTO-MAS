import { spawn } from 'child_process'
import { BrowserWindow } from 'electron'
import { EventEmitter } from 'node:events'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { BackendService } from './backendService'
import type { OwnedAutomaticApplicationExit } from './applicationExit'
import { getFluxdownInstallEnvironment } from './fluxdownInstallService'
import { InitializationService } from './initializationService'
import { activeManifest } from './operationHandoffService'
import { RUNTIME_EXECUTABLE_NAME, RUNTIME_EXE_ENV, RUNTIME_MODE_ENV } from './runtime'
import { prepareSystemResumeRecovery } from './scheduledWakeup'

// 更新准备本身由下载/预检集成测试守护；这里继续覆盖 Runtime 提交后的关闭协议。
vi.mock(
  './runtimeUpgradePreparation',
  () => /* 隔离真实升级准备和下载，保留后端服务生命周期测试关注的停止与重启行为。 */ ({
    prepareCoreUpgrade: async () => ({
      apply: async () => ({ status: 'skipped' }),
      dispose: async () => {},
    }),
    prepareRuntimeBinary: async () => ({
      apply: async () => ({ status: 'skipped' }),
      dispose: async () => {},
    }),
  })
)
vi.mock('child_process', () => ({ spawn: vi.fn() }))
// 覆盖安装检测单独由 installGuard.test.ts 覆盖；这里只控制它的结论。
const installGuard = vi.hoisted(() => ({ check: vi.fn() }))
vi.mock('./installGuard', () => ({ installBlockMessage: installGuard.check }))
const hotUpdate = vi.hoisted(() => ({ prepare: vi.fn() }))
vi.mock('./onlineHotUpdate', () => ({ prepareOnlineHotUpdate: hotUpdate.prepare }))
// 后端进程的系统创建时间只能在 Windows 上读取，这里固定返回。
const BACKEND_STARTED_AT = '2026-12-18T00:00:00.000Z'
vi.mock('./updateStaging', async importOriginal => ({
  ...(await importOriginal<typeof import('./updateStaging')>()),
  processStart: async (pid: number) => (pid === 9001 ? BACKEND_STARTED_AT : undefined),
}))
vi.mock('https', () => ({
  get: () => {
    const request = new EventEmitter()
    queueMicrotask(() => request.emit('error', new Error('offline')))
    return request
  },
}))
// 同时验证开发 Electron 与打包 Electron 的环境会显式传到 Runtime，且覆盖继承值。
const appState = vi.hoisted(() => ({ isPackaged: false, appPath: '', userData: '' }))
const metadataNetwork = vi.hoisted(() => ({ fetch: vi.fn(), setProxy: vi.fn() }))
const ipcHandlers = vi.hoisted(() => new Map<string, (...args: unknown[]) => unknown>())
const logWarning = vi.hoisted(() => vi.fn())
const lifecycleAppend = vi.hoisted(() => vi.fn<(path: string, rows: string) => Promise<void>>())
vi.mock('node:fs/promises', async importOriginal => {
  const fs = await importOriginal<typeof import('node:fs/promises')>()
  return {
    ...fs,
    mkdir: (...args: Parameters<typeof fs.mkdir>) => {
      const [path] = args
      // Keep the diagnostic-only fixture virtual: a queued mkdir must not race rmSync below.
      return typeof path === 'string' && /[/\\]auto-mas-backend-[^/\\]+[/\\]debug$/.test(path)
        ? Promise.resolve(undefined)
        : fs.mkdir(...args)
    },
    lstat: (...args: Parameters<typeof fs.lstat>) => {
      const [path] = args
      return typeof path === 'string' && path.endsWith('frontend-lifecycle.log')
        ? Promise.reject(Object.assign(new Error('virtual lifecycle log'), { code: 'ENOENT' }))
        : fs.lstat(...args)
    },
    appendFile: (...args: Parameters<typeof fs.appendFile>) => {
      const [path, rows] = args
      return typeof path === 'string' && path.endsWith('frontend-lifecycle.log')
        ? lifecycleAppend(path, String(rows))
        : fs.appendFile(...args)
    },
  }
})
vi.mock('electron', () => ({
  session: { fromPartition: () => metadataNetwork },
  ipcMain: {
    handle: (channel: string, handler: (...args: unknown[]) => unknown) =>
      ipcHandlers.set(channel, handler),
  },
  BrowserWindow: class {
    webContents = { isDestroyed: () => false, send: vi.fn() }
  },
  app: {
    get isPackaged() {
      return appState.isPackaged
    },
    getVersion: () => '5.5.0-beta.3',
    getAppPath: () => appState.appPath,
    getPath: (name: string) =>
      name === 'userData' ? appState.userData : join(dirname(appState.appPath), 'AUTO-MAS.exe'),
  },
}))
vi.mock('../utils/processManager', () => ({
  killAllRelatedProcesses: vi.fn(async () => undefined),
}))
vi.mock('./logger', () => ({
  getLogger: () => ({
    error: vi.fn(),
    warn: logWarning,
    info: vi.fn(),
    verbose: vi.fn(),
    debug: vi.fn(),
    silly: vi.fn(),
  }),
}))
// Sentry 埋点与本模块逻辑无关，直通即可。
vi.mock('./sentry', () => ({
  observeMainOperation: async (
    _name: string,
    _op: string,
    _attributes: unknown,
    operation: () => Promise<unknown>
  ) => operation(),
  recordMainCount: vi.fn(),
  recordMainDuration: vi.fn(),
}))
const { killAllRelatedProcesses } = await import('../utils/processManager')
const { getRendererEnvironmentArguments } = await import('./instanceConfig')

const spawnMock = vi.mocked(spawn)
const killAllMock = vi.mocked(killAllRelatedProcesses)

const fixturesDir = join(dirname(fileURLToPath(import.meta.url)), 'runtime', '__fixtures__')

/** 夹具由本机构建的 auto-mas-runtime.exe 真实跑出来，不是手写的。 */
function fixtureLines(name: string): string[] {
  return readFileSync(join(fixturesDir, name), 'utf8')
    .split('\n')
    .filter(line => line.trim() !== '')
    .map(line => `${line}\n`)
}

// ==================== 假子进程 ====================

class FakeReadable extends EventEmitter {
  setEncoding(): this {
    return this
  }

  feed(text: string): void {
    this.emit('data', text)
  }
}

class FakeWritable extends EventEmitter {
  readonly chunks: string[] = []
  destroyed = false
  writableEnded = false

  write(chunk: string): boolean {
    this.chunks.push(chunk)
    return true
  }
}

class FakeChild extends EventEmitter {
  readonly stdout = new FakeReadable()
  readonly stderr = new FakeReadable()
  readonly stdin = new FakeWritable()
  readonly pid = 4242
  exitCode: number | null = null
  signalCode: NodeJS.Signals | null = null
  killed = false

  kill(signal?: NodeJS.Signals): boolean {
    if (this.killed || this.exitCode !== null) return true
    this.killed = true
    this.close(null, signal ?? 'SIGTERM')
    return true
  }

  close(code: number | null, signal: NodeJS.Signals | null = null): void {
    this.exitCode = code
    this.signalCode = signal
    this.emit('close', code, signal)
    this.emit('exit', code, signal)
  }
}

/** 每次 spawn 都给一个新的假子进程：development 模式一次启动会先后 spawn 两个 Runtime。 */
function mockSpawn(): void {
  spawnMock.mockImplementation(() => new FakeChild() as never)
}

// ==================== 夹具与桩 ====================

/**
 * 用户数据根（传给 BackendService 的 appRoot）。用真实临时目录而不是常量：development 模式
 * 会在 supervise 前创建仓外的 Runtime 根目录，常量路径会把目录建到真实磁盘上。
 */
let appRoot: string
/** 模拟 Electron 的仓外 userData，隔离开发模式的 Runtime 根目录。 */
let runtimeRoot: string
// 用 node 自身路径模拟环境变量指定的开发版 Runtime。
const EXISTING_EXE = process.execPath

function createService(): BackendService {
  return new BackendService(appRoot)
}

const operationId = '01M1F6M33JFZZ7Y85BE5S849ZN'
const base = { protocol: 1, operationId, timestamp: '2026-09-01T21:20:03.442+02:00' }

function line(event: Record<string, unknown>): string {
  return `${JSON.stringify(event)}\n`
}

// 与 Runtime 侧 backend.go 公告的五项能力一致；没宣告 stdin.shutdown 时客户端不会发 shutdown。
const helloLine = line({
  ...base,
  type: 'hello',
  sequence: 1,
  runtimeVersion: 'dev',
  command: 'backend supervise',
  capabilities: ['stdin.cancel', 'state.v1', 'log.stream', 'stdin.shutdown', 'stdin.status'],
})

const runningStateLine = line({
  ...base,
  type: 'state',
  sequence: 4,
  stage: 'backend.run',
  status: 'running',
  message: '后端运行中',
  details: { baseUrl: 'http://127.0.0.1:36163', pid: 9001 },
})

const forcedWarningLine = line({
  ...base,
  type: 'warning',
  sequence: 8,
  stage: 'backend.shutdown',
  code: 'BACKEND_FORCE_TERMINATED',
  message: 'forced',
  retryable: false,
  remediation: [],
  details: {},
})

const stoppedResultLine = line({
  ...base,
  type: 'result',
  sequence: 9,
  success: true,
  code: 'OK',
  stage: 'backend.shutdown',
  status: 'stopped',
  message: '后端已停止',
  retryable: false,
  remediation: [],
  details: {},
})

/** 等第 index 次 spawn（Runtime）发生，再往那个假子进程里喂数据。 */
async function waitForSpawn(index = 0): Promise<FakeChild> {
  await vi.waitFor(() => expect(spawnMock.mock.calls.length).toBeGreaterThan(index))
  return spawnMock.mock.results[index].value as FakeChild
}

function spawnedArgs(index = 0): string[] {
  return spawnMock.mock.calls[index][1] as string[]
}

function spawnedEnv(index = 0): NodeJS.ProcessEnv {
  return (spawnMock.mock.calls[index][2] as { env: NodeJS.ProcessEnv }).env
}

/**
 * development 模式的第一次 spawn 是 `environment ensure`：用真机夹具让它成功结束，
 * 再返回随后 spawn 出来的 `backend supervise` 子进程。
 */
async function passEnvironmentEnsure(offset = 0): Promise<FakeChild> {
  const ensure = await waitForSpawn(offset)
  ensure.stdout.feed(fixtureLines('environment-ensure.ndjson').join(''))
  ensure.close(0)
  return waitForSpawn(offset + 1)
}

/**
 * managed 模式的 supervise 之前先跑两次 preparation（workspace check 与
 * bootstrap --if-needed，各 spawn 一次），用真实成功夹具让它们结束，
 * 再返回随后 spawn 出来的 backend supervise 子进程。
 */
async function passManagedPreparation(offset = 0, installedVersion?: string): Promise<FakeChild> {
  const check = await waitForSpawn(offset)
  check.stdout.feed(
    line({
      ...base,
      type: 'hello',
      sequence: 1,
      runtimeVersion: 'dev',
      command: 'workspace check',
      capabilities: [],
    }) +
      line({
        ...base,
        type: 'result',
        sequence: 2,
        success: true,
        code: 'OK',
        stage: 'workspace.check',
        status: 'succeeded',
        message: '检查完成',
        retryable: false,
        remediation: [],
        details: { healthy: installedVersion !== undefined, version: installedVersion },
      })
  )
  check.close(0)
  const bootstrap = await waitForSpawn(offset + 1)
  bootstrap.stdout.feed(fixtureLines('bootstrap-success.ndjson').join(''))
  bootstrap.close(0)
  return waitForSpawn(offset + 2)
}

const fetchMock = vi.fn()

function lifecycleRows() {
  const filename = join(appRoot, 'debug', 'frontend-lifecycle.log')
  return lifecycleAppend.mock.calls
    .filter(([path]) => path === filename)
    .flatMap(([, rows]) => rows.trimEnd().split('\n'))
}

beforeEach(() => {
  appState.isPackaged = false
  appRoot = mkdtempSync(join(tmpdir(), 'auto-mas-backend-'))
  appState.appPath = join(appRoot, 'frontend')
  appState.userData = mkdtempSync(join(tmpdir(), 'auto-mas-backend-userdata-'))
  runtimeRoot = join(appState.userData, 'auto-mas-runtime')
  spawnMock.mockReset()
  installGuard.check.mockReset()
  installGuard.check.mockResolvedValue(null)
  killAllMock.mockClear()
  vi.stubEnv('AUTO_MAS_HTTP_PORT', undefined)
  vi.stubEnv('AUTO_MAS_BACKEND_REPO', undefined)
  fetchMock.mockReset()
  logWarning.mockClear()
  lifecycleAppend.mockReset().mockResolvedValue(undefined)
  // 各用例显式构造宿主环境，验证应用环境不会被继承值覆盖。
  delete process.env.AUTO_MAS_ENV
  // 就绪时的后端版本由健康接口给出。
  // health 默认带 version 且与前端 mock 版本（5.5.0-beta.3 归一化后）一致。
  fetchMock.mockImplementation(async (url: unknown) => {
    if (String(url).endsWith('/quit/prepare')) {
      return Response.json({ prepared: true, instanceId: 'instance', preparationId: 'prepare' })
    }
    if (String(url).includes('/api/core/health')) {
      return {
        ok: true,
        json: async () => ({ ready: true, businessStatus: 'ready', version: 'v5.5.0-beta.3' }),
      }
    }
    throw new Error('connect ECONNREFUSED')
  })
  vi.stubGlobal('fetch', fetchMock)
  delete process.env[RUNTIME_MODE_ENV]
  delete process.env[RUNTIME_EXE_ENV]
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  process.argv = process.argv.filter(arg => arg !== '--connect-existing-backend')
  delete process.env[RUNTIME_MODE_ENV]
  delete process.env[RUNTIME_EXE_ENV]
  rmSync(appRoot, { recursive: true, force: true })
  rmSync(appState.userData, { recursive: true, force: true })
})

describe('Runtime 启动与退出', () => {
  beforeEach(() => {
    const resourcesPath = join(appRoot, 'resources')
    mkdirSync(resourcesPath)
    writeFileSync(join(resourcesPath, RUNTIME_EXECUTABLE_NAME), 'bundled')
    vi.stubGlobal('process', Object.create(process, { resourcesPath: { value: resourcesPath } }))
    process.env[RUNTIME_MODE_ENV] = 'development'
    process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  })

  it('安装版仅切换监督模式时，缺失随包 Runtime 不提示设置开发路径', async () => {
    appState.isPackaged = true
    rmSync(join(appRoot, 'resources', RUNTIME_EXECUTABLE_NAME))
    const result = await createService().startBackend()
    expect(result).toMatchObject({ success: false, code: 'RUNTIME_NOT_FOUND' })
    expect(result.error).not.toContain(RUNTIME_EXE_ENV)
    expect(spawnMock).not.toHaveBeenCalled()
  })

  it.each([
    ['normal', true],
    ['restart', true],
    ['normal', false],
  ] as const)('没有 renderer 时主进程接手本代自动退出 %s（认领=%s）', async (reason, claimed) => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine + runningStateLine.replace(':36163', ':49821'))
    expect(await startup).toEqual({ success: true })
    const receipt = { reason, instanceId: 'current', preparationId: 'automatic' }
    const done = Promise.withResolvers<{ success: boolean }>()
    const requestClaim = Promise.withResolvers<Response>()
    fetchMock.mockClear()
    fetchMock.mockImplementation(async (url: URL, options: RequestInit) => {
      expect(url.port).toBe('49821')
      const route = url.pathname.split('/').at(-1)
      expect(options.method).toBe('POST')
      expect(options.redirect).toBe('error')
      expect(options.headers).toMatchObject({ 'x-mas-desktop-session': expect.any(String) })
      if (route === 'pending') {
        expect(JSON.parse(String(options.body))).toEqual({})
        return Response.json({ pending: true, ...receipt })
      }
      if (route === 'claim') {
        expect(JSON.parse(String(options.body))).toEqual(receipt)
        return requestClaim.promise
      }
      throw new Error(`Unexpected route ${route}`)
    })
    vi.useFakeTimers()
    try {
      const observed = vi.fn(async (request: OwnedAutomaticApplicationExit) => {
        expect(request.receipt).toEqual(receipt)
        done.resolve(await service.stopBackendForApplicationExit(request.receipt.reason, request))
        return true
      })
      service.setAutomaticExitObserver(observed)
      await vi.advanceTimersByTimeAsync(3500)
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(observed).toHaveBeenCalledOnce()
      expect(child.stdin.chunks).toHaveLength(0)
      await vi.advanceTimersByTimeAsync(7000)
      expect(fetchMock).toHaveBeenCalledTimes(2)
      requestClaim.resolve(Response.json({ claimed }))
      if (claimed) {
        await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
        expect(JSON.parse(child.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
        child.stdout.feed(stoppedResultLine)
        child.close(0)
      }
      await expect(done.promise).resolves.toMatchObject({ success: claimed })
      expect(child.stdin.chunks).toHaveLength(claimed ? 1 : 0)
      await vi.advanceTimersByTimeAsync(3500)
      expect(observed).toHaveBeenCalledOnce()
      expect(fetchMock).toHaveBeenCalledTimes(claimed ? 2 : 3)
    } finally {
      requestClaim.resolve(Response.json({ claimed: false }))
      if (child.exitCode === null) child.close(0)
      vi.useRealTimers()
    }
  })

  it('认领响应一时丢失时重试同一凭证，只提交一次 Runtime 退出', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine + runningStateLine)
    expect(await startup).toEqual({ success: true })
    const receipt = { reason: 'restart', instanceId: 'current', preparationId: 'same' }
    let claims = 0
    fetchMock.mockImplementation(async (url: URL, options: RequestInit) => {
      if (url.pathname.endsWith('/pending')) return Response.json({ pending: true, ...receipt })
      expect(url.pathname.endsWith('/claim')).toBe(true)
      expect(JSON.parse(String(options.body))).toEqual(receipt)
      claims++
      if (claims === 1) throw new Error('claim reply lost')
      return Response.json({ claimed: true })
    })
    vi.useFakeTimers()
    try {
      const results: boolean[] = []
      const observed = vi.fn(async (request: OwnedAutomaticApplicationExit) => {
        const result = await service.stopBackendForApplicationExit(request.receipt.reason, request)
        results.push(result.success)
        return result.success
      })
      service.setAutomaticExitObserver(observed)
      await vi.advanceTimersByTimeAsync(3500)
      expect(results).toEqual([false])
      expect(child.stdin.chunks).toHaveLength(0)
      await vi.advanceTimersByTimeAsync(3500)
      expect(claims).toBe(2)
      expect(child.stdin.chunks).toHaveLength(1)
      expect(JSON.parse(child.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
      child.stdout.feed(stoppedResultLine)
      child.close(0)
      await vi.advanceTimersByTimeAsync(10000)
      expect(results).toEqual([false, true])
      expect(observed).toHaveBeenCalledTimes(2)
      expect(child.stdin.chunks).toHaveLength(1)
    } finally {
      if (child.exitCode === null) child.close(0)
      vi.useRealTimers()
    }
  })

  it.each([
    'proof',
    'current',
    'unknown',
    'wrong-pid',
    'wrong-version',
    'replacement',
    'developer-managed',
    'same-handle-B',
    'stale-A-terminal',
    'replacement-PID-missing',
  ] as const)('仅确认本代后端退出后才可直接退出或重启（%s）', async scenario => {
    appState.isPackaged = scenario !== 'developer-managed'
    process.env[RUNTIME_MODE_ENV] = 'managed'
    mockSpawn()
    const service = createService()
    const startup = service.startBackend()
    const child = await passManagedPreparation()
    const version =
      scenario === 'wrong-version' ? 'v0.1.30' : scenario === 'current' ? 'v0.1.32' : 'v0.1.31'
    child.stdout.feed(helloLine.replace('"dev"', JSON.stringify(version)) + runningStateLine)
    expect(await startup).toEqual({ success: true })
    expect(spawnedArgs(2)).toEqual(expect.arrayContaining(['--mode', 'managed']))

    if (
      scenario === 'same-handle-B' ||
      scenario === 'stale-A-terminal' ||
      scenario === 'replacement-PID-missing'
    ) {
      child.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: 6,
          stage: 'backend.restart',
          status: 'restarting',
          message: 'Fixture: relaunch inside this Runtime',
          details: {},
        }) +
          line({
            ...base,
            type: 'state',
            sequence: 7,
            stage: 'backend.run',
            status: 'running',
            message: 'Fixture: replacement ready',
            details: {
              baseUrl: 'http://127.0.0.1:36163',
              ...(scenario === 'replacement-PID-missing' ? {} : { pid: 9002 }),
            },
          }) +
          line({
            ...base,
            type: 'state',
            sequence: 8,
            stage: 'backend.run',
            status: 'running',
            message: 'Fixture: old status snapshot',
            details: { baseUrl: 'http://127.0.0.1:36163', pid: 9001, commandId: operationId },
          })
      )
    }

    if (scenario !== 'unknown') {
      child.stdout.feed(
        line({
          ...base,
          type: 'result',
          sequence: 9,
          success: false,
          code: 'BACKEND_EXITED_UNEXPECTEDLY',
          stage: 'backend.run',
          status: 'failed',
          message: 'Fixture: exact backend exited',
          retryable: false,
          remediation: [],
          details: {
            pid: scenario === 'wrong-pid' ? 7777 : scenario === 'same-handle-B' ? 9002 : 9001,
            exitCode: 1,
          },
        })
      )
      expect(service.localWindowExitProof()).toBeUndefined()
    }
    child.close(50)
    if (scenario === 'current' || scenario === 'developer-managed') {
      await vi.waitFor(() => expect(typeof service.localWindowExitProof()).toBe('symbol'))
      fetchMock.mockClear()
      expect(
        (await service.stopBackendForApplicationExit('restart', undefined, 'default', true)).success
      ).toBe(true)
      expect(fetchMock).not.toHaveBeenCalled()
      return
    }
    if (scenario === 'proof' || scenario === 'replacement' || scenario === 'same-handle-B') {
      await vi.waitFor(() => expect(typeof service.localWindowExitProof()).toBe('symbol'))
    } else {
      await new Promise<void>(resolve => setImmediate(resolve))
      expect(service.localWindowExitProof()).toBeUndefined()
      if (scenario === 'unknown') {
        expect(typeof service.localWindowExitProof(true)).toBe('symbol')
        expect(
          (await service.stopBackendForApplicationExit('restart', undefined, 'default', true))
            .success
        ).toBe(false)
      }
      return
    }
    const proof = service.localWindowExitProof()!
    if (scenario === 'replacement') {
      const next = service.startBackend()
      expect(service.reserveLocalWindowExit(proof)).toBe(false)
      const newer = await passManagedPreparation(3)
      newer.stdout.feed(helloLine + runningStateLine.replace(':36163', ':49821'))
      expect(await next).toEqual({ success: true })
      expect(service.reserveLocalWindowExit(proof)).toBe(false)
      expect(newer.stdin.chunks).toHaveLength(0)
      newer.close(0)
    } else {
      fetchMock.mockClear()
      expect(service.reserveLocalWindowExit(proof)).toBe(true)
      expect(service.reserveLocalWindowExit(proof)).toBe(false)
      await expect(service.startBackend()).resolves.toMatchObject({ success: false })
      expect(fetchMock).not.toHaveBeenCalled()
      expect(child.stdin.chunks).toHaveLength(0)
      expect(spawnMock).toHaveBeenCalledTimes(3)
    }
  })

  it.each([
    'verified-preflight',
    'generic-failure',
    'other-pid',
    'missing-exit-code',
    'status-snapshot',
    'unexpected-restart-pid',
    'replacement-running',
    'replacement-spawn-status',
    'mixed-child-diagnostics',
    'wrong-supervisor-exit-code',
    'interrupted-supervisor',
    'wrong-running-operation',
    'wrong-restart-operation',
    'wrong-result-operation',
    'missing-result-operation',
    'correlated-result',
    'wrong-terminal-status',
  ] as const)('同一 Runtime 重启前检失败只接受可验证的旧进程退出事实（%s）', async scenario => {
    appState.isPackaged = true
    process.env[RUNTIME_MODE_ENV] = 'managed'
    mockSpawn()
    const service = createService()
    const onExit = vi.fn()
    service.setPreviewOwnerExitObserver(onExit)
    const startup = service.startBackend()
    const runtime = await passManagedPreparation()
    const foreignOperation = operationId.replace(/N$/, 'P')
    const firstRunning =
      scenario === 'wrong-running-operation'
        ? runningStateLine.replace(operationId, foreignOperation)
        : runningStateLine
    runtime.stdout.feed(helloLine.replace('"dev"', '"v0.1.31"') + firstRunning)
    expect(await startup).toEqual({ success: true })

    runtime.stdout.feed(
      line({
        ...base,
        type: 'state',
        sequence: 5,
        operationId: scenario === 'wrong-restart-operation' ? foreignOperation : operationId,
        stage: 'backend.restart',
        status: 'restarting',
        message: 'Fixture: backing process reaped before restart',
        details:
          scenario === 'status-snapshot'
            ? { controlCommandId: operationId, pid: 9001 }
            : scenario === 'unexpected-restart-pid'
              ? { pid: 9001 }
              : {},
      })
    )
    if (scenario === 'replacement-running') {
      runtime.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: 6,
          stage: 'backend.run',
          status: 'running',
          message: 'Fixture: replacement already running',
          details: { pid: 9002, baseUrl: 'http://127.0.0.1:36163' },
        })
      )
    }
    if (scenario === 'verified-preflight' || scenario === 'replacement-spawn-status') {
      runtime.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: 7,
          stage: 'backend.restart',
          status: 'restarting',
          message: 'Fixture: correlated status while restarting',
          details: {
            controlCommandId: operationId,
            ...(scenario === 'replacement-spawn-status' ? { pid: 9002 } : {}),
          },
        })
      )
    }
    runtime.stdout.feed(
      line({
        ...base,
        type: 'result',
        sequence: 9,
        operationId:
          scenario === 'missing-result-operation'
            ? undefined
            : scenario === 'wrong-result-operation'
              ? foreignOperation
              : operationId,
        success: false,
        code: 'BACKEND_RESTART_FAILED',
        stage: 'backend.restart',
        status: scenario === 'wrong-terminal-status' ? 'failed' : 'backend_failed',
        message: 'Fixture: restart aborted',
        retryable: true,
        remediation: [],
        details: {
          pid: scenario === 'other-pid' ? 7777 : 9001,
          ...(scenario === 'missing-exit-code' ? {} : { exitCode: 1 }),
          ...(scenario === 'generic-failure'
            ? {}
            : { field: 'environment', reason: 'read_failed' }),
          ...(scenario === 'mixed-child-diagnostics' ? { previousPid: 9001 } : {}),
          ...(scenario === 'correlated-result' ? { controlCommandId: '' } : {}),
        },
      })
    )
    expect(service.localWindowExitProof()).toBeUndefined()
    if (scenario === 'interrupted-supervisor') runtime.close(null, 'SIGTERM')
    else runtime.close(scenario === 'wrong-supervisor-exit-code' ? 50 : 60)
    if (scenario === 'verified-preflight') {
      await vi.waitFor(() => expect(onExit).toHaveBeenCalled())
      await vi.waitFor(() => expect(typeof service.localWindowExitProof()).toBe('symbol'))
      await vi.waitFor(() => expect(lifecycleRows().join('\n')).toContain('backend_exit_verified'))
      const line = lifecycleRows().find(message => message.includes('backend_exit_verified'))
      expect(line).toContain('"outcome":"restart_failed_before_spawn"')
      expect(line).toContain('"managedRootPid":9001')
      expect(line).toContain('"managedRootExitCode":1')
      expect(line).not.toContain(operationId)
      fetchMock.mockClear()
      expect(service.reserveLocalWindowExit(service.localWindowExitProof()!)).toBe(true)
      expect(fetchMock).not.toHaveBeenCalled()
    } else {
      await new Promise<void>(resolve => setImmediate(resolve))
      expect(service.localWindowExitProof()).toBeUndefined()
      expect(lifecycleRows().join('\n')).not.toContain('backend_exit_verified')
    }
    expect(runtime.stdin.chunks).toHaveLength(0)
    expect(spawnMock).toHaveBeenCalledTimes(3)
  })

  it.each([
    ['v0.1.31', true],
    ['0.1.31', true],
    ['v0.1.30', false],
    ['dev', false],
  ] as const)(
    'Runtime %s 自发重启时按最低版本要求释放预览窗口（%s）',
    async (version, expected) => {
      appState.isPackaged = true
      process.env[RUNTIME_MODE_ENV] = 'managed'
      mockSpawn()
      const service = createService()
      const onExit = vi.fn()
      service.setPreviewOwnerExitObserver(onExit)
      const startup = service.startBackend()
      const runtime = await passManagedPreparation()
      runtime.stdout.feed(helloLine.replace('"dev"', `"${version}"`) + runningStateLine)
      expect(await startup).toEqual({ success: true })

      runtime.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: 5,
          operationId,
          stage: 'backend.restart',
          status: 'restarting',
          message: 'Fixture: backing process reaped before restart',
          details: {},
        })
      )
      await new Promise<void>(resolve => setImmediate(resolve))
      expect(onExit).toHaveBeenCalledTimes(expected ? 1 : 0)
      runtime.close(50)
    }
  )

  it.each([
    'before-spawn',
    'runtime-not-found',
    'ambiguous-spawn',
    'contradictory-preflight',
    'unknown-supervisor',
  ] as const)('仅有可核实的未启动事实才保留前次退出凭证（%s）', async scenario => {
    appState.isPackaged = true
    process.env[RUNTIME_MODE_ENV] = 'managed'
    const pinnedHello = helloLine.replace('"dev"', '"v0.1.31"')
    mockSpawn()
    const service = createService()
    const startup = service.startBackend()
    const old = await passManagedPreparation()
    old.stdout.feed(pinnedHello + runningStateLine)
    expect(await startup).toEqual({ success: true })
    old.stdout.feed(
      line({
        ...base,
        type: 'result',
        sequence: 9,
        success: false,
        code: 'BACKEND_EXITED_UNEXPECTEDLY',
        stage: 'backend.run',
        status: 'failed',
        message: 'Fixture: original backend exited',
        retryable: false,
        remediation: [],
        details: { pid: 9001, exitCode: 1 },
      })
    )
    old.close(50)
    await vi.waitFor(() => expect(typeof service.localWindowExitProof()).toBe('symbol'))
    const previous = service.localWindowExitProof()!

    const recovery = service.startBackend()
    expect(service.reserveLocalWindowExit(previous)).toBe(false)
    const newer = await passManagedPreparation(3)
    expect(service.localWindowExitProof()).toBeUndefined()
    if (scenario === 'runtime-not-found') {
      newer.emit(
        'error',
        Object.assign(new Error('fixture: supervisor executable missing'), { code: 'ENOENT' })
      )
    } else {
      newer.stdout.feed(pinnedHello)
    }
    if (scenario === 'contradictory-preflight') {
      newer.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: 3,
          stage: 'backend.spawn',
          status: 'starting_backend',
          message: 'Fixture: a child has already been started',
          details: {},
        })
      )
    }
    if (scenario !== 'unknown-supervisor' && scenario !== 'runtime-not-found') {
      const ambiguous = scenario === 'ambiguous-spawn'
      newer.stdout.feed(
        line({
          ...base,
          type: 'result',
          sequence: 9,
          success: false,
          code: ambiguous ? 'BACKEND_SPAWN_FAILED' : 'UNSUPPORTED_MODE',
          stage: 'backend.spawn',
          status: 'failed',
          message: 'Fixture: failed Runtime launch',
          retryable: false,
          remediation: [],
          details: ambiguous ? {} : { reason: 'deferred_start_unsupported' },
        })
      )
    }
    newer.close(50)
    await expect(recovery).resolves.toMatchObject({ success: false })

    if (scenario === 'before-spawn' || scenario === 'runtime-not-found') {
      expect(service.localWindowExitProof()).toBe(previous)
      expect(service.reserveLocalWindowExit(previous)).toBe(true)
    } else {
      expect(service.localWindowExitProof()).toBeUndefined()
      expect(service.reserveLocalWindowExit(previous)).toBe(false)
    }
    expect(newer.stdin.chunks).toHaveLength(0)
  })

  it('旧前端轮询凭证不能关掉替换后的 Runtime', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const old = await passEnvironmentEnsure()
    old.stdout.feed(helloLine + runningStateLine)
    expect(await startup).toEqual({ success: true })
    const first = Promise.withResolvers<OwnedAutomaticApplicationExit>()
    fetchMock.mockResolvedValueOnce(
      Response.json({ pending: true, reason: 'restart', instanceId: 'old', preparationId: 'stale' })
    )
    vi.useFakeTimers()
    try {
      service.setAutomaticExitObserver(async request => {
        first.resolve(request)
        return true
      })
      await vi.advanceTimersByTimeAsync(3500)
      const oldRequest = await first.promise
      old.stdout.feed(stoppedResultLine)
      old.close(0)
      await vi.advanceTimersByTimeAsync(0)
      const next = service.startBackend()
      const current = await passEnvironmentEnsure(2)
      try {
        current.stdout.feed(helloLine + runningStateLine.replace(':36163', ':49821'))
        expect(await next).toEqual({ success: true })
        fetchMock.mockClear()
        await expect(
          service.stopBackendForApplicationExit('restart', oldRequest)
        ).resolves.toMatchObject({
          success: false,
        })
        expect(fetchMock).not.toHaveBeenCalled()
        expect(current.stdin.chunks).toHaveLength(0)
        expect(service.getRuntimeApiEndpoints()?.local).toBe('http://127.0.0.1:49821')
      } finally {
        current.close(0)
      }
    } finally {
      if (old.exitCode === null) old.close(0)
      vi.useRealTimers()
    }
  })

  it('备份未结束时等待原后端，取得退出凭证后才关停一次', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine + runningStateLine.replace(':36163', ':49821'))
    await startup
    const wait = Promise.withResolvers<boolean>()
    service.waitForBackupOnQuit = vi.fn(() => wait.promise)
    fetchMock.mockResolvedValueOnce(Response.json({ prepared: false, code: 'backup_in_progress' }))
    const closing = service.stopBackendForApplicationExit('normal')
    await vi.waitFor(() => expect(service.waitForBackupOnQuit).toHaveBeenCalled())
    expect(service.stopBackendForApplicationExit('normal')).toBe(closing)
    expect(child.stdin.chunks).toHaveLength(0)
    wait.resolve(true)
    await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
    child.stdout.feed(stoppedResultLine)
    child.close(0)
    await expect(closing).resolves.toEqual({ success: true })
  })

  it('验证退出凭证后才发 Runtime shutdown；预检失败可重试，同原因只预检一次', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine + runningStateLine.replace(':36163', ':49821'))
    expect(await startup).toEqual({ success: true })
    fetchMock.mockClear()
    fetchMock.mockResolvedValueOnce(
      Response.json({ prepared: false, code: 'session_close_unverified' })
    )

    await expect(service.stopBackendForApplicationExit('normal')).resolves.toMatchObject({
      success: false,
    })
    expect(child.stdin.chunks).toHaveLength(0)
    expect(child.killed).toBe(false)
    expect(service.getRuntimeApiEndpoints()?.local).toBe('http://127.0.0.1:49821')

    const prepared = Promise.withResolvers<Response>()
    fetchMock.mockReturnValueOnce(prepared.promise)
    const closing = service.stopBackendForApplicationExit('restart')
    expect(service.stopBackendForApplicationExit('restart')).toBe(closing)
    await expect(service.stopBackendForApplicationExit('normal')).resolves.toMatchObject({
      success: false,
    })
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      'http://127.0.0.1:49821/internal/execution-session/quit/prepare'
    )
    expect(fetchMock.mock.calls[1][1]).toMatchObject({
      method: 'POST',
      redirect: 'error',
      headers: { 'x-mas-desktop-session': expect.any(String) },
      body: JSON.stringify({ reason: 'restart', logoffSessions: false }),
    })
    expect(child.stdin.chunks).toHaveLength(0)
    prepared.resolve(Response.json({ prepared: true, instanceId: 'i', preparationId: 'p' }))
    await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
    expect(JSON.parse(child.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
    child.stdout.feed(stoppedResultLine)
    child.close(0)
    await expect(closing).resolves.toEqual({ success: true })
    // 安装器交接一次仍在进行时，不允许迟到的 WebSocket 恢复重新拉起后端。
    await expect(service.restartBackend()).resolves.toMatchObject({ success: false })
    await expect(service.startBackend()).resolves.toMatchObject({ success: false })
    expect(spawnMock).toHaveBeenCalledTimes(2)
    expect(killAllMock).not.toHaveBeenCalled()
  })

  it('退出预检已确认时日志写入挂起也不耽误 Runtime shutdown', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine + runningStateLine)
    expect(await startup).toEqual({ success: true })
    const file = Promise.withResolvers<void>()
    lifecycleAppend.mockImplementation(async (_, rows) => {
      if (rows.includes('"event":"exit_preflight_requested"')) await file.promise
    })
    const receipt = Promise.withResolvers<Response>()
    fetchMock.mockReturnValueOnce(receipt.promise)
    try {
      const quitting = service.stopBackendForApplicationExit('normal')
      await vi.waitFor(() =>
        expect(lifecycleRows().join('\n')).toContain('exit_preflight_requested')
      )
      expect(child.stdin.chunks).toHaveLength(0)
      receipt.resolve(
        Response.json({
          prepared: true,
          instanceId: 'private-instance',
          preparationId: 'private-receipt',
        })
      )
      await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
      expect(JSON.parse(child.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
      child.stdout.feed(stoppedResultLine)
      child.close(0)
      await expect(quitting).resolves.toEqual({ success: true })
      expect(lifecycleRows().join('\n')).not.toContain('prepared_exit_stopped')
    } finally {
      file.resolve()
      receipt.resolve(Response.json({ prepared: false }))
      if (child.exitCode === null) child.close(0)
    }
    await vi.waitFor(() => expect(lifecycleRows().join('\n')).toContain('prepared_exit_stopped'))
    expect(lifecycleRows().join('\n')).not.toMatch(/private-(instance|receipt)/)
  })

  it.each([true, false])(
    '上一代已预检停止不能掩盖新 Runtime 未结束（可验证=%s）',
    async newerStops => {
      const service = createService()
      mockSpawn()
      const initial = service.startBackend()
      const old = await passEnvironmentEnsure()
      old.stdout.feed(helloLine + runningStateLine)
      expect(await initial).toEqual({ success: true })
      const first = service.stopBackend()
      await vi.waitFor(() => expect(old.stdin.chunks).toHaveLength(1))
      old.stdout.feed(stoppedResultLine)
      old.close(0)
      expect(await first).toEqual({ success: true })

      const starting = service.startBackend()
      const newer = await passEnvironmentEnsure(2)
      newer.stdout.feed(helloLine)
      await new Promise<void>(resolve => setImmediate(resolve))
      vi.useFakeTimers()
      try {
        if (!newerStops) vi.spyOn(newer, 'kill').mockReturnValue(false)
        const second = service.stopBackendForApplicationExit('normal')
        let finished = false
        void second.then(() => {
          finished = true
        })
        await vi.waitFor(() => expect(newer.stdin.chunks).toHaveLength(1))
        expect(finished).toBe(false)
        if (newerStops) {
          newer.stdout.feed(stoppedResultLine)
          newer.close(0)
        } else {
          await vi.advanceTimersByTimeAsync(127_000)
        }
        await expect(second).resolves.toMatchObject({ success: newerStops })
      } finally {
        if (newer.exitCode === null) newer.close(0)
        vi.useRealTimers()
        await starting
      }
    }
  )

  it('leaves active operation records for the caller that owns startup handoff', async () => {
    const active = join(runtimeRoot, 'runtime-state', 'operations', 'active.json')
    mkdirSync(dirname(active), { recursive: true })
    writeFileSync(active, 'pending handoff')
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const backend = await passEnvironmentEnsure()
    backend.stdout.feed(helloLine + runningStateLine)
    expect(await startup).toEqual({ success: true })
    expect(readFileSync(active, 'utf8')).toBe('pending handoff')
    backend.stdout.feed(stoppedResultLine)
    backend.close(0)
  })

  it('停下待结算的候选需先预检，预检失败不发送 shutdown，确认后仍可同一操作重启', async () => {
    const service = createService()
    mockSpawn()
    fetchMock.mockImplementation(async () =>
      Response.json({
        version: 'v5.5.0-beta.3',
        backgroundStatus: 'ready',
        businessStatus: 'ready',
      })
    )
    const startup = service.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, true)
    const child = await waitForSpawn()
    const deferredState =
      helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
      line({
        ...base,
        type: 'state',
        sequence: 3,
        stage: 'backend.run',
        status: 'running',
        message: 'core ready',
        details: { baseUrl: 'http://127.0.0.1:49821', startupActivation: 'pending' },
      })
    child.stdout.feed(deferredState)
    expect(await startup).toEqual({ success: true })
    fetchMock.mockClear()
    fetchMock.mockResolvedValueOnce(Response.json({ prepared: false }))
    const blocked = service.stopForHandoff().catch((error: unknown) => error)
    const confirmed = Promise.withResolvers<Response>()
    const receipt = Response.json({
      prepared: true,
      instanceId: 'instance',
      preparationId: 'prepare',
    })
    let stopped: Promise<unknown> | undefined
    try {
      await new Promise<void>(resolve => setImmediate(resolve))
      expect(fetchMock).toHaveBeenCalledWith(
        expect.objectContaining({
          href: 'http://127.0.0.1:49821/internal/execution-session/quit/prepare',
        }),
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ reason: 'normal', logoffSessions: false }),
        })
      )
      await expect(blocked).resolves.toMatchObject({ message: '无法确认桌面分身已安全收尾' })
      expect(child.stdin.chunks).toHaveLength(0)
      expect(service.getStatus().isRunning).toBe(true)

      fetchMock.mockReturnValueOnce(confirmed.promise)
      const quit = service.stopForHandoff()
      stopped = quit.catch((error: unknown) => error)
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
      expect(child.stdin.chunks).toHaveLength(0)
      confirmed.resolve(receipt)
      await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
      expect(JSON.parse(child.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
      child.stdout.feed(stoppedResultLine)
      child.close(0)
      await expect(quit).resolves.toEqual({ success: true })

      const retry = service.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, true)
      const next = await waitForSpawn(1)
      next.stdout.feed(deferredState)
      expect(await retry).toEqual({ success: true })
      expect(next.stdin.chunks).toHaveLength(0)
      next.stdout.feed(stoppedResultLine)
      next.close(0)
    } finally {
      confirmed.resolve(receipt)
      if (child.exitCode === null) child.close(0)
      await blocked
      await stopped
    }
  })

  it('整包升级绑定同一监督句柄最后一次 running 的 Python PID，先锁存更新原因再请求正常退出', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const backend = await passEnvironmentEnsure()
    backend.stdout.feed(helloLine + runningStateLine)
    expect(await startup).toEqual({ success: true })
    expect(service.upgradeBackendPid).toBe(9001)
    backend.stdout.feed(
      line({
        ...JSON.parse(runningStateLine),
        sequence: 5,
        details: { baseUrl: 'http://127.0.0.1:36163', pid: 9002 },
      })
    )
    expect(service.upgradeBackendPid).toBe(9002)
    const request = vi.fn(async () => Response.json({ code: 200, status: 'success' }))
    vi.stubGlobal('fetch', request)
    await expect(service.stopForUpgrade(9001, 'lease-1')).rejects.toThrow(/变化/)
    expect(request).not.toHaveBeenCalled()
    await service.requestHandoffControl('change-drain')
    expect(request).toHaveBeenCalledWith(
      expect.objectContaining({ pathname: '/api/core/change-drain' }),
      expect.objectContaining({
        method: 'GET',
        body: undefined,
        redirect: 'error',
        headers: expect.objectContaining({ 'X-Mas-Desktop-Session': expect.any(String) }),
      })
    )
    const stopped = service.stopForUpgrade(9002, 'lease-2')
    await vi.waitFor(() => expect(backend.stdin.chunks).toHaveLength(1))
    expect(request).toHaveBeenLastCalledWith(
      expect.objectContaining({ pathname: '/api/core/change-drain/prepare-update-exit' }),
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ leaseId: 'lease-2' }),
        headers: expect.objectContaining({ 'X-Mas-Desktop-Session': expect.any(String) }),
      })
    )
    backend.stdout.feed(stoppedResultLine)
    backend.close(0)
    await stopped
    expect(() => service.upgradeBackendPid).toThrow(/无法确认/)
  })

  it.each(['change_not_drained', 'change_in_progress', 'exit_pending', 'non_json', 'forced'])(
    '整包关停只在明确未退出时允许恢复：%s',
    async mode => {
      const service = createService()
      mockSpawn()
      const startup = service.startBackend()
      const backend = await passEnvironmentEnsure()
      backend.stdout.feed(helloLine + runningStateLine)
      await startup
      vi.stubGlobal('fetch', async () =>
        mode === 'forced'
          ? Response.json({ code: 200, status: 'success' })
          : mode === 'non_json'
            ? new Response('not JSON', { status: 409 })
            : Response.json({ detail: { reason: mode } }, { status: 409 })
      )
      const stop = expect(service.stopForUpgrade(9001, 'lease-1')).rejects
      const stopped =
        mode === 'forced'
          ? stop.toThrow(/forced/)
          : stop.toMatchObject({
              code: 'CLOSE_REFUSED',
              canSafelyResume: mode === 'change_not_drained' || mode === 'change_in_progress',
            })
      if (mode === 'forced') {
        await vi.waitFor(() => expect(backend.stdin.chunks).toHaveLength(1))
        backend.stdout.feed(
          line({
            ...base,
            type: 'warning',
            sequence: 8,
            stage: 'backend.shutdown',
            code: 'BACKEND_FORCE_TERMINATED',
            message: 'forced',
            retryable: false,
            remediation: [],
            details: {},
          })
        )
      } else {
        await stopped
        expect(backend.stdin.chunks).toHaveLength(0)
      }
      backend.stdout.feed(stoppedResultLine)
      backend.close(0)
      await stopped
    }
  )

  it.each([true, false])(
    '在线变更按声明的能力发送单次关闭时限，强杀后允许首次重启（扩展 %s）',
    async supported => {
      const service = createService()
      mockSpawn()
      const startup = service.startBackend()
      const child = await passEnvironmentEnsure()
      const hello = JSON.parse(helloLine)
      if (supported) hello.capabilities.push('stdin.shutdown.timeout')
      child.stdout.feed(line(hello) + runningStateLine)
      expect(await startup).toEqual({ success: true })
      fetchMock.mockResolvedValueOnce(Response.json({ code: 200, status: 'success' }))
      vi.useFakeTimers()
      try {
        const stopped = expect(
          service.stopForUpgrade(9001, 'lease-1', { shutdownTimeoutSeconds: 120 })
        ).rejects.toMatchObject({ code: 'BACKEND_FORCE_TERMINATED' })
        await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
        const request = JSON.parse(child.stdin.chunks[0])
        expect(request.shutdownTimeoutSeconds).toBe(supported ? 120 : undefined)
        // 两轮清树和后端事务清理都可能耗尽时限，终态抵达前不能杀监督器。
        await vi.advanceTimersByTimeAsync(supported ? 214_000 : 124_000)
        expect(child.killed).toBe(false)
        child.stdout.feed(forcedWarningLine + stoppedResultLine)
        child.close(0)
        await stopped
      } finally {
        vi.useRealTimers()
      }
      expect(typeof service.localWindowExitProof()).toBe('symbol')
      fetchMock.mockClear()
      // 同一实例不能再给安装器提供正常停机凭证。
      expect((await service.stopBackendForApplicationExit('normal')).success).toBe(false)
      expect(
        (await service.stopBackendForApplicationExit('restart', undefined, 'default', true)).success
      ).toBe(true)
      expect(fetchMock).not.toHaveBeenCalled()
      expect(child.stdin.chunks).toHaveLength(1)
    }
  )

  it.each(['normal', 'restart'] as const)(
    '首次主动 %s 时发生强杀，直接完成用户请求',
    async reason => {
      const desktop = new InitializationService(appRoot)
      const service = desktop.getBackendService()
      mockSpawn()
      const startup = service.startBackend()
      const child = await passEnvironmentEnsure()
      child.stdout.feed(helloLine + runningStateLine)
      expect(await startup).toEqual({ success: true })
      const quit = desktop.stopDesktopStartup(true, reason, undefined, true)
      await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
      expect((await service.stopBackendForApplicationExit(reason)).success).toBe(false)
      expect(JSON.parse(child.stdin.chunks[0])).not.toHaveProperty('shutdownTimeoutSeconds')
      child.stdout.feed(forcedWarningLine + stoppedResultLine)
      child.close(0)
      await expect(quit).resolves.toBeUndefined()
      expect(child.stdin.chunks).toHaveLength(1)
    }
  )

  it('rejects forced termination as a handoff shutdown even with a successful Runtime result', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startBackend()
    const backend = await passEnvironmentEnsure()
    backend.stdout.feed(helloLine + runningStateLine)
    expect(await startup).toEqual({ success: true })
    const stopped = expect(service.stopForHandoff()).rejects.toMatchObject({
      code: 'BACKEND_FORCE_TERMINATED',
      failedStage: 'backend.shutdown',
    })
    await vi.waitFor(() => expect(backend.stdin.chunks).toHaveLength(1))
    backend.stdout.feed(forcedWarningLine + stoppedResultLine)
    backend.close(0)
    await stopped
  })

  it.each(['failed', 'forced', 'unknown'])(
    '拒绝把异常终态 %s 作为正常停机，重复请求仍失败',
    async termination => {
      const service = createService()
      mockSpawn()
      const startup = service.startBackend()
      const child = await passEnvironmentEnsure()
      child.stdout.feed(helloLine + runningStateLine)
      expect(await startup).toEqual({ success: true })
      if (termination === 'unknown') {
        child.close(1)
        await vi.waitFor(() => expect(service.getStatus().isRunning).toBe(false))
      } else {
        const stopping = service.stopBackend()
        await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
        if (termination === 'forced')
          child.stdout.feed(
            line({
              ...base,
              type: 'warning',
              sequence: 8,
              stage: 'backend.shutdown',
              code: 'BACKEND_FORCE_TERMINATED',
              message: 'forced',
              retryable: false,
              remediation: [],
              details: {},
            }) + stoppedResultLine
          )
        else
          child.stdout.feed(
            line({
              ...JSON.parse(stoppedResultLine),
              success: false,
              code: 'BACKEND_SHUTDOWN_FAILED',
              status: 'failed',
            })
          )
        child.close(termination === 'forced' ? 0 : 1)
        expect(await stopping).toMatchObject({ success: false, termination, processExited: true })
      }
      expect(await service.stopBackend()).toMatchObject({
        success: false,
        termination,
        processExited: true,
      })
    }
  )

  it('rejects a handoff boot without deferred automatic business', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, false)
    const candidate = await waitForSpawn()
    candidate.stdout.feed(helloLine + runningStateLine)
    await vi.waitFor(() => expect(candidate.stdin.chunks).toHaveLength(1))
    expect(JSON.parse(candidate.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
    candidate.stdout.feed(stoppedResultLine)
    candidate.close(0)
    expect(await startup).toMatchObject({
      success: false,
      error: expect.stringContaining('后端未确认自动业务延迟放行'),
    })
  })

  it('preserves candidate startup failure when cleanup force-terminates a stuck candidate', async () => {
    const service = createService()
    mockSpawn()
    const startup = service.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, false)
    const candidate = await waitForSpawn()
    candidate.stdout.feed(helloLine + runningStateLine)
    await vi.waitFor(() => expect(candidate.stdin.chunks).toHaveLength(1))
    expect(JSON.parse(candidate.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
    candidate.stdout.feed(
      line({
        ...base,
        type: 'warning',
        sequence: 8,
        stage: 'backend.shutdown',
        code: 'BACKEND_FORCE_TERMINATED',
        message: 'forced candidate cleanup',
        retryable: false,
        remediation: [],
        details: {},
      }) + stoppedResultLine
    )
    candidate.close(0)
    expect(await startup).toMatchObject({
      success: false,
      error: expect.stringContaining('后端未确认自动业务延迟放行'),
    })
  })

  it('returns the business failure to startup repair only after stopping the candidate', async () => {
    const service = createService()
    mockSpawn()
    const businessFailure = {
      stage: 'plugin_load',
      code: 'BUSINESS_REQUIRED_PLUGIN_MISSING',
      message: '必需插件未加载',
      missingPackages: [{ packageName: 'auto-mas-test' }],
    }
    const commit = 'a'.repeat(40)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        Response.json({
          version: 'v5.5.0-beta.3',
          commit,
          backgroundStatus: 'ready',
          businessStatus: 'failed',
          businessFailure,
        })
      )
    )
    const startup = service.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, false, {
      expectedCommit: commit,
    })
    const candidate = await waitForSpawn()
    candidate.stdout.feed(
      helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
        line({
          ...base,
          type: 'state',
          sequence: 3,
          stage: 'backend.run',
          status: 'running',
          message: 'core ready',
          details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
        })
    )
    await vi.waitFor(() => expect(candidate.stdin.chunks).toHaveLength(1))
    expect(JSON.parse(candidate.stdin.chunks[0])).toMatchObject({ command: 'shutdown' })
    candidate.stdout.feed(stoppedResultLine)
    candidate.close(0)
    expect(await startup).toMatchObject({ success: false, businessFailure })
    expect(service.getStatus().isRunning).toBe(false)
  })

  it.each(['direct', 'active', 'pending'])(
    '交接放行核对同一实例，普通启动不得提前放行，确认状态 %s',
    async mode => {
      const service = createService()
      mockSpawn()
      vi.stubGlobal(
        'fetch',
        vi.fn(async () =>
          Response.json({
            version: 'v5.5.0-beta.3',
            backgroundStatus: 'ready',
            businessStatus: 'ready',
          })
        )
      )
      const startup = service.startForHandoff({ AUTO_MAS_OPERATION_ID: operationId }, false)
      const candidate = await waitForSpawn()
      candidate.stdout.feed(
        helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
          line({
            ...base,
            type: 'state',
            sequence: 3,
            stage: 'backend.run',
            status: 'running',
            message: 'core ready',
            details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
          })
      )
      expect(await startup).toEqual({ success: true })

      expect(await service.startBackend()).toMatchObject({
        success: false,
        error: expect.stringContaining('受管操作等待结算确认'),
      })
      expect(candidate.stdin.chunks).toHaveLength(0)

      vi.useFakeTimers()
      const activated = service.activateAfterHandoff()
      await vi.advanceTimersByTimeAsync(1)
      expect(candidate.stdin.chunks.join('')).toContain('"command":"activate"')
      if (mode !== 'direct') {
        await vi.advanceTimersByTimeAsync(10000)
        const commands = () => candidate.stdin.chunks.map(c => JSON.parse(c).command)
        expect(commands().at(-1)).toBe('status')
        candidate.stdout.feed(
          line({
            ...base,
            type: 'state',
            sequence: 4,
            stage: 'backend.run',
            status: 'running',
            message: mode,
            details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: mode },
          })
        )
        await vi.advanceTimersByTimeAsync(1)
        expect(commands().filter(c => c === 'activate')).toHaveLength(mode === 'pending' ? 2 : 1)
      }
      vi.useRealTimers()
      candidate.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: mode === 'direct' ? 4 : 5,
          stage: 'backend.run',
          status: 'running',
          message: 'active',
          details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'active' },
        })
      )
      await activated
      candidate.stdout.feed(stoppedResultLine)
      candidate.close(0)
    }
  )

  it.each([
    [false, 'development', undefined, '36164'],
    [true, 'managed', undefined, '36163'],
    [false, 'development', '36184', '36184'],
  ] as const)(
    '应用环境决定端口，端点采纳就绪事件：%s',
    async (isPackaged, mode, port, expectedPort) => {
      appState.isPackaged = isPackaged
      process.env[RUNTIME_MODE_ENV] = mode
      vi.stubEnv('AUTO_MAS_HTTP_PORT', port)
      if (mode === 'managed') {
        const manifest = activeManifest(appRoot)
        const previousRepair = readFileSync(
          new URL('../../../docs/fixtures/operation-handoff/query-incomplete.json', import.meta.url)
        )
        mkdirSync(dirname(manifest), { recursive: true })
        writeFileSync(manifest, previousRepair)
      }
      const service = createService()
      mockSpawn()

      const pending = service.startBackend()
      const child =
        mode === 'managed' ? await passManagedPreparation() : await passEnvironmentEnsure()
      child.stdout.feed(helloLine)
      child.stdout.feed(
        line({
          ...base,
          type: 'state',
          sequence: 2,
          stage: 'backend.health',
          status: 'running',
          details: { baseUrl: 'http://127.0.0.1:1' },
        }) +
          line({
            ...base,
            type: 'state',
            sequence: 3,
            stage: 'backend.run',
            status: 'running',
            details: {},
          })
      )
      await new Promise<void>(resolve => setImmediate(resolve))
      expect(service.getRuntimeApiEndpoints()).toBeNull()
      expect(service.getStatus().isRunning).toBe(false)
      expect(fetchMock).not.toHaveBeenCalled()
      child.stdout.feed(runningStateLine)
      const result = await pending

      expect(result).toEqual({ success: true })
      const superviseIndex = mode === 'managed' ? 2 : 1
      expect(spawnMock).toHaveBeenCalledTimes(superviseIndex + 1)
      expect(spawnedArgs(superviseIndex)).toEqual([
        '--app-root',
        mode === 'managed' ? appRoot : runtimeRoot,
        '--output',
        'ndjson',
        '--protocol',
        '1',
        'backend',
        'supervise',
        '--mode',
        mode,
        ...(mode === 'development' ? ['--repo', appRoot] : []),
        '--port',
        expectedPort,
        '--shutdown-timeout',
        '30',
      ])

      // WS 根地址由 baseUrl 派生，不按 resolveHttpPort 另算。
      expect(service.getRuntimeApiEndpoints()).toEqual({
        local: 'http://127.0.0.1:36163',
        websocket: 'ws://127.0.0.1:36163',
      })
      expect(service.getStatus()).toMatchObject({ isRunning: true, pid: 4242 })
      expect(service.getStatus().runtimeSupervised).toBe(true)

      // 端口与身份由 Runtime 注入，应用环境随两次 spawn 传入，保持开发态遥测隔离。
      for (let index = 0; index <= superviseIndex; index += 1) {
        expect(spawnMock.mock.calls[index][0]).toBe(
          isPackaged ? join(appRoot, 'resources', RUNTIME_EXECUTABLE_NAME) : EXISTING_EXE
        )
        expect(spawnedEnv(index).AUTO_MAS_HTTP_PORT).toBe(port)
        expect(spawnedEnv(index).AUTO_MAS_DEV).toBeUndefined()
        expect(spawnedEnv(index).AUTO_MAS_ENV).toBe(isPackaged ? 'production' : 'development')
        expect(spawnedEnv(index).AUTO_MAS_DESKTOP_VERSION).toBe(
          isPackaged && mode === 'managed' ? '5.5.0-beta.3' : undefined
        )
        expect(spawnedEnv(index).AUTO_MAS_INSTALL_TOKEN).toBe(
          getFluxdownInstallEnvironment().AUTO_MAS_INSTALL_TOKEN
        )
      }

      child.stdout.feed(stoppedResultLine)
      child.close(0)
    }
  )

  it.each([
    ['日常启动', false, '5.5.0-beta.3', null],
    ['完整初始化', true, '5.5.0-beta.3', null],
    ['升级前检查', false, '5.5.0-beta.2', '安装没有完成'],
  ] as const)(
    '%s在安装检查期间退出，取消启动且不运行 Runtime',
    async (_, autoUpdate, initializedVersion, message) => {
      process.env[RUNTIME_MODE_ENV] = 'managed'
      const checking = Promise.withResolvers<void>()
      const checked = Promise.withResolvers<string | null>()
      installGuard.check.mockImplementationOnce(() => {
        checking.resolve()
        return checked.promise
      })
      spawnMock.mockImplementation(() => {
        throw new Error('退出后不应再启动 Runtime')
      })
      const service = new InitializationService(appRoot)
      const startup = service.startDesktopStartup({
        version: '5.5.0-beta.3',
        initializedVersion,
        autoUpdate,
      })
      await checking.promise
      const stop = service.stopDesktopStartup(true)
      checked.resolve(message)

      await stop
      expect(await startup).toMatchObject({ success: false, code: 'OPERATION_CANCELLED' })
      expect(spawnMock.mock.calls.length).toBe(0)
    }
  )

  it('受管安装降级时，完整启动和手动重试都不能跳过版本检查', async () => {
    process.env[RUNTIME_MODE_ENV] = 'managed'
    mockSpawn()
    const service = new InitializationService(appRoot)
    const blocked = await service.startDesktopStartup({
      version: '5.5.0-beta.2',
      initializedVersion: '5.5.0-beta.3',
      autoUpdate: false,
    })
    expect(blocked).toMatchObject({ success: false, code: 'STARTUP_BLOCKED' })
    expect(blocked.error).toMatch(/v5\.5\.0-beta\.2.*v5\.5\.0-beta\.3/)
    expect(await service.retryDesktopStartup()).toEqual(blocked)
    expect(spawnMock).not.toHaveBeenCalled()
  })

  it('覆盖升级走完整初始化时，安装未结束不跑任何 Runtime 准备命令', async () => {
    process.env[RUNTIME_MODE_ENV] = 'managed'
    process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
    installGuard.check.mockResolvedValue('安装程序正在更新 AUTO-MAS，请等安装完成后再启动')
    mockSpawn()
    const service = new InitializationService(appRoot)

    const result = await service.startDesktopStartup({
      version: '5.5.0-beta.3',
      initializedVersion: '5.5.0-beta.2',
      autoUpdate: false,
    })

    expect(result).toMatchObject({ success: false, retryable: false })
    expect(result.error).toContain('安装程序正在更新')
    expect(spawnMock).not.toHaveBeenCalled()
  })

  it('覆盖安装未结束时日常启动不采集唤醒状态、不启动 Runtime', async () => {
    process.env[RUNTIME_MODE_ENV] = 'managed'
    installGuard.check.mockResolvedValue('安装程序正在更新 AUTO-MAS，请等安装完成后再启动')
    const service = createService()
    mockSpawn()

    const capture = vi.spyOn(await import('./scheduledWakeup'), 'captureScheduledWakeupContext')
    try {
      const result = await service.startBackend()

      expect(result).toMatchObject({ success: false, retryable: false })
      expect(result.error).toContain('安装程序正在更新')
      expect(capture).not.toHaveBeenCalled()
      expect(spawnMock).not.toHaveBeenCalled()
    } finally {
      capture.mockRestore()
    }
  })

  it('覆盖安装未结束时受管交接启动同样被拦，不启动 Runtime', async () => {
    process.env[RUNTIME_MODE_ENV] = 'managed'
    installGuard.check.mockResolvedValue('上次安装没有完成，文件可能不全')
    const service = createService()
    mockSpawn()

    const result = await service.startForHandoff(
      { AUTO_MAS_OPERATION_ID: '01ARZ3NDEKTSV4RRFFQ69G5FAV' },
      false
    )

    expect(result).toMatchObject({ success: false })
    expect(spawnMock).not.toHaveBeenCalled()
  })

  it('不传补跑基准时不拿系统恢复时刻顶替', async () => {
    process.env[RUNTIME_MODE_ENV] = 'development'
    prepareSystemResumeRecovery()
    const service = createService()
    mockSpawn()

    const pending = service.startBackend({ startReason: 'update_restart' })
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine)
    child.stdout.feed(runningStateLine)
    expect(await pending).toEqual({ success: true })
    expect(spawnedEnv(1).AUTO_MAS_SYSTEM_RESUME).toBeTruthy()
    expect(spawnedEnv(1).AUTO_MAS_TIMED_RESUME_FROM).toBeUndefined()
  })

  it('启动交接走环境变量，supervise 参数不变，旧版 Runtime 仍能解析', async () => {
    process.env[RUNTIME_MODE_ENV] = 'development'
    const service = createService()
    mockSpawn()

    const pending = service.startBackend({
      startReason: 'update_restart',
      timedResumeFrom: '2026-12-09T10:00:00.000Z',
    })
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine)
    child.stdout.feed(runningStateLine)
    expect(await pending).toEqual({ success: true })

    const args = spawnedArgs(1)
    expect(args).not.toContain('--start-reason')
    expect(args).not.toContain('--timed-resume-from')
    expect(spawnedEnv(1).AUTO_MAS_START_REASON).toBe('update_restart')
    expect(spawnedEnv(1).AUTO_MAS_TIMED_RESUME_FROM).toBe('2026-12-09T10:00:00.000Z')

    child.stdout.feed(stoppedResultLine)
    child.close(0)
  })

  it('生产环境 Runtime 报告就绪但后端版本不匹配时显式失败，不采纳句柄', async () => {
    appState.isPackaged = true
    const service = createService()
    mockSpawn()
    // Runtime 经 ndjson 上报的 baseUrl 上跑着旧版本后端。
    fetchMock.mockImplementation(async (url: unknown) => {
      if (String(url).includes('/api/core/health')) {
        return { ok: true, json: async () => ({ ready: true, version: 'v5.6.1' }) }
      }
      throw new Error('connect ECONNREFUSED')
    })

    const pending = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(helloLine + runningStateLine)
    // 闸门会先向 Runtime 发 shutdown 再报错；模拟 Runtime 响应并给出终态。
    await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
    expect(JSON.parse(child.stdin.chunks[0].trimEnd())).toMatchObject({ command: 'shutdown' })
    child.stdout.feed(stoppedResultLine)
    child.close(0)
    const result = await pending

    expect(result.success).toBe(false)
    expect(result.error).toContain('后端版本不匹配')
    expect(result.error).toContain('v5.6.1')
    expect(result.error).toContain('v5.5.0-beta.3')
    expect(service.getRuntimeApiEndpoints()).toBeNull()
    expect(service.getStatus().runtimeSupervised).toBe(true)
    expect(killAllMock).not.toHaveBeenCalled()
  })

  it.each([
    ['v5.6.1', 'v5.6.1'],
    [undefined, '（未上报）'],
    // 纯空白版本沿用 #2379 之前的判定：按「未上报」提示，不原样打印空格。
    ['   ', '（未上报）'],
  ] as const)('源码开发不拦截后端版本 %s，就绪后只告警', async (version, shown) => {
    const service = createService()
    mockSpawn()
    fetchMock.mockImplementation(async () =>
      Response.json({ version, backgroundStatus: 'ready', businessStatus: 'ready' })
    )

    const pending = service.startBackend()
    const child = await passEnvironmentEnsure()
    child.stdout.feed(
      helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
        line({
          ...base,
          type: 'state',
          sequence: 3,
          stage: 'backend.run',
          status: 'running',
          message: 'core ready',
          details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
        })
    )
    await vi.waitFor(() => expect(child.stdin.chunks.join('')).toContain('"command":"activate"'))
    child.stdout.feed(
      line({
        ...base,
        type: 'state',
        sequence: 4,
        stage: 'backend.run',
        status: 'running',
        message: 'active',
        details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'active' },
      })
    )

    expect(await pending).toEqual({ success: true })
    // 只读一次健康接口：开发环境不再先单独确认后端版本。
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const warnings = logWarning.mock.calls.map(([message]) => String(message))
    expect(warnings).toContain(
      `开发环境：后端版本 ${shown} 与前端版本 v5.5.0-beta.3 不同，请核对两端的源码提交。`
    )

    child.stdout.feed(stoppedResultLine)
    child.close(0)
  })

  describe.each(['before-hello', 'checking-version', 'shutdown-timeout'])('关闭阶段 %s', phase => {
    it('stopBackend 只发一次 shutdown，不做任何进程清理', async () => {
      const service = createService()
      mockSpawn()
      vi.useFakeTimers()
      let finishHealth: () => void = () => undefined
      if (phase === 'checking-version') {
        appState.isPackaged = true
        fetchMock.mockImplementationOnce(
          () =>
            new Promise(resolve => {
              finishHealth = () =>
                resolve({ ok: true, json: async () => ({ version: 'v5.5.0-beta.3' }) })
            })
        )
      }

      const pendingStart = service.startBackend()
      const child = await passEnvironmentEnsure()
      if (phase !== 'before-hello') {
        child.stdout.feed(helloLine + runningStateLine)
        if (phase === 'checking-version')
          await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce())
        else expect(await pendingStart).toEqual({ success: true })
      }
      const pendingStop = service.stopBackend()
      const repeatedStop = service.stopBackend()
      try {
        if (phase === 'before-hello') child.stdout.feed(helloLine)
        await vi.waitFor(() => expect(child.stdin.chunks).toHaveLength(1))
        const controlLine = child.stdin.chunks[0]
        expect(controlLine.endsWith('\n')).toBe(true)
        expect(JSON.parse(controlLine)).toMatchObject({
          protocol: 1,
          command: 'shutdown',
          commandId: expect.stringMatching(/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/),
        })
        finishHealth()
        let stopped = false
        void pendingStop.then(() => {
          stopped = true
        })
        await vi.advanceTimersByTimeAsync(7000)
        expect(child.killed).toBe(false)
        expect(stopped).toBe(false)
        if (phase === 'shutdown-timeout') {
          await vi.advanceTimersByTimeAsync(117_000)
          expect(child.killed).toBe(false)
          await vi.advanceTimersByTimeAsync(1_000)
          expect(child.killed).toBe(true)
        } else {
          child.stdout.feed(stoppedResultLine)
          await vi.advanceTimersByTimeAsync(0)
          expect(stopped).toBe(false)
          child.close(0)
        }
        const expected =
          phase === 'shutdown-timeout'
            ? { success: false, termination: 'unknown' }
            : { success: true }
        expect(await Promise.all([pendingStop, repeatedStop])).toMatchObject([expected, expected])
        expect((await pendingStart).success).toBe(phase === 'shutdown-timeout')
      } finally {
        finishHealth()
        if (child.exitCode === null && child.signalCode === null) child.close(0)
        vi.useRealTimers()
        await Promise.allSettled([pendingStart, pendingStop, repeatedStop])
      }
      expect(child.stdin.chunks).toHaveLength(1)
      // 进程树归 Runtime 的 Job Object 管，这里不许再有 scoped taskkill，
      // 也不再自己发 POST /api/core/close（启动闸门的健康检查除外）。
      expect(killAllMock).not.toHaveBeenCalled()
      const fetchedUrls = fetchMock.mock.calls.map(([url]) => String(url))
      expect(fetchedUrls.some(url => url.includes('/api/core/close'))).toBe(false)
      expect(fetchedUrls.some(url => url.endsWith('/quit/prepare'))).toBe(
        phase === 'shutdown-timeout'
      )
      expect(child.killed).toBe(phase === 'shutdown-timeout')
      expect(service.getRuntimeApiEndpoints()).toBeNull()
      expect(service.getStatus().isRunning).toBe(false)
    })
  })

  it.each([
    'before-hello',
    'after-hello',
    'supervise-before-hello',
    'supervise-waiting-ready',
    'preparation-failed',
  ] as const)('environment ensure 的 %s 阶段退出会取消准备，不再启动后端', async phase => {
    const service = createService()
    mockSpawn()
    const pendingStart = service.startBackend()
    const supervising = phase.startsWith('supervise-')
    const ensure = supervising ? await passEnvironmentEnsure() : await waitForSpawn(0)
    const hello = supervising ? helloLine : fixtureLines('environment-ensure.ndjson')[0]
    if (phase === 'preparation-failed') {
      ensure.stdout.feed(
        hello +
          line({
            ...base,
            type: 'result',
            sequence: 2,
            success: false,
            code: 'UV_DOWNLOAD_FAILED',
            stage: 'uv.download',
            status: 'failed',
            message: '下载 uv 失败',
            retryable: true,
            remediation: ['retry'],
            details: {},
          })
      )
      ensure.close(50)
      expect(await pendingStart).toMatchObject({
        success: false,
        code: 'UV_DOWNLOAD_FAILED',
        retryable: true,
      })
      expect(spawnMock).toHaveBeenCalledTimes(1)
      expect(service.getRuntimeApiEndpoints()).toBeNull()
      return
    }
    if (phase === 'after-hello' || phase === 'supervise-waiting-ready') {
      ensure.stdout.feed(hello)
      await new Promise<void>(resolve => setImmediate(resolve))
    }
    const pendingStop = service.stopBackend()
    try {
      if (phase === 'before-hello' || phase === 'supervise-before-hello') {
        ensure.stdout.feed(hello)
      }
      await vi.waitFor(() => expect(ensure.stdin.chunks).toHaveLength(1))
      expect(JSON.parse(ensure.stdin.chunks[0])).toMatchObject({
        command: supervising ? 'shutdown' : 'cancel',
      })
      ensure.stdout.feed(
        supervising
          ? stoppedResultLine
          : line({
              ...base,
              type: 'result',
              sequence: 2,
              success: false,
              code: 'OPERATION_CANCELLED',
              stage: 'uv.download',
              status: 'cancelled',
              message: '已取消',
              retryable: true,
              remediation: ['retry'],
              details: {},
            })
      )
      ensure.close(supervising ? 0 : 10)
      expect((await pendingStart).success).toBe(false)
      expect(await pendingStop).toEqual({ success: true })
      expect(spawnMock).toHaveBeenCalledTimes(supervising ? 2 : 1)
      expect(service.getStatus().isRunning).toBe(false)
      expect(killAllMock).not.toHaveBeenCalled()
    } finally {
      if (ensure.exitCode === null && !ensure.killed) ensure.close(10)
      await Promise.allSettled([pendingStart, pendingStop])
    }
  })
})

describe('桌面前端只连接已有后端', () => {
  it.each(['development', 'managed'])('%s 不安装或接管外部后端', async mode => {
    process.argv.push('--connect-existing-backend')
    expect(getRendererEnvironmentArguments()).toContain('--auto-mas-backend-ownership=external')
    process.env[RUNTIME_MODE_ENV] = mode
    vi.resetModules()
    ipcHandlers.clear()
    const handlers = await import('../ipc/initializationHandlers')
    handlers.registerInitializationHandlers(new BrowserWindow())
    expect(
      await handlers.startDesktopStartup({ version: '5.5.0-beta.3', autoUpdate: true })
    ).toMatchObject({ success: true })

    const event = { sender: { isDestroyed: () => false, send: vi.fn() } }
    for (const channel of [
      'backend-start',
      'backend-stop',
      'backend-restart',
      'initialize',
      'install-python',
      'pull-repository',
      'install-dependencies',
      'update-runtime-binary',
      'update-backend-via-runtime',
    ]) {
      const result = await Promise.resolve()
        .then(() => ipcHandlers.get(channel)?.(event))
        .catch((error: Error) => ({ success: false, error: error.message }))
      expect(result, channel).toSatisfy(
        (value: { success?: boolean; status?: string }) =>
          value.success === false || value.status === 'failed'
      )
    }
    expect(await ipcHandlers.get('check-runtime-backend-update')?.()).toMatchObject({
      staged: false,
    })
    expect(await ipcHandlers.get('check-runtime-binary-update')?.()).toMatchObject({
      status: 'skipped',
    })
    expect(await ipcHandlers.get('backend-status')?.()).toMatchObject({
      isRunning: true,
      runtimeSupervised: false,
    })
    expect(await ipcHandlers.get('get-api-endpoint')?.(event, 'local')).toBe(
      'http://127.0.0.1:36164'
    )
    fetchMock.mockRejectedValue(new Error('backend offline'))
    expect(await ipcHandlers.get('backend-status')?.()).toMatchObject({ isRunning: false })
    await handlers.stopDesktopStartup(true)
    expect(spawnMock).not.toHaveBeenCalled()
    expect(killAllMock).not.toHaveBeenCalled()
  })
})

describe('关闭时收口仍在运行的 Runtime 命令', () => {
  it.each(['startup', 'repair', 'update', 'recovery-wait'])(
    '%s 提交后迟到取消保留真实结果并禁止重启后端',
    async entry => {
      process.env[RUNTIME_MODE_ENV] = 'managed'
      process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
      mockSpawn()
      vi.resetModules()
      ipcHandlers.clear()
      const handlers = await import('../ipc/initializationHandlers')
      handlers.registerInitializationHandlers(new BrowserWindow())
      const event = { sender: { isDestroyed: () => false, send: vi.fn() } }
      if (entry === 'recovery-wait') vi.useFakeTimers()
      const work = Promise.resolve(
        entry === 'startup' || entry === 'recovery-wait'
          ? handlers.startDesktopStartup({
              version: '5.5.0-beta.3',
              initializedVersion: entry === 'recovery-wait' ? '5.5.0-beta.3' : undefined,
              autoUpdate: entry === 'startup',
            })
          : entry === 'repair'
            ? ipcHandlers.get('install-dependencies')?.(event)
            : ipcHandlers.get('update-backend-via-runtime')?.(event, '5.5.0-beta.4')
      )
      const child = await waitForSpawn()
      if (entry === 'recovery-wait') {
        child.kill = () => {
          child.killed = true
          return true
        }
        try {
          await vi.advanceTimersByTimeAsync(10_000)
          expect(child.killed).toBe(true)
          const stopped = handlers.stopDesktopStartup(true)
          child.close(null, 'SIGKILL')
          expect(await work).toMatchObject({ success: false })
          await stopped
          await vi.advanceTimersByTimeAsync(60_000)
          expect(spawnMock).toHaveBeenCalledTimes(1)
          expect(handlers.getBackendService().getStatus().isRunning).toBe(false)
        } finally {
          child.close(null, 'SIGKILL')
          vi.useRealTimers()
          await handlers.stopDesktopStartup(true)
        }
        return
      }
      const lines = fixtureLines('bootstrap-success.ndjson')
      child.stdout.feed(lines[0])
      const firstStop = handlers.stopDesktopStartup()
      const finalStop = handlers.stopDesktopStartup(true)
      await vi.waitFor(() => expect(child.stdin.chunks.join('')).toContain('cancel'))
      expect(child.killed).toBe(false)
      child.stdout.feed(lines.slice(1).join(''))
      child.close(0)
      const result = await work
      await Promise.all([firstStop, finalStop])
      expect(result).toMatchObject({ success: entry === 'repair' })
      if (entry === 'update') expect(result).toMatchObject({ phase: 'restart', cancelled: true })
      expect(child.killed).toBe(false)
      expect(spawnMock).toHaveBeenCalledTimes(1)
    }
  )

  describe.each(['bootstrap', 'workspace', 'supervise', 'activation'])('退出确认 %s', phase => {
    it('无法确认进程退出时有界报错，保留关闭状态供最终清理重试', async () => {
      process.env[RUNTIME_MODE_ENV] = phase === 'activation' ? 'development' : 'managed'
      process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
      mockSpawn()
      vi.useFakeTimers()
      const service = new InitializationService(appRoot)
      const work = service.startDesktopStartup({
        version: '5.5.0-beta.3',
        initializedVersion: phase === 'bootstrap' ? undefined : '5.5.0-beta.3',
        autoUpdate: phase === 'bootstrap',
      })
      const child =
        phase === 'supervise'
          ? await passManagedPreparation()
          : phase === 'activation'
            ? await passEnvironmentEnsure()
            : await waitForSpawn()
      child.kill = () => {
        child.killed = true
        return true
      }
      try {
        if (phase === 'bootstrap') {
          child.stdout.feed(fixtureLines('bootstrap-success.ndjson')[0])
        } else if (phase === 'activation') {
          child.stdout.feed(
            helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
              line({
                ...base,
                type: 'state',
                sequence: 3,
                stage: 'backend.run',
                status: 'running',
                details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
              })
          )
          await vi.waitFor(() =>
            expect(child.stdin.chunks.join('')).toContain('"command":"activate"')
          )
          await vi.advanceTimersByTimeAsync(10_000)
          expect(await work).toMatchObject({ success: false, code: 'BACKEND_ACTIVATION_UNKNOWN' })
          await vi.waitFor(() => expect(lifecycleRows().join('\n')).toContain('activation_result'))
          const entry = lifecycleRows().find(message => message.includes('activation_result'))
          expect(entry).toContain('"command":"activate","outcome":"timeout"')
          expect(entry).not.toContain('127.0.0.1')
          expect(entry).not.toContain(operationId)
          const retry = service.getBackendService().startBackend()
          await vi.advanceTimersByTimeAsync(5_000)
          expect(await retry).toMatchObject({ success: false, code: 'BACKEND_ACTIVATION_UNKNOWN' })
        } else {
          await vi.advanceTimersByTimeAsync(12_000)
          expect(await work).toMatchObject({
            success: false,
            code: 'RUNTIME_HANDSHAKE_TIMEOUT',
            runtimeFailure: { processExited: false },
          })
          const retry = service.getBackendService().startBackend()
          await vi.advanceTimersByTimeAsync(0)
          expect(await retry).toMatchObject({
            success: false,
            code: 'RUNTIME_EXITED_UNEXPECTEDLY',
          })
        }
        const spawnCount = spawnMock.mock.calls.length
        const stop = service.stopDesktopStartup(true).then(
          () => null,
          (error: unknown) => error
        )
        await vi.advanceTimersByTimeAsync(phase === 'activation' ? 130_000 : 70_000)
        expect(await stop).toBeInstanceOf(Error)
        expect(() => service.resetDesktopStartup()).toThrow()
        expect(child.exitCode).toBeNull()
        expect(spawnMock).toHaveBeenCalledTimes(spawnCount)
        child.close(null, 'SIGKILL')
        const finalStop = service.stopDesktopStartup(true)
        await vi.advanceTimersByTimeAsync(0)
        await finalStop
        await vi.advanceTimersByTimeAsync(60_000)
        expect(service.getBackendService().getStatus().isRunning).toBe(false)
        expect(spawnMock).toHaveBeenCalledTimes(spawnCount)
      } finally {
        child.close(1)
        vi.useRealTimers()
        await work
      }
    })
  })
})

describe('主进程拥有两种模式的启动生命周期', () => {
  describe.each(['handshake', 'uv-health', 'first-initialization', 'activation'])(
    '启动恢复 %s',
    fault => {
      it('持续握手超时只尝试两次，普通请求复用终态，手动重试建立新任务', async () => {
        process.env[RUNTIME_MODE_ENV] = fault === 'activation' ? 'development' : 'managed'
        process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
        mockSpawn()
        vi.resetModules()
        ipcHandlers.clear()
        const handlers = await import('../ipc/initializationHandlers')
        const window = new BrowserWindow()
        handlers.registerInitializationHandlers(window)
        vi.useFakeTimers()
        const startup = handlers.startDesktopStartup({
          version: '5.5.0-beta.3',
          initializedVersion: fault === 'first-initialization' ? undefined : '5.5.0-beta.3',
          autoUpdate: false,
        })
        try {
          if (fault === 'activation') {
            const backend = await passEnvironmentEnsure()
            backend.stdout.feed(
              helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
                line({
                  ...base,
                  type: 'state',
                  sequence: 3,
                  stage: 'backend.run',
                  status: 'running',
                  details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
                })
            )
            await vi.waitFor(() =>
              expect(backend.stdin.chunks.join('')).toContain('"command":"activate"')
            )
            await vi.advanceTimersByTimeAsync(5_000)
            expect(backend.stdin.chunks.join('')).toContain('"command":"status"')
            backend.stdout.feed(
              line({
                ...base,
                type: 'state',
                sequence: 4,
                stage: 'backend.run',
                status: 'running',
                details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'active' },
              })
            )
            expect(await startup).toMatchObject({ success: true })
            expect(spawnMock).toHaveBeenCalledTimes(2)
            expect(ipcHandlers.get('desktop-startup-status')?.()).toMatchObject({
              attempts: [{ result: { success: true } }],
            })
            backend.stdout.feed(stoppedResultLine)
            backend.close(0)
            return
          }
          if (fault === 'uv-health' || fault === 'first-initialization') {
            const first = await waitForSpawn()
            let failed = first
            if (fault === 'uv-health') {
              first.stdout.feed(fixtureLines('bootstrap-success.ndjson').join(''))
              first.close(0)
              failed = await waitForSpawn(1)
            }
            failed.stdout.feed(
              helloLine.replace('backend supervise', 'bootstrap') +
                line({
                  ...base,
                  type: 'result',
                  sequence: 2,
                  success: false,
                  code: 'UV_EXEC_FAILED',
                  stage: 'uv.verify',
                  status: 'failed',
                  message: 'uv verification failed',
                  retryable: true,
                  remediation: ['run-doctor', 'open-log'],
                  details: { failureKind: 'process_isolation_failed' },
                })
            )
            failed.close(50)
            if (fault === 'first-initialization') {
              const second = await waitForSpawn(1)
              expect(spawnedArgs(1)).toContain('bootstrap')
              second.stdout.feed(fixtureLines('bootstrap-success.ndjson').join(''))
              second.close(0)
            }
            const backend = await passManagedPreparation(2)
            if (fault === 'first-initialization') {
              backend.stdout.feed(helloLine + runningStateLine)
              expect(await startup).toMatchObject({ success: true })
              expect(ipcHandlers.get('desktop-startup-status')?.()).toMatchObject({
                state: 'ready',
                attempts: [{ result: { code: 'UV_EXEC_FAILED' } }, { result: { success: true } }],
              })
              expect(spawnMock).toHaveBeenCalledTimes(5)
              backend.stdout.feed(stoppedResultLine)
              backend.close(0)
              return
            }
            backend.stdout.feed(
              helloLine +
                line({
                  ...base,
                  type: 'result',
                  sequence: 2,
                  success: false,
                  code: 'BACKEND_HEALTH_TIMEOUT',
                  stage: 'backend.health',
                  status: 'backend_failed',
                  message: 'health timeout',
                  retryable: true,
                  remediation: ['restart-backend', 'open-log'],
                  details: { businessDeferred: true },
                })
            )
            backend.close(60)
            expect(await startup).toMatchObject({ success: false, code: 'BACKEND_HEALTH_TIMEOUT' })
          } else {
            await waitForSpawn()
            await vi.advanceTimersByTimeAsync(10_000)
            expect(ipcHandlers.get('desktop-startup-status')?.()).toMatchObject({
              state: 'running',
            })
            expect(window.webContents.send).not.toHaveBeenCalledWith(
              'initialization-progress',
              expect.objectContaining({ status: 'failed' })
            )
            await waitForSpawn(1)
            await vi.advanceTimersByTimeAsync(10_000)
            expect(await startup).toMatchObject({
              success: false,
              code: 'RUNTIME_HANDSHAKE_TIMEOUT',
            })
          }
          expect(ipcHandlers.get('desktop-startup-status')?.()).toMatchObject({
            state: 'failed',
            attempts: [
              { attempt: 1, durationMs: expect.any(Number), result: { success: false } },
              { attempt: 2, durationMs: expect.any(Number), result: { success: false } },
            ],
          })
        } finally {
          vi.useRealTimers()
        }
        const event = { sender: window.webContents }
        for (let index = 0; index < 3; index += 1) {
          expect(await ipcHandlers.get('backend-start')?.(event)).toBe(await startup)
        }
        const offset = fault === 'uv-health' ? 5 : 2
        expect(spawnMock).toHaveBeenCalledTimes(offset)
        const manual = ipcHandlers.get('backend-start')?.(event, true)
        const child = await passManagedPreparation(offset)
        expect(ipcHandlers.get('desktop-startup-status')?.()).toMatchObject({ state: 'running' })
        child.stdout.feed(helloLine + runningStateLine)
        expect(await manual).toMatchObject({ success: true })
        expect(ipcHandlers.get('desktop-startup-status')?.()).toMatchObject({ state: 'ready' })
        expect(spawnMock).toHaveBeenCalledTimes(offset + 3)
        child.stdout.feed(stoppedResultLine)
        child.close(0)
      })
    }
  )
})

it.each([
  ['安装正在进行', '安装正在进行'],
  ['上次安装没有完成', '上次安装没有完成'],
  ['无法确认安装状态', '无法确认安装状态'],
  ['发行锁损坏且无安装标记', null, true],
  ['应用正在关闭', null],
] as const)('失败页在%s时不探测或更新 Runtime', async (error, blocked, blockedAtStartup) => {
  process.env[RUNTIME_MODE_ENV] = 'managed'
  vi.resetModules()
  ipcHandlers.clear()
  const { InitializationService } = await import('./initializationService')
  const runtime = vi
    .spyOn(InitializationService.prototype, 'getRuntimeService')
    .mockImplementation(() => {
      throw new Error('被拦截时不能触碰安装目录里的 Runtime')
    })
  try {
    const handlers = await import('../ipc/initializationHandlers')
    const window = new BrowserWindow()
    handlers.registerInitializationHandlers(window)
    if (blockedAtStartup) {
      installGuard.check.mockResolvedValueOnce(error)
      const startup = await handlers.startDesktopStartup({
        version: '5.10.0',
        initializedVersion: '5.9.0',
        autoUpdate: false,
      })
      expect(startup).toMatchObject({ success: false, error })
    }
    const checked = Promise.withResolvers<string | null>()
    installGuard.check.mockReturnValue(checked.promise)
    const check = ipcHandlers.get('check-runtime-binary-update')?.()
    const update = ipcHandlers.get('update-runtime-binary')?.({ sender: window.webContents })
    if (blocked === null && !blockedAtStartup) await handlers.stopDesktopStartup(true)
    checked.resolve(blocked)
    expect(await check).toEqual({ status: 'skipped' })
    expect(await update).toEqual({ status: 'failed', error })
    expect(runtime).not.toHaveBeenCalled()
  } finally {
    runtime.mockRestore()
    vi.resetModules()
    ipcHandlers.clear()
  }
})

it('Runtime 故障修复沿用独立更新入口，不先调用后端材料准备', async () => {
  // 在 IPC 边界把依赖后端的准备设为离线失败，验证故障页仍进入 dev 原有更新流程。
  process.env[RUNTIME_MODE_ENV] = 'managed'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  const preparation = await import('./runtimeUpgradePreparation')
  const { InitializationService } = await import('./initializationService')
  const { RuntimeInitializationService } = await import('./runtimeInitializationService')
  const prepare = vi
    .spyOn(preparation, 'prepareRuntimeBinary')
    .mockRejectedValue(new Error('backend offline'))
  vi.spyOn(InitializationService.prototype, 'runEnvironmentOperation').mockImplementation(
    async action => action()
  )
  const update = vi
    .spyOn(RuntimeInitializationService.prototype, 'updateRuntimeBinary')
    .mockResolvedValue({ status: 'current', target: { version: 'v1.2.3' } })
  const handlers = await import('../ipc/initializationHandlers')
  handlers.registerInitializationHandlers(new BrowserWindow())
  const result = await ipcHandlers.get('update-runtime-binary')?.({
    sender: { isDestroyed: () => false, send: vi.fn() },
  })
  expect(result).toMatchObject({ status: 'current' })
  expect(prepare).not.toHaveBeenCalled()
  expect(update).toHaveBeenCalledExactlyOnceWith(expect.any(Function), expect.any(Function))
})

it.each(['ready', 'failed'] as const)('插件与业务初始化 %s 后才决定是否放行', async terminal => {
  process.env[RUNTIME_MODE_ENV] = 'development'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  mockSpawn()
  const service = createService()
  let businessStatus: string = 'running'
  const progress = vi.fn()
  fetchMock.mockImplementation(async () =>
    Response.json({
      version: 'v5.5.0-beta.3',
      backgroundStatus: 'ready',
      businessStatus,
      businessMessage: 'preparing plugin environment',
      backgroundError: businessStatus === 'failed' ? 'plugin installation failed' : null,
    })
  )
  const startup = service.startBackend({ onProgress: progress })
  const backend = await passEnvironmentEnsure()
  backend.stdout.feed(
    helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
      line({
        ...base,
        type: 'state',
        sequence: 3,
        stage: 'backend.run',
        status: 'running',
        message: 'core ready',
        details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
      })
  )
  await vi.waitFor(() => expect(progress).toHaveBeenCalledWith('preparing plugin environment'))
  expect(backend.stdin.chunks.join('')).not.toContain('"command":"activate"')
  businessStatus = terminal
  if (terminal === 'ready') {
    await vi.waitFor(() => expect(backend.stdin.chunks.join('')).toContain('"command":"activate"'))
    backend.stdout.feed(
      line({
        ...base,
        type: 'state',
        sequence: 4,
        stage: 'backend.run',
        status: 'running',
        message: 'active',
        details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'active' },
      })
    )
    expect(await startup).toMatchObject({ success: true })
  } else {
    expect(await startup).toMatchObject({
      success: false,
      error: expect.stringContaining('plugin installation failed'),
    })
    expect(backend.stdin.chunks.join('')).not.toContain('"command":"activate"')
  }
  expect(spawnMock).toHaveBeenCalledTimes(2)
  backend.stdout.feed(stoppedResultLine)
  backend.close(0)
})

it('业务初始化返回结构化失败时透传原因，重试时关闭失败实例并重新启动', async () => {
  process.env[RUNTIME_MODE_ENV] = 'development'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  mockSpawn()
  const service = createService()
  const businessFailure = {
    stage: 'plugin_load',
    code: 'BUSINESS_REQUIRED_PLUGIN_MISSING',
    message: '缺少必需插件：maa_adapter 等 11 个',
    missingPackages: [{ packageName: 'auto-mas-maa-adapter' }],
  }
  let businessStatus: 'failed' | 'ready' = 'failed'
  fetchMock.mockImplementation(async () =>
    Response.json({
      version: 'v5.10.0-beta.5',
      backgroundStatus: 'ready',
      businessStatus,
      backgroundError: null,
      businessFailure: businessStatus === 'failed' ? businessFailure : null,
    })
  )

  const firstAttempt = service.startBackend()
  const failedBackend = await passEnvironmentEnsure()
  failedBackend.stdout.feed(
    helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
      line({
        ...base,
        type: 'state',
        sequence: 3,
        stage: 'backend.run',
        status: 'running',
        message: 'core ready',
        details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
      })
  )

  expect(await firstAttempt).toMatchObject({
    success: false,
    code: 'BACKEND_ACTIVATION_UNKNOWN',
    error: businessFailure.message,
    businessFailure,
  })
  expect(failedBackend.stdin.chunks.join('')).not.toContain('"command":"activate"')

  businessStatus = 'ready'
  const retryAttempt = service.startBackend()
  await vi.waitFor(() =>
    expect(failedBackend.stdin.chunks.join('')).toContain('"command":"shutdown"')
  )
  expect(failedBackend.stdin.chunks.join('')).not.toContain('"command":"status"')
  expect(failedBackend.stdin.chunks.join('')).not.toContain('"command":"activate"')
  failedBackend.stdout.feed(stoppedResultLine)
  failedBackend.close(0)

  const recoveredBackend = await passEnvironmentEnsure(2)
  recoveredBackend.stdout.feed(
    helloLine.replace('"stdin.status"', '"stdin.status","stdin.activate"') +
      line({
        ...base,
        type: 'state',
        sequence: 3,
        stage: 'backend.run',
        status: 'running',
        message: 'core ready',
        details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'pending' },
      })
  )
  await vi.waitFor(() =>
    expect(recoveredBackend.stdin.chunks.join('')).toContain('"command":"activate"')
  )
  recoveredBackend.stdout.feed(
    line({
      ...base,
      type: 'state',
      sequence: 4,
      stage: 'backend.run',
      status: 'running',
      message: 'active',
      details: { baseUrl: 'http://127.0.0.1:36163', startupActivation: 'active' },
    })
  )

  expect(await retryAttempt).toMatchObject({ success: true })
  recoveredBackend.stdout.feed(stoppedResultLine)
  recoveredBackend.close(0)
})

it('跟随 dev 的 alpha 安装不准备同 SDK 热更', async () => {
  process.env[RUNTIME_MODE_ENV] = 'managed'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  const service = createService()
  mockSpawn()
  const startup = service.startBackend()
  const backend = await passManagedPreparation()
  backend.stdout.feed(helloLine + runningStateLine)
  expect(await startup).toEqual({ success: true })
  hotUpdate.prepare.mockReset()
  const pending = service.checkRuntimeBackendUpdate()
  const check = await waitForSpawn(3)
  check.stdout.feed(
    line({
      ...base,
      type: 'hello',
      sequence: 1,
      runtimeVersion: 'dev',
      command: 'workspace check',
      capabilities: [],
    }) +
      line({
        ...base,
        type: 'result',
        sequence: 2,
        success: true,
        code: 'OK',
        stage: 'workspace.check',
        status: 'succeeded',
        message: '完成',
        retryable: false,
        remediation: [],
        details: {
          healthy: true,
          version: 'v5.10.0-alpha.1',
          branch: 'dev',
          commit: 'a'.repeat(40),
          remoteCommit: 'b'.repeat(40),
          updateAvailable: true,
        },
      })
  )
  check.close(0)
  expect(await pending).toMatchObject({ updateAvailable: false, staged: false })
  expect(hotUpdate.prepare).not.toHaveBeenCalled()
  backend.stdout.feed(stoppedResultLine)
  backend.close(0)
})

it('退出应用时中止进行中的热更准备，结果不再视为有效', async () => {
  process.env[RUNTIME_MODE_ENV] = 'managed'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  const service = createService()
  mockSpawn()
  const startup = service.startBackend()
  const backend = await passManagedPreparation()
  backend.stdout.feed(helloLine + runningStateLine)
  expect(await startup).toEqual({ success: true })
  let preparations = 0
  fetchMock.mockImplementation(async (url: URL) => {
    if (url.pathname.endsWith('/quit/prepare')) {
      preparations += 1
      return Response.json({
        prepared: false,
        code: 'session_close_unverified',
      })
    }
    throw new Error(`Unexpected endpoint: ${url.pathname}`)
  })
  const started = Promise.withResolvers<AbortSignal>()
  hotUpdate.prepare.mockReset()
  hotUpdate.prepare.mockImplementation(
    (_config: unknown, _client: unknown, input: { signal: AbortSignal }) =>
      new Promise((_resolve, reject) => {
        started.resolve(input.signal)
        input.signal.addEventListener('abort', () => reject(input.signal.reason), { once: true })
      })
  )
  const pending = service.checkRuntimeBackendUpdate()
  const check = await waitForSpawn(3)
  check.stdout.feed(
    line({
      ...base,
      type: 'hello',
      sequence: 1,
      runtimeVersion: 'dev',
      command: 'workspace check',
      capabilities: [],
    }) +
      line({
        ...base,
        type: 'result',
        sequence: 2,
        success: true,
        code: 'OK',
        stage: 'workspace.check',
        status: 'succeeded',
        message: '完成',
        retryable: false,
        remediation: [],
        details: {
          healthy: true,
          version: 'v5.5.0-beta.3',
          commit: 'a'.repeat(40),
          remoteCommit: 'b'.repeat(40),
          updateAvailable: true,
        },
      })
  )
  check.close(0)
  const signal = await started.promise
  const exiting = service.stopBackendForApplicationExit('normal')
  // 先中止热更准备，再询问后端能否退出。
  expect(signal.aborted).toBe(true)
  expect(await pending).toEqual({ updateAvailable: false })
  await expect(exiting).resolves.toMatchObject({ success: false })
  expect(preparations).toBe(1)
  expect(backend.stdin.chunks).toHaveLength(0)
  backend.stdout.feed(stoppedResultLine)
  backend.close(0)
})

it('已准备好后仍查远端：沿用提交说明，远端前进时保留已备好的提交', async () => {
  process.env[RUNTIME_MODE_ENV] = 'managed'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  const service = createService()
  mockSpawn()
  const startup = service.startBackend()
  const backend = await passManagedPreparation()
  backend.stdout.feed(helloLine + runningStateLine)
  expect(await startup).toEqual({ success: true })
  const check = (remoteCommit: string) =>
    line({
      ...base,
      type: 'hello',
      sequence: 1,
      runtimeVersion: 'dev',
      command: 'workspace check',
      capabilities: [],
    }) +
    line({
      ...base,
      type: 'result',
      sequence: 2,
      success: true,
      code: 'OK',
      stage: 'workspace.check',
      status: 'succeeded',
      message: '完成',
      retryable: false,
      remediation: [],
      details: {
        healthy: true,
        version: 'v5.5.0-beta.3',
        commit: 'a'.repeat(40),
        remoteCommit,
        updateAvailable: true,
      },
    })
  const first = 'b'.repeat(40)
  const second = 'c'.repeat(40)
  hotUpdate.prepare.mockReset()
  hotUpdate.prepare
    .mockResolvedValueOnce({
      status: 'ready',
      operationId: 'x',
      remoteCommit: first,
      confirmAtStartup: false,
      commitMessage: 'fix',
    })
    // 复用已落盘记录：远端前进时待换入的仍是先备好的提交。
    .mockResolvedValue({
      status: 'ready',
      operationId: 'x',
      remoteCommit: first,
      confirmAtStartup: false,
    })
  for (const [index, remote] of [
    [3, first],
    [4, first],
    [5, second],
  ] as const) {
    const pending = service.checkRuntimeBackendUpdate()
    const child = await waitForSpawn(index)
    child.stdout.feed(check(remote))
    child.close(0)
    expect(await pending).toMatchObject({ staged: true, remoteCommit: first, commitMessage: 'fix' })
    expect(hotUpdate.prepare).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.anything(),
      expect.objectContaining({ remoteCommit: remote })
    )
  }
  expect(hotUpdate.prepare).toHaveBeenCalledTimes(3)
  backend.stdout.feed(stoppedResultLine)
  backend.close(0)
})

it.each([
  {
    name: 'ready',
    hot: {
      status: 'ready',
      operationId: 'x',
      remoteCommit: 'b'.repeat(40),
      confirmAtStartup: false,
      commitMessage: 'fix',
    },
    expected: { updateAvailable: true, staged: true, commitMessage: 'fix' },
  },
  {
    name: 'confirm',
    hot: {
      status: 'ready',
      operationId: 'x',
      remoteCommit: 'b'.repeat(40),
      confirmAtStartup: true,
    },
    expected: { updateAvailable: true, staged: true, confirmAtStartup: true },
  },
  {
    name: 'skipped',
    hot: { status: 'skipped' },
    expected: { updateAvailable: false, staged: false },
  },
  {
    name: 'busy',
    hot: { status: 'busy', message: '存在尚未完成的启动或插件操作' },
    expected: { updateAvailable: true, staged: false, error: '存在尚未完成的启动或插件操作' },
  },
  {
    name: 'sdk',
    hot: {
      status: 'rejected',
      code: 'SDK_VERSION_MISMATCH',
      retryable: false,
      message: '目标源码或 SDK 与交接不匹配，请使用完整安装包',
      requiresFullUpgrade: true,
    },
    expected: {
      updateAvailable: true,
      staged: false,
      requiresFullUpgrade: true,
      precheckError: '此后端更新改变了插件 SDK，无法热更，请下载完整安装包升级',
    },
  },
  {
    name: 'unsolvable',
    hot: {
      status: 'rejected',
      code: 'DEPENDENCY_UNSOLVABLE',
      retryable: false,
      message: '插件依赖冲突',
      requiresFullUpgrade: false,
      conflictReport: { outcome: 'unsolvable', conflicts: [{ packageName: 'dep' }] },
    },
    expected: {
      updateAvailable: true,
      staged: false,
      precheckError: '插件依赖冲突',
      conflictReport: { outcome: 'unsolvable', conflicts: [{ packageName: 'dep' }] },
    },
  },
])('$name：远端提交交给同 SDK 热更准备，结果映射到标题栏提示', async ({ hot, expected }) => {
  process.env[RUNTIME_MODE_ENV] = 'managed'
  process.env[RUNTIME_EXE_ENV] = EXISTING_EXE
  const service = createService()
  mockSpawn()
  const startup = service.startBackend()
  const backend = await passManagedPreparation()
  backend.stdout.feed(helloLine + runningStateLine)
  expect(await startup).toEqual({ success: true })
  const commit = 'b'.repeat(40)
  hotUpdate.prepare.mockReset()
  hotUpdate.prepare.mockResolvedValue(hot)
  const checkReply =
    line({
      ...base,
      type: 'hello',
      sequence: 1,
      runtimeVersion: 'dev',
      command: 'workspace check',
      capabilities: [],
    }) +
    line({
      ...base,
      type: 'result',
      sequence: 2,
      success: true,
      code: 'OK',
      stage: 'workspace.check',
      status: 'succeeded',
      message: '完成',
      retryable: false,
      remediation: [],
      details: {
        healthy: true,
        version: 'v5.5.0-beta.3',
        commit: 'a'.repeat(40),
        remoteCommit: commit,
        updateAvailable: true,
      },
    })

  const pending = service.checkRuntimeBackendUpdate()
  const check = await waitForSpawn(3)
  check.stdout.feed(checkReply)
  check.close(0)
  expect(await pending).toMatchObject({ ...expected, remoteCommit: commit })
  expect(hotUpdate.prepare).toHaveBeenCalledWith(
    expect.objectContaining({ mode: 'managed' }),
    expect.anything(),
    expect.objectContaining({
      releaseVersion: 'v5.5.0-beta.3',
      remoteCommit: commit,
      // 受监督的 Python 进程及其系统创建时间，而非 Runtime 监督进程或就绪时刻。
      oldBackend: { pid: 9001, startedAt: BACKEND_STARTED_AT },
    })
  )
  // 准备热更不重启或停止正在运行的后端，除检查外不再拉起 Runtime。
  expect(spawnMock).toHaveBeenCalledTimes(4)
  if (hot.status === 'rejected') {
    const again = service.checkRuntimeBackendUpdate()
    const recheck = await waitForSpawn(4)
    recheck.stdout.feed(checkReply)
    recheck.close(0)
    expect(await again).toMatchObject({ ...expected, remoteCommit: commit })
    // 同一提交的 SDK 不会再变，直接复用结论；求解无解可能因调整插件或补包而解开，必须重新求解。
    expect(hotUpdate.prepare).toHaveBeenCalledTimes(hot.requiresFullUpgrade ? 1 : 2)
  }
  expect(service.getStatus().isRunning).toBe(true)
  backend.stdout.feed(stoppedResultLine)
  backend.close(0)
})

it('只有明确强退且进程已退出才允许放弃等待正常停机', async () => {
  const { InitializationService } = await import('./initializationService')
  const init = new InitializationService(process.cwd())
  const stop = vi.spyOn(init.getBackendService(), 'stopBackend')
  try {
    stop.mockResolvedValue({
      success: false,
      termination: 'forced',
      processExited: true,
      error: '未正常退出',
    })
    await expect(init.stopDesktopStartup()).rejects.toThrow('未正常退出')
    await expect(init.stopDesktopStartup(true, undefined, undefined, true)).resolves.toBeUndefined()
    stop.mockResolvedValue({ success: false, termination: 'unknown', error: '进程状态未知' })
    await expect(init.stopDesktopStartup(true, undefined, undefined, true)).rejects.toThrow(
      '进程状态未知'
    )
  } finally {
    stop.mockRestore()
  }
})
