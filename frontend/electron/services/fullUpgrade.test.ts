import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { existsSync, readFileSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import AdmZip from 'adm-zip'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { registerAppUpdateHandlers } from '../ipc/appUpdateHandlers'
import type { AppUpdateSnapshot } from './appUpdateTypes'
import { sha256 } from './installedRelease'
import { StartupHandoff } from './startupHandoff'
import { activeManifest, OperationFailure } from './operationHandoffService'
import { digest, readJson, writeJson, type StartupOperation } from './startupOperation'

// 经过桌面 IPC、文件下载副本、原生锁、active.json 和安装命令，只替换应用外的进程及网络。
const io = vi.hoisted(() => ({
  commands: new Map<string, (...args: unknown[]) => unknown>(),
  fetch: vi.fn(),
  spawn: vi.fn(),
  runtime: vi.fn(),
  query: vi.fn(),
  input: vi.fn(),
  launch: vi.fn(),
  inspect: vi.fn(),
  packaged: false,
}))
vi.mock('electron', () => ({
  app: {
    get isPackaged() {
      return io.packaged
    },
    getVersion: () => '5.9.0',
  },
  dialog: {},
  ipcMain: { handle: (name: string, fn: () => void) => io.commands.set(name, fn) },
  session: { fromPartition: () => ({ fetch: io.fetch }) },
}))
vi.mock('../ipc/analyticsHandlers', () => ({ isApplicationWindowSender: () => true }))
vi.mock('./logger', () => ({ getLogger: () => ({ warn: vi.fn(), info: vi.fn(), error: vi.fn() }) }))
vi.mock('./runtime', async original => ({
  ...(await original<typeof import('./runtime')>()),
  resolveRuntimeLaunchConfig: io.launch,
  createRuntimeClient: io.runtime,
  readReleaseMetadata: io.query,
  readSolverInputPreview: io.input,
}))
vi.mock('node:child_process', () => ({
  spawn: io.spawn,
  execFile: (
    _exe: string,
    args: string[],
    _opts: { env?: { MAS_UPDATER_PATH?: string } },
    cb: (e: null, data: string) => void
  ) =>
    cb(
      null,
      _opts.env?.MAS_UPDATER_PATH
        ? JSON.stringify(io.inspect(_opts.env.MAS_UPDATER_PATH))
        : args.at(-1)?.startsWith('(Get-Process')
          ? '2026-01-02T00:00:00.000Z'
          : JSON.stringify([
              {
                pid: process.pid,
                started: 'test',
                name: 'test',
                executable: process.execPath,
                command: 'test',
              },
            ])
    ),
}))

const version = 'v5.10.0-beta.2'
const origin = 'v5.9.0'
const sourceCommit = 'a'.repeat(40)
const target = {
  appVersion: version,
  sdkVersion: '5.10.0b2',
  pythonVersion: '3.12.13',
  platform: 'win32-x64',
}
const archive = `AUTO-MAS-Setup-${version}-x64.zip`
const wheels = [{ package: 'demo', version: '2.0' }]
let selectedWheels: typeof wheels
const local = 'http://127.0.0.1:1'
const gate = {
  instanceId: 'backend-instance',
  leaseId: null as string | null,
  active: false,
  isDrained: false,
  creatingCount: 1,
  runningCount: 2,
  finishingCount: 1,
  exitReason: null,
  stopError: null as string | null,
  timedResumeFrom: '2026-01-02T00:01:02',
  ownerId: '',
  policy: '',
}
const backend = {
  upgradeBackendPid: 1234,
  getRuntimeApiEndpoints: () => ({ local }),
  requestHandoffControl: vi.fn(),
  stopForUpgrade: vi.fn(),
}
const trace: string[] = []
let root: string
let shared: string
let hash: string
const active = () => readJson<StartupOperation>(activeManifest(root))
const history = (id: string) =>
  readJson<StartupOperation>(join(root, 'runtime-state/operations/history', id + '.json'))
// renderer 调用 IPC 总是异步，包括读状态和确认方案。
const invoke = async (action: string, ...args: unknown[]): Promise<unknown> =>
  io.commands.get('app-update:' + action)!({}, ...args)
const status = async () => (await invoke('status')) as AppUpdateSnapshot
// renderer 自报的旧版本不得影响严格比较或升级区间。
const start = (v = version) =>
  invoke('start', v, { currentVersion: '5.7.0', settings: { Source: 'CNB' } })
function result(operationId: string, details: object) {
  return {
    success: true,
    protocolErrors: [],
    exitCode: 0,
    hello: { operationId, capabilities: ['operation.handoff.v1', 'candidate.solve.v1'] },
    result: { operationId, details: { operationId, ...details } },
  }
}
const solve = vi.fn()
const prepare = vi.fn()
const takeover = vi.fn()
const quit = vi.fn()
beforeEach(async () => {
  io.packaged = false
  vi.resetAllMocks()
  trace.length = 0
  selectedWheels = wheels
  root = mkdtempSync(join(tmpdir(), 'mas-full-upgrade-'))
  shared = join(root, 'shared.zip')
  writeJson(join(root, 'config/frontend_config.json'), { initializedVersion: origin })
  writeFileSync(join(root, '.auto-mas-version'), '5.9.0\nlegacy\n')
  writeJson(join(root, 'runtime/environment/venv/auto-mas-managed-plugins.marker'), {})
  const caps = { solverInput: 1, businessReadinessStages: 1, deferredBusinessStart: 1 }
  writeJson(join(root, 'repo/res/runtime-capabilities.json'), caps)
  const zip = new AdmZip()
  zip.addFile('AUTO-MAS-Setup.exe', Buffer.from('fixture, not executable'))
  writeFileSync(shared, zip.toBuffer())
  hash = (await sha256(shared))!
  io.launch.mockReturnValue({
    mode: 'managed',
    appRoot: root,
    dataRoot: root,
    runtimePath: 'runtime.exe',
  })
  io.fetch.mockImplementation(async (url: string) => {
    if (url.startsWith('https://cnb.cool/') && url.includes('/releases/tags/'))
      return Response.json({
        tag_name: version,
        assets: [{ name: archive, hash_algo: 'sha256', hash_value: hash }],
      })
    if (url.startsWith('https://api.github.com/'))
      return Response.json({
        tag_name: version,
        assets: [{ name: archive, digest: 'sha256:' + hash }],
      })
    if (url.endsWith(archive + '.json'))
      return Response.json({
        schemaVersion: 1,
        ...target,
        sourceCommit,
        archive,
        archiveSha256: hash,
      })
    if (url.endsWith(archive)) {
      expect(gate.active).toBe(true)
      expect(url).toContain('cnb.cool/')
      trace.push('download')
      return new Response(new Uint8Array(readFileSync(shared)))
    }
    expect(url).toContain('/' + sourceCommit + '/')
    if (url.endsWith('uv.lock')) return new Response('version=1')
    if (url.endsWith('.python-version')) return new Response(target.pythonVersion)
    return new Response('[project]\nversion="5.10.0b2"\ndependencies=["pydantic>=2"]')
  })
  vi.stubGlobal('fetch', async (url: URL) => {
    throw new Error('安装包不应通过业务后端下载：' + url.pathname)
  })
  io.query.mockImplementation(async (_, state, opts) => {
    if (opts.catalogTarget)
      state.catalog = {
        status: 'ok',
        originVersion: origin,
        targetVersion: version,
        presets: [{ packageName: 'demo' }],
        migrations: {},
        adapters: [],
        companions: [],
      }
    state.yanksChecked = true
    state.yanksStatus = 'ok'
  })
  io.input.mockImplementation(async (_, input) => ({
    status: 'ok',
    readyToSolve: true,
    baselineSdkVersion: '5.9.0',
    uninstallConflicts: [],
    plugins: [
      {
        packageName: 'demo',
        pluginName: 'demo',
        displayName: '测试插件',
        installedVersion: '1.0',
        action: 'keep',
      },
    ],
    solverInput: {
      schemaVersion: 1,
      operationId: input.operationId,
      requirements: ['demo>=1'],
      target: { ...target, targetSourceCommit: sourceCommit },
    },
  }))
  solve.mockImplementation(async ({ operationId: id, solverInput }) => {
    trace.push('solve')
    const dir = 'runtime-state/operations/' + id
    writeJson(join(root, dir, 'solver-input.json'), solverInput)
    const lockPath = dir + '/native.uv.lock'
    writeFileSync(join(root, lockPath), 'lock')
    return result(id, {
      wheels: selectedWheels,
      outcome: 'solved',
      lockPath,
      lockSizeBytes: 4,
      lockSha256: await sha256(join(root, lockPath)),
      uvVersion: '0.12.3',
    })
  })
  prepare.mockImplementation(async ({ operationId: id }) => {
    trace.push('prepare')
    const dir = 'runtime/candidates/' + id
    mkdirSync(join(root, dir, 'venv'), { recursive: true })
    return result(id, {
      wheels: selectedWheels,
      candidateDigest: digest('candidate'),
      venvDir: dir + '/venv',
      stagedSourceDir: dir + '/repo',
      verifiedAt: new Date().toISOString(),
      lockSha256: active()?.lock?.sha256,
    })
  })
  takeover.mockImplementation(async (action, id) => {
    trace.push(action)
    expect(active()?.operationId).toBe(id)
    if (action === 'settle' && active()?.stage === 'completed' && active()?.status === 'cancelled')
      rmSync(join(root, 'runtime/candidates', id), { recursive: true, force: true })
    if (action === 'backup-quiescent')
      return result(id, {
        oldBackendExited: true,
        backup: {
          executor: 'runtime_startup',
          verifiedAtStop: 'created_quiescent',
          backupId: id,
          archivePath: 'backup/AUTO-MAS-op-' + id + '.zip',
          archiveSha256: digest('backup'),
          directories: ['config', 'data', 'history'],
          completedAt: new Date().toISOString(),
          restoreRequiredBeforeConfigLoad: false,
        },
      })
    if (action === 'swap')
      return result(id, {
        oldBackendExited: true,
        nextStage: 'verifying_boot',
        environmentDigest: digest('new environment'),
      })
    return result(id, { oldBackendExited: true, cleanupPending: false })
  })
  io.runtime.mockReturnValue({
    appRoot: root,
    stop: async () => {},
    acquireOperationLock: async (_lost, locked) => {
      locked?.({
        writerPid: process.pid,
        parentPid: process.ppid,
        parentProcessName: 'explorer.exe',
      })
      return Object.assign(async () => {}, { installGuard: true })
    },
    baselineDigest: async ({ onState }) => {
      onState({
        stage: 'workspace.check',
        details: { workspace: { healthy: true, version: origin, commit: 'b'.repeat(40) } },
      })
      return result('', { environmentDigest: digest('baseline') })
    },
    solveCandidate: solve,
    prepareCandidate: prepare,
    operation: takeover,
    verifyCandidate: async ({ operationId: id, expectedDigest }) => {
      trace.push('verify')
      return result(id, {
        ...target,
        verified: true,
        wheels: selectedWheels,
        targetSourceCommit: sourceCommit,
        candidateDigest: expectedDigest,
        lockSha256: active()?.lock?.sha256,
        stagedSourceDir: 'runtime/candidates/' + id + '/repo',
      })
    },
    run: async (argv: string[]) => {
      if (argv[1] === 'identity')
        return result('', { pid: Number(argv[3]), startedAt: '2026-01-02T00:00:00.000Z' })
      if (argv[0] === 'environment') {
        if (!trace.includes('stop'))
          throw new OperationFailure(
            'BACKEND_STILL_RUNNING',
            'environment.ensure',
            true,
            '后端持锁'
          )
        return result('', {})
      }
      expect(argv.slice(0, 2)).toEqual(['workspace', 'stage'])
      expect(argv.at(-1)).toBe(sourceCommit)
      writeJson(
        join(
          root,
          'runtime/candidates',
          active()!.operationId,
          'repo/res/runtime-capabilities.json'
        ),
        caps
      )
      return result('', { staged: true, commit: sourceCommit })
    },
  })
  Object.assign(gate, {
    active: false,
    leaseId: null,
    isDrained: false,
    ownerId: '',
    policy: '',
    stopError: null,
    runningCount: 2,
  })
  backend.upgradeBackendPid = 1234
  backend.requestHandoffControl.mockImplementation(async (request, body) => {
    if (request === 'change-drain/begin') {
      trace.push('begin')
      expect(body.instanceId).toBe(gate.instanceId)
      Object.assign(gate, body, { active: true, leaseId: 'new-lease' })
    } else if (request === 'change-drain/abort') {
      expect(body.instanceId).toBe(gate.instanceId)
      if (body.ownerId === gate.ownerId && (!body.leaseId || body.leaseId === gate.leaseId)) {
        gate.leaseId = null
        trace.push('abort')
        gate.active = false
      }
      return Response.json({
        instanceId: gate.instanceId,
        releasedOwnerId: body.ownerId,
        accepting: !gate.active,
      })
    }
    return Response.json(gate)
  })
  backend.stopForUpgrade.mockImplementation(async (pid, leaseId) => {
    expect(leaseId).toBe('new-lease')
    expect(pid).toBe(backend.upgradeBackendPid)
    expect(gate.isDrained).toBe(true)
    expect(active()?.candidate).toBeTruthy()
    trace.push('stop')
  })
  io.spawn.mockImplementation(() => {
    trace.push('installer')
    const child = Object.assign(new EventEmitter(), { pid: 4321, unref: vi.fn() })
    queueMicrotask(() => child.emit('spawn'))
    return child
  })
  quit.mockImplementation(async () => {
    trace.push('quit')
  })
  registerAppUpdateHandlers({
    installRoot: root,
    updatesEnabled: true,
    updateTarget: 'install',
    window: () => null,
    backend: () => backend as never,
    backendUrl: () => local,
    ownsBackend: () => true,
    runEnvironmentOperation: operation => operation(),
    quit,
  })
})
afterEach(async () => {
  if (!['installing', 'failed', 'idle', 'cancelled'].includes((await status()).status))
    await invoke('cancel')
  vi.unstubAllGlobals()
  rmSync(root, { recursive: true, force: true })
})

async function preview() {
  const done = start().catch(error => error as Error)
  const { plan } = await vi.waitFor(async () => {
    const snapshot = await status()
    expect(snapshot.status, snapshot.message ?? '').toBe('confirming')
    return snapshot
  })
  expect(gate.active).toBe(false)
  expect(active()).toBeUndefined()
  expect(trace).toEqual(['solve'])
  expect(plan).toBeDefined()
  return { id: plan!.operationId, plan: plan!, done }
}

it.each(['签名无效', '版本过低', '无安装版本记录', '旧 Runtime', '仅 CNB', '日常查更', '正常'])(
  '独立更新器 %s：只在校验完整后交接，旧版本可回退',
  async mode => {
    const updater = join(root, 'updater', 'auto-mas-updater.exe')
    if (mode === '无安装版本记录') rmSync(join(root, '.auto-mas-version'))
    mkdirSync(join(root, 'updater'))
    if (mode === '旧 Runtime') {
      const client = io.runtime()
      io.runtime.mockReturnValue({
        ...client,
        acquireOperationLock: async () => Object.assign(async () => {}, { installGuard: false }),
      })
    } else writeFileSync(updater, 'old updater')
    const replacement = Buffer.from('signed updater fixture')
    const sha = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex')
    const name = `AUTO-MAS-Update-Manifest-${version}-x64.json`
    if (mode === '仅 CNB') writeFileSync(updater, replacement)
    const manifest = Buffer.from(
      JSON.stringify({
        updater:
          mode === '仅 CNB'
            ? {
                asset: 'auto-mas-updater.exe',
                updaterVersion: 'v0.1.1',
                size: replacement.length,
                sha256: sha(replacement),
              }
            : undefined,
        version,
        minUpdaterVersion: mode === '版本过低' ? 'v0.2.0' : 'v0.1.1',
        full: { asset: `AUTO-MAS-Full-${version}-x64.maspkg`, sha256: 'c'.repeat(64), size: 10 },
        deltas: [],
      })
    )
    const fetch = io.fetch.getMockImplementation()!
    io.fetch.mockImplementation(async (url: string) => {
      if (mode === '仅 CNB' && new URL(url).hostname !== 'cnb.cool') throw new Error('仅 CNB 可用')
      if (url.startsWith('https://mirrorchyan.com/')) {
        expect(new URL(url).searchParams.has('cdk')).toBe(false)
        return Response.json({ code: 0, data: { version_name: origin } })
      }
      if (url.endsWith('/updater.json'))
        return Response.json({
          asset: 'auto-mas-updater.exe',
          updaterVersion: 'v0.1.1',
          size: replacement.length,
          sha256: sha(replacement),
        })
      if (url.endsWith(name)) return new Response(new Uint8Array(manifest))
      if (url.includes('/releases/tags/'))
        return Response.json({
          tag_name: version,
          assets: [
            { name: archive, hash_algo: 'sha256', hash_value: hash },
            { name, hash_algo: 'sha256', hash_value: sha(manifest) },
          ],
        })
      return fetch(url)
    })
    const file = join(root, 'download.exe')
    writeFileSync(file, replacement)
    vi.stubGlobal('fetch', async (url: URL, options: RequestInit) => {
      const body = JSON.parse(String(options.body))
      if (url.pathname.endsWith('/request')) {
        expect(gate.active).toBe(false)
        expect(body.request).toMatchObject({
          url: 'https://github.com/AUTO-MAS-Project/AUTO-MAS-Setup/releases/download/v0.1.1/auto-mas-updater.exe',
          content_hash: sha(replacement),
        })
        return Response.json({ accepted: true })
      }
      if (url.pathname.endsWith('/query'))
        return Response.json({ data: { state: 'succeeded', path: file } })
      expect(url.pathname).toBe('/api/download/release')
      return Response.json({ code: 200 })
    })
    io.inspect.mockImplementation(path => ({
      version: path === updater && mode !== '仅 CNB' ? '0.1.0' : '0.1.1',
      busy: false,
      signed: path === updater || mode !== '签名无效',
    }))
    if (mode === '日常查更') {
      io.packaged = true
      const settings = { Source: 'MirrorChyan', MirrorChyanCDK: 'private-test-fixture' }
      const check = () => invoke('check', { currentVersion: origin, settings })
      await expect(check()).resolves.toMatchObject({ if_need_update: false })
      await check()
      await vi.waitFor(() => expect(readFileSync(updater)).toEqual(replacement))
      expect(io.fetch.mock.calls.filter(([url]) => url.endsWith('/updater.json'))).toHaveLength(1)
      expect(readFileSync(updater + '.bak', 'utf8')).toBe('old updater')
      expect(active()).toBeUndefined()
      expect(gate.active).toBe(false)
      expect(io.spawn).not.toHaveBeenCalled()
      return
    }
    const { id, done } = await preview()
    gate.isDrained = true
    await invoke('confirm', id, 'wait')
    if (mode === '仅 CNB') {
      expect(await done).toEqual({ code: 200 })
      expect(io.spawn.mock.calls[0][1]).toContain('/UPDATE')
      expect(active()?.candidate?.updateManifestSha256).toBe('sha256:' + sha(manifest))
      return
    }
    if (mode === '无安装版本记录' || mode === '旧 Runtime') {
      expect(await done).toEqual({ code: 200 })
      expect(trace).toContain('download')
      expect(io.spawn.mock.calls[0][1]).toContain('/WAITFOREXIT')
      expect(active()?.candidate?.updateManifestSha256).toBeUndefined()
      return
    }
    if (mode !== '正常') {
      expect(await done).toBeInstanceOf(Error)
      expect(active()).toBeUndefined()
      expect(readFileSync(updater, 'utf8')).toBe('old updater')
      expect(io.spawn).not.toHaveBeenCalled()
      expect(trace).toEqual(['solve'])
      return
    }
    expect(await done).toEqual({ code: 200 })
    expect(readFileSync(updater)).toEqual(replacement)
    expect(readFileSync(updater + '.bak', 'utf8')).toBe('old updater')
    expect(active()).toMatchObject({
      provenance: {
        initiator: 'full_upgrade',
        writerPid: process.pid,
        parentProcessName: 'explorer.exe',
        writerAppVersion: origin,
      },
      candidate: {
        installerPath: 'updater/auto-mas-updater.exe',
        installerSha256: 'sha256:' + sha(replacement),
        updateManifestSha256: 'sha256:' + sha(manifest),
      },
    })
    const records = readFileSync(join(root, 'runtime-state/operations', id, 'trace.ndjson'), 'utf8')
      .trim()
      .split('\n')
      .map(line => JSON.parse(line))
    expect(records[0].stage).toBe('draining_and_preparing')
    expect(records.at(-1)).toMatchObject({
      stage: 'handoff_pending',
      status: 'waiting_handoff',
      bootSessionId: active()!.provenance!.bootSessionId,
    })
    expect(io.spawn.mock.calls[0].slice(0, 2)).toEqual([
      updater,
      ['/UPDATE', '/DIR=' + root, '/TARGET=' + version, '/OPERATION_ID=' + id, '/SILENT'],
    ])
    expect(trace).not.toContain('download')
  }
)

it.each(['5.8.0', '5.9.0'])('按已安装版本拒绝 %s，不查询或封口', async v => {
  await expect(start(v)).rejects.toThrow(/回退|无需升级/)
  expect(io.fetch).not.toHaveBeenCalled()
})
it.each(['无清单', '无安装包', '无摘要', '摘要不符'])(
  '%s：不能把 CNB 下载当成已验证的 T12 发版',
  async kind => {
    const assets =
      kind === '无安装包'
        ? []
        : [
            {
              name: archive,
              digest:
                kind === '无摘要'
                  ? undefined
                  : 'sha256:' + (kind === '摘要不符' ? 'f'.repeat(64) : hash),
            },
          ]
    const fetch = io.fetch.getMockImplementation()!
    io.fetch.mockImplementation(async (url: string) => {
      if (url.includes('/releases/tags/'))
        return Response.json({
          tag_name: version,
          assets: assets.map(a => ({ ...a, hash_algo: 'sha256', hash_value: a.digest?.slice(7) })),
        })
      if (kind === '无清单' && url.endsWith('.zip.json')) return new Response('', { status: 404 })
      return fetch(url)
    })
    await expect(start()).rejects.toThrow(/清单/)
    expect(gate.active).toBe(false)
    expect(trace).toEqual([])
    expect(active()).toBeUndefined()
    expect(await status()).toMatchObject({
      preflightFailed: true,
      message: expect.stringMatching(/清单/),
    })
    expect((await status()).conflictPreview).toBeUndefined()
  }
)
it('首次宿主依赖未取得时保留预检原因，重试无需先创建操作', async () => {
  const read = io.fetch.getMockImplementation()!
  io.fetch.mockImplementation(async (url: string) =>
    url.includes('/' + sourceCommit + '/') ? new Response('', { status: 503 }) : read(url)
  )
  await expect(start()).rejects.toThrow('未能取得目标版本的宿主依赖')
  expect(await status()).toMatchObject({ preflightFailed: true, conflictPreview: undefined })
  expect(active()).toBeUndefined()
  expect(gate.active).toBe(false)
  io.fetch.mockImplementation(read)
  const { done } = await preview()
  await invoke('cancel')
  await done
})
it('预览只读，拒绝、过期按钮和非法策略都不能封口', async () => {
  const { id, plan, done } = await preview()
  expect(plan).toMatchObject({
    taskCount: 4,
    changes: { resolved: [{ packageName: 'demo', version: '2.0' }] },
  })
  expect(io.input.mock.calls[0][0]).toEqual({ kind: 'online', baseUrl: local })
  expect(io.input.mock.calls[0][1]).toMatchObject({
    operationKind: 'full_upgrade',
    target: { originAppVersion: origin, ...target },
    includePresets: false,
  })
  expect(io.query.mock.calls[0][2].catalogTarget).toEqual({
    appVersion: version,
    originAppVersion: origin,
  })
  await expect(invoke('confirm', id + 'old', 'wait')).rejects.toThrow(/失效/)
  await expect(invoke('confirm', id, 'force')).rejects.toThrow(/失效/)
  await invoke('cancel')
  await done
  expect((await status()).status).toBe('cancelled')
  expect(trace).toEqual(['solve'])
})
it.each(['wait', 'stop'])('%s：两支都成功，Runtime 确认退出后只交接同一编号', async policy => {
  const { id, done } = await preview()
  gate.isDrained = policy === 'stop'
  const confirmation = invoke('confirm', id, policy)
  await Promise.all([confirmation, expect(invoke('confirm', id, policy)).rejects.toThrow(/失效/)])
  if (policy === 'wait') {
    await vi.waitFor(async () =>
      expect(active()?.candidate, (await status()).message ?? '').toBeTruthy()
    )
    expect(active()).toMatchObject({
      kind: 'full_upgrade',
      operationId: id,
      stage: 'handoff_pending',
      status: 'waiting_handoff',
      userDecisions: { inFlightTaskPolicy: policy },
      processHandoff: { changeGateOwnerId: 'operation:' + id, oldBackend: null },
    })
    expect(backend.stopForUpgrade).not.toHaveBeenCalled()
    gate.isDrained = true
  }
  expect(await done).toEqual({ code: 200 })
  expect(trace).toEqual([
    'solve',
    'begin',
    'download',
    'prepare',
    'stop',
    'verify-takeover',
    'installer',
    'quit',
  ])
  expect(gate).toMatchObject({ ownerId: 'operation:' + id, policy })
  const [exe, args] = io.spawn.mock.calls[0]
  expect(args).toContain('/OPERATION_ID=' + id)
  expect(args).toContain('/WAITFOREXIT')
  expect(args).not.toContain('/FORCECLOSEAPPLICATIONS')
  expect(active()).toMatchObject({
    kind: 'full_upgrade',
    target: { appVersion: version, originAppVersion: origin },
    candidate: { installerSha256: 'sha256:' + (await sha256(exe)) },
    lock: { sizeBytes: 4, preservedVerbatim: true },
    processHandoff: {
      oldBackend: {
        pid: 1234,
        exitedAt: expect.any(String),
        timedResumeFrom: gate.timedResumeFrom,
        exitReason: 'update_restart',
      },
    },
  })
})

it('补装区间未查全可重试，重算后仍须再次确认', async () => {
  const queryIssues = [{ reason: 'target_mismatch' }]
  io.query.mockResolvedValueOnce({
    code: 'RELEASE_CATALOG_UNAVAILABLE',
    message: '补装查询失败',
    queryIssues,
  })
  await expect(start()).rejects.toThrow('补装查询失败')
  const initial = (await status()).conflictPreview!.operationId
  expect((await status()).conflictReport).toMatchObject({
    code: 'RELEASE_CATALOG_UNAVAILABLE',
    queryIssues,
    outcome: 'query_incomplete',
    retryable: true,
  })
  expect(trace).toEqual([])
  const retry = invoke('recalculate', initial)
  await vi.waitFor(async () => expect((await status()).status).toBe('confirming'))
  expect((await status()).plan?.operationId).toBe(initial)
  expect(gate.active).toBe(false)
  await invoke('cancel')
  await retry
})
it('无解后拒绝过期批次和未列出的卸载项', async () => {
  solve.mockResolvedValueOnce({
    conflictReport: {
      stage: 'candidate.solve',
      code: 'DEPENDENCY_UNSOLVABLE',
      outcome: 'unsolvable',
      retryable: false,
      message: '无法同时满足',
      conflicts: [],
    },
  })
  await expect(start()).rejects.toThrow('无法同时满足')
  const id = (await status()).conflictPreview!.operationId
  expect((await status()).conflictReport).toMatchObject({ outcome: 'unsolvable' })
  await expect(invoke('recalculate', 'stale', ['demo'])).rejects.toThrow(/失效/)
  await expect(invoke('recalculate', id, ['unknown'])).rejects.toThrow(/卸载项/)
  expect(gate.active).toBe(false)
  expect(solve).toHaveBeenCalledOnce()
})
it.each([true, false])('队列为零时用真实排空状态提示后台工作，isDrained=%s', async drained => {
  const previous = [gate.creatingCount, gate.finishingCount]
  try {
    Object.assign(gate, {
      creatingCount: 0,
      runningCount: 0,
      finishingCount: 0,
      isDrained: drained,
    })
    const { plan, done } = await preview()
    expect(plan).toMatchObject({ taskCount: 0, hasBackgroundWork: !drained })
    await invoke('cancel')
    await done
  } finally {
    ;[gate.creatingCount, gate.finishingCount] = previous
  }
})

it('GitHub 换 CNB 的 IPC 不等排空，两次下载校验同一摘要，仍可按原资格取消', async () => {
  const entered = Promise.withResolvers<void>()
  const original = io.fetch.getMockImplementation()!
  const urls: string[] = []
  io.fetch.mockImplementation(async (url: string, init: RequestInit) => {
    if (url.endsWith(archive)) {
      urls.push(url)
      if (url.includes('github.com')) {
        entered.resolve()
        return new Promise<Response>((_, reject) =>
          init.signal!.addEventListener('abort', () => reject(init.signal!.reason), { once: true })
        )
      }
    }
    return original(url, init)
  })
  vi.stubGlobal('fetch', async (url: URL, init: RequestInit) => {
    expect(url.pathname).toBe('/api/setting/update')
    expect(JSON.parse(String(init.body)).data.Update.Source).toBe('CNB')
    return Response.json({ code: 200 })
  })
  const done = invoke('start', version, {
    currentVersion: origin,
    settings: { Source: 'GitHub' },
  })
  await vi.waitFor(async () => expect((await status()).status).toBe('confirming'))
  const id = (await status()).plan!.operationId
  await invoke('confirm', id, 'wait')
  await entered.promise
  let acknowledged = false
  const switching = invoke('switch').then(() => (acknowledged = true))
  try {
    await vi.waitFor(() => expect(active()?.stage).toBe('handoff_pending'))
    expect(acknowledged).toBe(true)
    expect(urls).toEqual([
      expect.stringContaining('github.com/'),
      expect.stringContaining('cnb.cool/'),
    ])
    expect(active()?.candidate?.installerSha256).toMatch(/^sha256:/)
    expect(gate).toMatchObject({
      ownerId: 'operation:' + id,
      leaseId: 'new-lease',
      isDrained: false,
    })
    expect(backend.stopForUpgrade).not.toHaveBeenCalled()
  } finally {
    await invoke('cancel')
    await Promise.all([switching, done])
  }
  expect((await status()).status).toBe('cancelled')
  expect(gate.active).toBe(false)
})
it('任务数不全不能当成 0，预览后 Python 重启则拒绝过期方案', async () => {
  gate.runningCount = NaN
  const { id, plan, done } = await preview()
  expect(plan.taskCount).toBeNull()
  backend.upgradeBackendPid++
  await invoke('confirm', id, 'wait')
  expect(await done).toBeInstanceOf(Error)
  expect(trace).toEqual(['solve'])
})
it.each([
  ['ZIP', 'installer.prepare', 'STARTUP_HANDOFF_FAILED'],
  ['候选', 'candidate.verify', 'CANDIDATE_INVALID'],
  ['停止失败', 'change-drain', 'STARTUP_HANDOFF_FAILED'],
])('%s 分支失败，记录具体阶段，恢复受理且不安装', async (mode, failedStage, code) => {
  const { id, done } = await preview()
  if (mode === 'ZIP') writeFileSync(shared, 'changed')
  if (mode === '候选')
    prepare.mockRejectedValueOnce(
      new OperationFailure('CANDIDATE_INVALID', 'candidate.verify', true, '候选未通过')
    )
  if (mode === '停止失败') {
    const respond = backend.requestHandoffControl.getMockImplementation()!
    backend.requestHandoffControl.mockImplementationOnce(async (...args) => {
      const sealed = await respond(...args)
      gate.stopError = '停止失败'
      return sealed
    })
  }
  await invoke('confirm', id, 'stop')
  expect(await done).toBeInstanceOf(Error)
  expect((await status()).status).toBe('failed')
  expect(trace).toContain('abort')
  expect(gate.active).toBe(false)
  if (mode === 'ZIP') expect(prepare).not.toHaveBeenCalled()
  expect(history(id)).toMatchObject({
    status: 'cancelled',
    failureEvidence: { outcome: 'prepare_failed', failedStage, code, retryable: true },
  })
  expect(active()).toBeUndefined()
  expect(backend.stopForUpgrade).not.toHaveBeenCalled()
  expect(io.spawn).not.toHaveBeenCalled()
})
it.each(['取消', '锁变更', '安装程序变更', '候选丢失', '归属变化', '同名重封', '恢复失败'])(
  '候选比排空先完成：%s 时不安装',
  async mode => {
    const { id, done } = await preview()
    await invoke('confirm', id, 'wait')
    await vi.waitFor(() => expect(active()?.candidate).toBeTruthy())
    const op = active()!
    if (mode === '取消' || mode === '恢复失败') {
      if (mode === '恢复失败')
        backend.requestHandoffControl.mockRejectedValueOnce(new Error('offline'))
      const cancel = invoke('cancel')
      if (mode === '恢复失败') await expect(cancel).rejects.toThrow(/恢复接单/)
      else await cancel
    } else {
      if (mode === '锁变更') writeFileSync(join(root, op.lock!.path), 'tampered')
      if (mode === '安装程序变更')
        writeFileSync(join(root, op.candidate!.installerPath!), 'tampered')
      if (mode === '候选丢失')
        rmSync(join(root, 'runtime/candidates', id, 'venv'), { recursive: true })
      if (mode === '归属变化') gate.ownerId = 'someone-else'
      if (mode === '同名重封') gate.leaseId = 'newer'
      gate.isDrained = true
    }
    await done
    expect((await status()).status).toBe(mode === '取消' ? 'cancelled' : 'failed')
    if (mode === '归属变化' || mode === '同名重封') expect(trace).not.toContain('abort')
    else if (mode !== '恢复失败') expect(gate.active).toBe(false)
    if (mode === '恢复失败' || mode === '归属变化' || mode === '同名重封') {
      expect((await status()).restartRequired).toBe(true)
      expect(active()).toMatchObject({
        operationId: id,
        status: 'needs_repair',
        failureEvidence: {
          code: 'RESUME_UNCONFIRMED',
          failedStage: 'change-drain/abort',
          outcome: 'prepare_failed',
        },
      })
      expect(history(id)).toBeUndefined()
    } else {
      expect(active()).toBeUndefined()
      if (mode === '取消') expect(existsSync(join(root, 'runtime/candidates', id))).toBe(false)
    }
    expect(backend.stopForUpgrade).not.toHaveBeenCalled()
    expect(io.spawn).not.toHaveBeenCalled()
  }
)
it.each([
  ['后端关停失败', 'close'],
  ['退出未核实', 'verify-takeover'],
  ['关停时安装器变更', 'installer.verify'],
  ['安装器启动失败', 'installer.launch'],
])('%s：保留原交接和故障阶段，不假报已安装', async (mode, failedStage) => {
  const { id, done } = await preview()
  gate.isDrained = true
  if (mode === '后端关停失败') backend.stopForUpgrade.mockRejectedValueOnce(new Error('forced'))
  if (mode === '退出未核实') takeover.mockResolvedValueOnce(result(id, { oldBackendExited: false }))
  if (mode === '关停时安装器变更')
    backend.stopForUpgrade.mockImplementationOnce(async () => {
      writeFileSync(join(root, active()!.candidate!.installerPath!), 'tampered')
    })
  if (mode === '安装器启动失败')
    io.spawn.mockImplementationOnce(() => {
      throw new Error('spawn')
    })
  await invoke('confirm', id, 'wait')
  expect(await done).toBeInstanceOf(Error)
  expect((await status()).status).toBe('failed')
  expect(active()).toMatchObject({
    operationId: id,
    status: 'needs_repair',
    failureEvidence: { outcome: 'prepare_failed', failedStage },
  })
  expect((await status()).restartRequired).toBe(true)
  await expect(start()).rejects.toThrow(/重启应用/)
  if (mode !== '安装器启动失败') {
    expect(active()?.processHandoff.oldBackend?.exitedAt).toBeUndefined()
    expect(io.spawn).not.toHaveBeenCalled()
  }
  expect(quit).not.toHaveBeenCalled()
})

it('新版本启动重读同一区间、重算且只复核同锁候选，保留停机时定时任务水位', async () => {
  const { id, done } = await preview()
  gate.isDrained = true
  await invoke('confirm', id, 'wait')
  expect(await done).toEqual({ code: 200 })
  // 用独立文件夹模拟 T12 完成的文件替换，不运行安装器。
  const hashes: Record<string, string> = {}
  for (const asset of ['version-plugins.json', 'solver-input.json']) {
    const name = 'resources/preset/' + asset
    writeJson(join(root, name), {
      target: { ...target, targetSourceCommit: sourceCommit },
      hostDependencies: [],
      hostConstraints: [],
    })
    hashes[name] = (await sha256(join(root, name)))!
  }
  const manifest = join(root, 'resources/preset/release.json')
  writeJson(manifest, { schemaVersion: 1, ...target, sourceCommit, sha256: hashes })
  writeFileSync(join(root, '.auto-mas-version'), version + '\n' + (await sha256(manifest)))
  const confirm = vi.fn(async () => true)
  const startForHandoff = vi.fn(async () => ({ success: true }))
  const newer = new StartupHandoff(
    io.launch(),
    {
      startForHandoff,
      activateAfterHandoff: vi.fn(),
      stopForHandoff: vi.fn(),
      getStatus: vi.fn(() => ({ isRunning: false })),
    } as never,
    confirm
  )
  await expect(newer.run(version, origin, vi.fn())).resolves.toMatchObject({ success: true })
  expect(io.input.mock.calls[1][1]).toMatchObject({
    operationId: id,
    operationKind: 'full_upgrade',
    target: { originAppVersion: origin, ...target },
  })
  expect(solve).toHaveBeenCalledTimes(2)
  expect(prepare).toHaveBeenCalledOnce()
  expect(confirm).not.toHaveBeenCalled()
  expect(trace.slice(-5)).toEqual(['solve', 'verify', 'backup-quiescent', 'swap', 'settle'])
  expect(startForHandoff).toHaveBeenCalledWith(
    expect.objectContaining({
      AUTO_MAS_OPERATION_ID: id,
      AUTO_MAS_START_REASON: 'update_restart',
      AUTO_MAS_TIMED_RESUME_FROM: gate.timedResumeFrom,
    }),
    true,
    expect.anything()
  )
})

const conflict = (outcome: 'unsolvable' | 'query_incomplete') => ({
  conflictReport: {
    stage: 'candidate.solve',
    code: outcome === 'unsolvable' ? 'DEPENDENCY_UNSOLVABLE' : 'NETWORK_UNAVAILABLE',
    outcome,
    retryable: outcome === 'query_incomplete',
    message: outcome === 'unsolvable' ? '测试冲突' : '镜像暂未查全',
    conflicts: [],
  },
})

it('整包无解只能在插件中心卸载，重试保留原撤包排除', async () => {
  solve.mockResolvedValueOnce(conflict('unsolvable'))
  await expect(start()).rejects.toThrow('测试冲突')
  const id = (await status()).conflictPreview!.operationId
  expect((await status()).conflictPreview!.choices).toEqual([])
  await expect(invoke('recalculate', id, ['demo'])).rejects.toThrow(/插件中心/)
  const query = io.query.getMockImplementation()!
  io.query.mockImplementationOnce(async (source, state, opts) => {
    state.excludedVersions.demo = ['1.1']
    return query(source, state, opts)
  })
  solve.mockResolvedValueOnce(conflict('query_incomplete'))
  await expect(invoke('recalculate', id)).rejects.toThrow('镜像暂未查全')
  expect((await status()).conflictReport).toMatchObject({
    outcome: 'query_incomplete',
    retryable: true,
  })
  expect((await status()).conflictPreview).toMatchObject({ operationId: id, choices: [] })
  await expect(invoke('recalculate', id, [])).rejects.toThrow(/原方案|查全/)
  expect(solve).toHaveBeenCalledTimes(2)
  const retry = invoke('recalculate', id)
  await vi.waitFor(async () => expect((await status()).status).toBe('confirming'))
  expect((await status()).plan).toMatchObject({
    operationId: id,
    changes: { uninstalls: [] },
  })
  expect(io.input.mock.lastCall?.[1]).toMatchObject({
    confirmedUninstalls: [],
    excludedVersions: { demo: ['1.1'] },
  })
  expect(gate.active).toBe(false)
  await invoke('cancel')
  await retry
})

it.each(['发行清单', '宿主依赖'])('%s 失联后仅重试同编号，保留原排除且不隐式卸载', async part => {
  const query = io.query.getMockImplementation()!
  io.query.mockImplementationOnce(async (source, state, opts) => {
    state.excludedVersions.demo = ['1.1']
    return query(source, state, opts)
  })
  solve.mockResolvedValueOnce(conflict('unsolvable'))
  await expect(start()).rejects.toThrow('测试冲突')
  const id = (await status()).conflictPreview!.operationId

  const fetch = io.fetch.getMockImplementation()!
  io.fetch.mockImplementation(async (url: string) => {
    if (
      part === '发行清单' ? url.endsWith(archive + '.json') : url.includes('/' + sourceCommit + '/')
    )
      return new Response('', { status: 503 })
    return fetch(url)
  })
  await expect(invoke('recalculate', id)).rejects.toThrow(/清单|依赖/)
  expect((await status()).conflictReport).toMatchObject({
    outcome: 'query_incomplete',
    retryable: true,
  })
  expect((await status()).conflictPreview).toMatchObject({ operationId: id, choices: [] })
  await expect(invoke('recalculate', id, [])).rejects.toThrow(/原方案/)
  expect(gate.active).toBe(false)
  expect(solve).toHaveBeenCalledOnce()

  io.fetch.mockImplementation(fetch)
  const retry = invoke('recalculate', id)
  await vi.waitFor(async () => expect((await status()).status).toBe('confirming'))
  expect((await status()).plan).toMatchObject({
    operationId: id,
    changes: { uninstalls: [] },
  })
  expect(io.input.mock.lastCall?.[1]).toMatchObject({
    confirmedUninstalls: [],
    excludedVersions: { demo: ['1.1'] },
  })
  expect(active()).toBeUndefined()
  await invoke('cancel')
  await retry
})

it('冲突重试仍只预览，确认后沿用原编号且不携带旧卸载选择', async () => {
  solve.mockResolvedValueOnce(conflict('unsolvable'))
  await expect(start()).rejects.toThrow('测试冲突')
  const id = (await status()).conflictPreview!.operationId
  await expect(invoke('recalculate', id, ['demo'])).rejects.toThrow(/插件中心/)
  expect(active()).toBeUndefined()
  expect(gate.active).toBe(false)
  expect(prepare).not.toHaveBeenCalled()
  expect(io.spawn).not.toHaveBeenCalled()
  const recalculate = invoke('recalculate', id)
  await vi.waitFor(async () => expect((await status()).status).toBe('confirming'))
  expect((await status()).plan).toMatchObject({ operationId: id, changes: { uninstalls: [] } })
  gate.isDrained = true
  await invoke('confirm', id, 'wait')
  await recalculate
  expect(active()?.userDecisions.confirmedUninstalls).toEqual([])
  expect(active()?.operationId).toBe(id)
})
it('后端明确拒绝且本轮封口仍有效，恢复接单，不锁死安装按钮', async () => {
  const { id, done } = await preview()
  gate.isDrained = true
  backend.stopForUpgrade.mockRejectedValueOnce(
    new OperationFailure('CLOSE_REFUSED', 'close', true, '未关停', true)
  )
  await invoke('confirm', id, 'wait')
  expect(await done).toBeInstanceOf(Error)
  expect(await status()).toMatchObject({ status: 'failed', restartRequired: false })
  expect(gate.active).toBe(false)
  expect(active()).toBeUndefined()
  expect(io.spawn).not.toHaveBeenCalled()
  expect(quit).not.toHaveBeenCalled()
})

it.each([
  ['CNB', 'GitHub'],
  ['GitHub', 'CNB'],
  ['MirrorChyan', 'GitHub'],
])('首选 %s 的官方元数据不可用时，改从 %s 同时取清单和包摘要', async (setting, available) => {
  const fetch = io.fetch.getMockImplementation()!
  const seen: string[] = []
  io.fetch.mockImplementation(async (url: string, opts) => {
    if (url.includes('/releases/')) {
      const source = url.includes('cnb.cool') ? 'CNB' : 'GitHub'
      expect(opts.headers.Accept).toBe('application/json')
      seen.push(source)
      if (source !== available) return new Response('', { status: 503 })
    }
    return fetch(url)
  })
  const done = invoke('start', version, { currentVersion: origin, settings: { Source: setting } })
  await vi.waitFor(async () => expect((await status()).status).toBe('confirming'))
  const primary = available === 'CNB' ? 'GitHub' : 'CNB'
  expect(seen).toEqual([primary, primary, available, available])
  await invoke('cancel')
  await done
})
it.each([false, true])('取消后先确认解封，清理被占用时保留结案记录 %s', async pending => {
  const { id, done } = await preview()
  await invoke('confirm', id, 'wait')
  await vi.waitFor(() => expect(active()?.candidate).toBeTruthy())
  const respond = backend.requestHandoffControl.getMockImplementation()!
  let finish!: () => void
  const stopped = new Promise<void>(resolve => {
    finish = resolve
  })
  const requests: string[] = []
  backend.requestHandoffControl.mockImplementation(async (...args) => {
    requests.push(args[0])
    if (args[0] === 'change-drain/abort') await stopped
    return respond(...args)
  })
  const cancelling = invoke('cancel')
  await vi.waitFor(() => expect(requests).toEqual(['change-drain/abort']))
  expect(active()?.operationId).toBe(id)
  expect(gate.active).toBe(true)
  if (pending) takeover.mockResolvedValueOnce(result(id, { cleanupPending: true }))
  finish()
  await cancelling
  await done
  if (pending) {
    expect(active()).toMatchObject({ operationId: id, stage: 'completed', status: 'cancelled' })
    expect(history(id)).toBeUndefined()
  } else expect(active()).toBeUndefined()
  expect((await status()).status).toBe('cancelled')
})
