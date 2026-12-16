import { mkdtempSync, mkdirSync, existsSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { activeManifest } from './operationHandoffService'
import { StartupHandoff } from './startupHandoff'
import type { InitializationProgress } from './initializationService'
import { StartupPluginPreview } from './startupPluginPreview'
import {
  digest,
  newOperation,
  readJson,
  writeJson,
  type StartupOperation,
} from './startupOperation'
import { sha256 } from './installedRelease'

const boundary = vi.hoisted(() => ({
  create: vi.fn(),
  query: vi.fn(),
  input: vi.fn(),
  confirm: vi.fn(),
}))
vi.mock('./backendService', () => ({
  BackendService: class {
    getStatus = backend.getStatus
    startForHandoff = backend.startForHandoff
    activateAfterHandoff = backend.activateAfterHandoff
    stopForHandoff = backend.stopForHandoff
    stopBackendForApplicationExit = backend.stopBackendForApplicationExit
    localWindowExitProof = backend.localWindowExitProof
    reserveLocalWindowExit = backend.reserveLocalWindowExit
  },
}))
vi.mock('electron', () => ({ app: undefined, dialog: {} }))
vi.mock('./runtime', async importOriginal => ({
  ...(await importOriginal<typeof import('./runtime')>()),
  createRuntimeClient: boundary.create,
  readReleaseMetadata: boundary.query,
  readSolverInputPreview: boundary.input,
}))

const version = 'v5.10.0-beta.2'
const origin = 'v5.9.0'
const commit = 'a'.repeat(40)
const oldCommit = 'b'.repeat(40)
const sdk = '5.10.0b2'
const identity = { sdkVersion: sdk, platform: 'win32-x64', pythonVersion: '3.12.13' }
const release = { appVersion: version, sourceCommit: commit, ...identity }
const caps = { solverInput: 1, businessReadinessStages: 1, deferredBusinessStart: 1 }
const capabilities = ['operation.handoff.v1', 'candidate.solve.v1']
const wheels = [{ package: 'auto-mas-test', version: '2.0' }]
const candidateDigest = digest('candidate')
const environmentDigest = digest('installed')
let root: string
let config: string
let file: string
let service: StartupHandoff
let preview: StartupPluginPreview
let actions: string[]
let current: { version: string; commit: string }
let lastId: string
let swapApplied: boolean
let swapFailed: boolean
let swapFailureCode: string
let dataRestored: boolean
const backend = {
  getStatus: vi.fn(),
  startForHandoff: vi.fn(),
  stopForHandoff: vi.fn(),
  activateAfterHandoff: vi.fn(),
  stopBackendForApplicationExit: vi.fn(),
  localWindowExitProof: vi.fn(),
  reserveLocalWindowExit: vi.fn(),
}
function active() {
  return readJson<StartupOperation>(file)!
}
function result(operationId: string, details: Record<string, unknown>) {
  return {
    success: true,
    exitCode: 0,
    protocolErrors: [],
    hello: { operationId, capabilities },
    result: { operationId, details: { operationId, ...details } },
  }
}
function path(name: string) {
  const p = join(root, name)
  mkdirSync(dirname(p), { recursive: true })
  return p
}

const operation = vi.fn(async (action: string, id: string) => {
  const op = active()
  expect(op.operationId).toBe(id)
  actions.push(action)
  const previous = 'runtime/previous/' + id
  const details: Record<string, unknown> = { oldBackendExited: true, environmentDigest }
  if (action === 'backup-quiescent') {
    expect(op.stage).toBe('backing_up')
    details.backup = {
      executor: 'runtime_startup',
      verifiedAtStop: 'created_quiescent',
      backupId: id,
      archivePath: 'backup/AUTO-MAS-op-' + id + '.zip',
      archiveSha256: digest('zip'),
      directories: ['config', 'data', 'history'],
      completedAt: new Date().toISOString(),
      restoreRequiredBeforeConfigLoad: false,
    }
  }
  if (action === 'swap') {
    if (swapFailed && !swapApplied)
      return {
        ...result(id, { code: swapFailureCode, retryable: true }),
        success: false,
        exitCode: 1,
      }
    expect(op.stage).toBe('swapping')
    expect(op.backup.verifiedAtStop).toBe('created_quiescent')
    details.nextStage = 'verifying_boot'
    if (op.kind !== 'first_run') details.preservedPrevious = { venvDir: previous + '/venv' }
  }
  if (action === 'recover') {
    expect(op.stage).toBe('rolling_back')
    if (op.kind === 'full_upgrade') details.recoveryResult = 'retained_new_sdk_restored_data'
    else
      Object.assign(details, {
        recoveryResult: 'restored_previous',
        skippedCommit: commit,
        dataRestored,
        restoreManifest: file,
      })
  }
  if (action === 'discard-candidate') {
    expect(op.status).toBe('needs_repair')
    details.cleanupPending = false
  }
  if (action === 'settle') {
    expect(['completed', 'rolling_back']).toContain(op.stage)
    details.cleanupPending = false
  }
  return result(id, details)
})

beforeEach(async () => {
  vi.clearAllMocks()
  root = mkdtempSync(join(tmpdir(), 't10-'))
  config = path('config/frontend_config.json')
  file = activeManifest(root)
  actions = []
  swapApplied = swapFailed = dataRestored = false
  swapFailureCode = 'RENAME_FAILED'
  current = { version: origin, commit: oldCommit }
  const hashes: Record<string, string> = {}
  for (const name of [
    'version-plugins.json',
    'native.uv.lock',
    'solver-input.json',
    'evidence.json',
  ]) {
    const relative = 'resources/preset/' + name
    writeFileSync(path(relative), name)
    hashes[relative] = (await sha256(path(relative)))!
  }
  writeJson(path('resources/preset/release.json'), { schemaVersion: 1, ...release, sha256: hashes })
  writeJson(path('repo/res/runtime-capabilities.json'), caps)
  boundary.confirm.mockResolvedValue(true)
  boundary.query.mockImplementation(async (_, state, options) => {
    const target = options.catalogTarget
    if (target)
      state.catalog = {
        status: 'ok',
        targetVersion: target.appVersion,
        originVersion: target.originAppVersion ?? null,
        presets: [{ packageName: 'auto-mas-test' }],
        migrations: {},
        adapters: [],
        companions: [],
      }
    state.yanksChecked = true
    state.yanksStatus = 'ok'
  })
  boundary.input.mockImplementation(async (_, request) => ({
    status: 'ok',
    readyToSolve: true,
    uninstallConflicts: [],
    baselineSdkVersion: sdk,
    plugins: [
      {
        packageName: 'auto-mas-test',
        displayName: '测试插件',
        pluginName: 'test',
        action: 'keep',
        installedVersion: '1.0',
        affectedData: { scripts: 1, plans: 2, games: 0 },
      },
    ],
    solverInput: {
      schemaVersion: 1,
      operationId: request.operationId,
      requirements: ['auto-mas-test>=1'],
      target: { ...identity, appVersion: version, targetSourceCommit: commit },
    },
  }))
  boundary.create.mockImplementation(({ appRoot }) => ({
    appRoot,
    runtimePath: 'runtime.exe',
    operation,
    stop: async () => {},
    acquireOperationLock: async () => async () => {},
    baselineDigest: async () => {
      actions.push('baseline-digest')
      return result('', { environmentDigest })
    },
    run: async (argv: string[]) => {
      const command = argv.slice(0, 2).join(' ')
      actions.push(command)
      if (command === 'workspace check') return result('', { healthy: true, ...current })
      if (command === 'workspace stage') {
        expect(appRoot).toBe(root)
        expect(argv).toContain('--release-commit')
        const id = argv[argv.indexOf('--operation-id') + 1]
        writeJson(path('runtime/candidates/' + id + '/repo/res/runtime-capabilities.json'), caps)
      }
      return result('', { commit, staged: true })
    },
    solveCandidate: async ({ operationId: id, solverInput }) => {
      actions.push('solve')
      const dir = 'runtime-state/operations/' + id
      writeJson(path(dir + '/solver-input.json'), solverInput)
      const lockPath = dir + '/native.uv.lock'
      writeFileSync(path(lockPath), 'lock')
      return result(id, {
        wheels,
        lockPath,
        lockSha256: await sha256(path(lockPath)),
        outcome: 'solved',
        lockSizeBytes: 4,
        uvVersion: '0.12.3',
      })
    },
    prepareCandidate: async ({ operationId: id }) => {
      actions.push('prepare')
      return result(id, {
        wheels,
        candidateDigest,
        venvDir: 'runtime/candidates/' + id + '/venv',
        stagedSourceDir: current.commit === commit ? '' : 'runtime/candidates/' + id + '/repo',
        verifiedAt: new Date().toISOString(),
        lockSha256: active().lock?.sha256,
      })
    },
    verifyCandidate: async ({ operationId: id, lockOnly }) => {
      if (lockOnly)
        return result(id, { lockVerified: true, lockSha256: active().lock?.sha256, wheels })
      actions.push('verify')
      return result(id, {
        ...identity,
        candidateDigest,
        verified: true,
        wheels,
        targetSourceCommit: commit,
        stagedSourceDir: current.commit === commit ? '' : 'runtime/candidates/' + id + '/repo',
        lockSha256: active().lock?.sha256,
      })
    },
  }))
  backend.getStatus.mockReturnValue({ isRunning: false })
  backend.startForHandoff.mockImplementation(async env => {
    actions.push('boot')
    lastId = env.AUTO_MAS_OPERATION_ID
    if (!lastId) {
      expect(existsSync(file)).toBe(false)
      return { success: true }
    }
    expect(active().operationId).toBe(lastId)
    expect(active().stage).toBe(dataRestored ? 'rolling_back' : 'verifying_boot')
    return { success: true }
  })
  backend.activateAfterHandoff.mockImplementation(async () => {
    if (existsSync(file)) expect(active().stage).toBe('completed')
    actions.push('activate')
  })
  const launch = {
    mode: 'managed',
    appRoot: root,
    dataRoot: root,
    runtimePath: 'runtime.exe',
  } as const
  service = new StartupHandoff(launch, backend, boundary.confirm)
  preview = new StartupPluginPreview(() => launch)
})
afterEach(() => rmSync(root, { recursive: true, force: true }))

it('优先阻断降级，即使记录无法解析也显示两个版本且不改现场', async () => {
  writeFileSync(path('runtime-state/operations/active.json'), '{')
  await expect(service.run(origin, version, vi.fn())).rejects.toThrow(/v5\.9\.0.*v5\.10\.0-beta\.2/)
  expect(readFileSync(file, 'utf8')).toBe('{')
  expect(actions).toEqual([])
})

async function pendingUpgrade() {
  const op = newOperation(version, origin, release, false, {})
  const id = op.operationId
  op.kind = 'full_upgrade'
  op.stage = 'handoff_pending'
  op.status = 'waiting_handoff'
  op.processHandoff.oldBackend = {
    pid: 123,
    startedAt: new Date().toISOString(),
    exitReason: 'update_restart',
  }
  op.userDecisions.confirmedAt = new Date().toISOString()
  op.baseline = {
    appVersion: origin,
    sdkVersion: sdk,
    sourceCommit: oldCommit,
    environmentDigest,
    installedPluginsDigest: digest([['auto-mas-test', '1.0']]),
    revocationSnapshotDigest: digest({}),
  }
  const dir = 'runtime/candidates/' + id
  const lock = 'runtime-state/operations/' + id + '/native.uv.lock'
  writeFileSync(path(lock), 'lock')
  op.lock = {
    path: lock,
    sha256: (await sha256(path(lock)))!,
    preservedVerbatim: true,
    sizeBytes: 4,
    uvVersion: '0.12.3',
    generatedAt: new Date().toISOString(),
  }
  op.candidate = {
    candidateDigest,
    venvDir: dir + '/venv',
    stagedSourceDir: dir + '/repo',
    verifiedAt: new Date().toISOString(),
  }
  mkdirSync(join(root, dir, 'venv'), { recursive: true })
  writeJson(path(dir + '/repo/res/runtime-capabilities.json'), caps)
  writeJson(path('runtime-state/operations/' + id + '/solver-input.json'), {
    schemaVersion: 1,
    operationId: id,
    requirements: ['auto-mas-test>=1'],
    target: { ...identity, appVersion: version, targetSourceCommit: commit },
    baseline: op.baseline,
    stagedSourceDir: dir + '/repo',
  })
  writeJson(config, { initializedVersion: origin })
  writeJson(file, op)
  return op
}

it.each([false, true])(
  '整包按原区间复核已确认候选，基线漂移才重新求解和确认（漂移 %s）',
  async drift => {
    const op = await pendingUpgrade()
    if (drift) {
      op.baseline.environmentDigest = digest('old')
      writeJson(file, op)
    }
    const started = await service.run(version, origin, vi.fn())
    expect(started).toEqual({ success: true, completedStages: ['backend'] })
    expect(lastId).toBe(op.operationId)
    expect(boundary.query.mock.calls[0][2].catalogTarget.originAppVersion).toBe(origin)
    expect(backend.startForHandoff.mock.calls[0][0].AUTO_MAS_START_REASON).toBe('update_restart')
    expect(actions.includes('solve')).toBe(drift)
    expect(boundary.confirm).toHaveBeenCalledTimes(drift ? 1 : 0)
    expect(actions.includes('verify')).toBe(!drift)
  }
)

it('整包接管查询失败后按原编号、原区间重试，已确认候选仍需复核', async () => {
  const op = await pendingUpgrade()
  boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '撤包未查清' })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: false })
  expect(actions).not.toContain('boot')
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(lastId).toBe(op.operationId)
  expect(boundary.query.mock.calls[1][2].catalogTarget.originAppVersion).toBe(origin)
  expect(actions).toContain('verify')
  expect(actions).not.toContain('solve')
})

it('直接安装到另一版本后归档旧记录，不使用旧操作的候选或升级区间', async () => {
  const op = await pendingUpgrade()
  op.target.appVersion = 'v5.10.0-beta.1'
  op.target.originAppVersion = 'v5.8.0'
  writeJson(file, op)
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toEqual(op)
  expect(lastId).not.toBe(op.operationId)
  expect(boundary.query.mock.calls[0][2].catalogTarget.originAppVersion).toBe(origin)
  expect(actions).toContain('solve')
})

it('换入失败停在修复页，重启按磁盘结果续做，不重复换入或清理旧环境', async () => {
  const op = await pendingUpgrade()
  swapFailed = true
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    runtimeFailure: { conflictReport: { stage: 'swap', code: 'RENAME_FAILED' } },
  })
  expect(actions).not.toContain('settle')
  expect(actions).not.toContain('boot')
  expect(active()).toMatchObject({
    operationId: op.operationId,
    stage: 'swapping',
    status: 'needs_repair',
  })
  swapApplied = true
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(actions.filter(action => action === 'swap')).toHaveLength(2)
  expect(lastId).toBe(op.operationId)
})

it('换入中断后撤包查询失败，只能重试原方案', async () => {
  const op = await pendingUpgrade()
  swapFailed = true
  expect((await service.run(version, origin, vi.fn())).success).toBe(false)
  boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '撤包未查清' })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    runtimeFailure: { conflictReport: { outcome: 'query_incomplete', retryOnly: true } },
  })
  const snapshot = readFileSync(file)
  await expect(preview.preview(op.operationId)).resolves.toBeUndefined()
  await expect(
    service.run(version, origin, vi.fn(), {
      operationId: op.operationId,
      uninstalls: ['test'],
      resolved: [],
    })
  ).rejects.toThrow('修复记录已变化')
  expect(readFileSync(file)).toEqual(snapshot)

  swapFailed = false
  expect((await service.run(version, origin, vi.fn())).success).toBe(true)
  expect(lastId).toBe(op.operationId)
  expect(actions).not.toContain('solve')
  const archived = readJson<StartupOperation>(
    join(dirname(file), 'history', op.operationId + '.json')
  )
  expect(archived?.userDecisions.confirmedUninstalls).toEqual(op.userDecisions.confirmedUninstalls)
})

it('整包启动失败只还原数据，保留失败阶段和成功版本，修复重试不重复还原', async () => {
  await pendingUpgrade()
  backend.startForHandoff.mockResolvedValueOnce({
    success: false,
    businessFailure: {
      stage: 'plugin_load',
      code: 'BUSINESS_REQUIRED_PLUGIN_MISSING',
      message: '缺包',
      missingPackages: [{ packageName: 'auto-mas-test' }],
    },
  })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    runtimeFailure: {
      conflictReport: {
        stage: 'plugin_load',
        recovery: 'retained_new_sdk_restored_data',
        conflicts: [{ packageName: 'auto-mas-test' }],
      },
    },
  })
  expect(readJson(config)).toEqual({ initializedVersion: origin })
  expect(actions).not.toContain('activate')
  current = { version, commit }
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(actions.filter(action => action === 'recover')).toHaveLength(1)
  expect(actions.filter(action => action === 'settle')).toHaveLength(2)
})

it.each(['workspace stage', 'environment ensure', 'yanks'])(
  '现役环境校验失败会中止 %s，保留原始错误并等到操作结束',
  async pending => {
    const started = Promise.withResolvers<void>()
    const cancelled = Promise.withResolvers<void>()
    const create = boundary.create.getMockImplementation()!
    boundary.create.mockImplementationOnce(options => {
      const client = create(options)
      const run = client.run
      client.baselineDigest = async () => {
        await started.promise
        return { ...result('', {}), success: false, code: 'ENVIRONMENT_MISMATCH' }
      }
      client.run = async (args: string[], options?: { onStarted?: (c: unknown) => void }) => {
        if (args.slice(0, 2).join(' ') !== pending) return run(args)
        options?.onStarted?.({ cancel: cancelled.resolve })
        started.resolve()
        await cancelled.promise
        actions.push('stopped')
        return { ...result('', {}), success: false, code: 'OPERATION_CANCELLED' }
      }
      return client
    })
    if (pending === 'yanks') {
      boundary.query.mockImplementationOnce(async (_, __, ___, signal: AbortSignal) => {
        signal.addEventListener('abort', () => cancelled.resolve(), { once: true })
        started.resolve()
        await cancelled.promise
        actions.push('stopped')
        signal.throwIfAborted()
      })
    }
    const outcome = await service.run(version, origin, vi.fn())
    expect(outcome).toMatchObject({ success: false, code: 'ENVIRONMENT_MISMATCH' })
    expect(active().failureEvidence.failedStage).toBe('baseline-digest')
    expect(actions.at(-1)).toBe('stopped')
    expect(actions).not.toContain('solve')
    if (pending !== 'yanks') expect(boundary.query).not.toHaveBeenCalled()
  }
)

it('直接覆盖在监督握手前失败仍使用真升级身份还原数据', async () => {
  backend.startForHandoff.mockResolvedValueOnce({ success: false, error: '未能握手' })
  const res = await service.run(version, origin, vi.fn())
  expect(res.success).toBe(false)
  const op = active()
  expect(op.kind).toBe('full_upgrade')
  expect(op.processHandoff.oldBackend).toBeNull()
  expect(op.failureEvidence.recoveryResult).toBe('retained_new_sdk_restored_data')
  const staged = join(root, 'runtime/candidates', op.operationId, 'repo')
  expect(boundary.query.mock.calls[0][0].repoRoot).toBe(staged)
  expect(boundary.input.mock.calls[0][0]).toMatchObject({
    repoRoot: staged,
    baselineRoot: join(root, 'repo'),
    python: expect.stringContaining('tools'),
  })
})

it.each(['BACKUP_INVALID_BEFORE_SWAP', 'VERSION_REVOKED'])(
  '换入被安全拒绝后退回最早需要执行的阶段 %s',
  async code => {
    const op = await pendingUpgrade()
    swapFailed = true
    swapFailureCode = code
    expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: false, code })
    expect(active().stage).toBe(code === 'VERSION_REVOKED' ? 'preparing' : 'backing_up')
    expect(!!active().candidate).toBe(code !== 'VERSION_REVOKED')
    swapFailed = false
    expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
    expect(actions.includes('solve')).toBe(code === 'VERSION_REVOKED')
    expect(actions.filter(a => a === 'backup-quiescent')).toHaveLength(2)
    expect(lastId).toBe(op.operationId)
  }
)

it.each(['draining_and_preparing', 'handoff_pending', 'backing_up'] as const)(
  '在线批次中断于 %s 时沿用原锁和已确认的批次',
  async stage => {
    const op = await pendingUpgrade()
    current = { version, commit }
    op.stage = stage
    op.kind = 'online_plugin_batch'
    op.target.originAppVersion = op.baseline.appVersion = version
    op.baseline.sourceCommit = commit
    op.candidate!.stagedSourceDir = null
    if (stage === 'draining_and_preparing') op.candidate = null
    writeJson(config, { initializedVersion: version })
    writeJson(file, op)
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(lastId).toBe(op.operationId)
    expect(actions.includes('prepare')).toBe(stage === 'draining_and_preparing')
    expect(actions.includes('verify')).toBe(stage !== 'draining_and_preparing')
    expect(actions).toContain('backup-quiescent')
    expect(actions).not.toContain('solve')
    expect(actions).toContain('swap')
    expect(boundary.confirm).not.toHaveBeenCalled()
  }
)

it('修复页已确认相同方案时不再要求第二次确认', async () => {
  const op = await pendingUpgrade()
  op.status = 'needs_repair'
  op.stage = 'preparing'
  op.candidate = null
  writeJson(file, op)
  const retry = {
    operationId: op.operationId,
    uninstalls: [],
    resolved: [{ packageName: 'auto-mas-test', version: '2.0' }],
  }
  expect(await service.run(version, origin, vi.fn(), retry)).toMatchObject({ success: true })
  expect(boundary.confirm).not.toHaveBeenCalled()
})

it('独占锁被拒时不读取或改写交接记录', async () => {
  boundary.create.mockReturnValueOnce({
    acquireOperationLock: async () => {
      throw new Error('占用')
    },
  })
  await expect(service.run(version, origin, vi.fn())).rejects.toThrow('占用')
  expect(actions).toEqual([])
  expect(existsSync(file)).toBe(false)
})

it('首次安装先取得完整预置，业务就绪后才记录版本并放行自动任务', async () => {
  const boot = Promise.withResolvers<{ success: boolean }>()
  backend.startForHandoff.mockReturnValueOnce(boot.promise)
  const pending = service.run(version, undefined, vi.fn())
  await vi.waitFor(() => expect(backend.startForHandoff).toHaveBeenCalledOnce())
  expect(active().kind).toBe('first_run')
  expect(existsSync(config)).toBe(false)
  expect(boundary.query.mock.calls[0][2].catalogTarget).toMatchObject({
    appVersion: version,
    originAppVersion: undefined,
  })
  expect(actions.slice(-3)).toEqual(['prepare', 'backup-quiescent', 'swap'])
  expect(actions).not.toContain('bootstrap')
  expect(actions).not.toContain('verify-takeover')
  expect(boundary.input.mock.calls[0][0].python).toContain('tools')
  boot.resolve({ success: true })
  expect(await pending).toMatchObject({ success: true })
  expect(readJson(config)).toMatchObject({ initializedVersion: version })
  expect(actions.slice(-2)).toEqual(['activate', 'settle'])
  expect(actions).not.toContain('baseline-digest')
  expect(existsSync(file)).toBe(false)
})

it.each([false, true])(
  '结算配置写入失败保留原错误与操作号（后端收尾失败=%s）',
  async rejectStop => {
    vi.stubEnv('AUTO_MAS_RUNTIME_MODE', 'managed')
    vi.stubEnv('AUTO_MAS_RUNTIME_EXE', process.execPath)
    const { InitializationService } = await import('./initializationService')
    const guard = vi
      .spyOn(await import('./installGuard'), 'installBlockMessage')
      .mockResolvedValue(null)
    const init = new InitializationService(root)
    const progress = (update: InitializationProgress) => {
      if (update.startupPlan) init.respondStartupPlan(update.startupPlan.operationId, true)
    }
    const storage = await import('./startupOperation')
    const writeOriginal = storage.writeJson
    const configError = Object.assign(new Error(`ENOSPC: 无法写入 ${config}`), { code: 'ENOSPC' })
    const stopError = new Error('quit_not_prepared')
    const { Logger } = await import('./logger')
    const warning = vi.spyOn(Logger.prototype, 'warn').mockImplementation(() => undefined)
    const write = vi.spyOn(storage, 'writeJson').mockImplementation((file, value) => {
      if (file === config) throw configError
      return writeOriginal(file, value)
    })
    const start = backend.startForHandoff.getMockImplementation()!
    backend.startForHandoff.mockImplementationOnce(async (...args) => {
      const result = await start(...args)
      backend.getStatus.mockReturnValue({ isRunning: true })
      return result
    })
    backend.stopForHandoff.mockImplementationOnce(async () => {
      if (rejectStop) throw stopError
      backend.getStatus.mockReturnValue({ isRunning: false })
    })
    try {
      const failure = await init.startDesktopStartup({ version, autoUpdate: false }, progress)
      expect(failure).toMatchObject({
        success: false,
        error: configError.message,
        code: configError.code,
        retryable: true,
        runtimeFailure: {
          conflictReport: {
            operationId: lastId,
            code: configError.code,
            message: configError.message,
          },
        },
      })
      const op = active()
      expect(op).toMatchObject({
        operationId: lastId,
        stage: 'verifying_boot',
        status: 'needs_repair',
        failureEvidence: { code: configError.code, failedStage: 'verifying_boot' },
      })
      expect(JSON.stringify(op.failureEvidence)).not.toContain('无法写入')
      expect(backend.stopForHandoff).toHaveBeenCalledOnce()
      expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
      expect(actions).not.toContain('settle')
      expect(existsSync(config)).toBe(false)
      if (rejectStop) {
        expect(warning).toHaveBeenCalledWith(expect.stringContaining('后端'), stopError)
        // 尚未确认后端已停：修复页不得再次换入或启动，也不改写原记录。
        expect(backend.getStatus().isRunning).toBe(true)
        const previousRecord = readFileSync(file, 'utf8')
        const previousActions = [...actions]
        expect(await init.retryDesktopStartup(undefined, progress)).toEqual(failure)
        expect(actions).toEqual(previousActions)
        expect(readFileSync(file, 'utf8')).toBe(previousRecord)
        expect(backend.startForHandoff).toHaveBeenCalledOnce()
        expect(backend.stopForHandoff).toHaveBeenCalledOnce()
        backend.getStatus.mockReturnValue({ isRunning: false })
      }
      write.mockRestore()
      current = { version, commit }
      expect(await init.retryDesktopStartup(undefined, progress)).toMatchObject({ success: true })
      await init.runtimeUpdateBlockMessage()
      expect(lastId).toBe(op.operationId)
      expect(readJson(config)).toMatchObject({
        initializedVersion: version,
        initializedEnvironment: { operationId: op.operationId },
      })
    } finally {
      write.mockRestore()
      warning.mockRestore()
      guard.mockRestore()
      vi.unstubAllEnvs()
    }
  }
)

it('首装业务失败转为修复后，预检和正式重试使用相同的预置插件', async () => {
  backend.startForHandoff.mockResolvedValueOnce({
    success: false,
    businessFailure: {
      stage: 'plugin_load',
      code: 'BUSINESS_REQUIRED_PLUGIN_MISSING',
      message: '缺包',
    },
  })
  expect((await service.run(version, undefined, vi.fn())).success).toBe(false)
  current = { version, commit }
  boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '撤包未查清' })
  expect((await service.run(version, undefined, vi.fn())).success).toBe(false)
  expect(active().kind).toBe('existing_install_repair')

  boundary.query.mockClear()
  boundary.input.mockClear()
  await preview.preview(active().operationId)
  expect((await service.run(version, undefined, vi.fn())).success).toBe(true)
  expect(boundary.input).toHaveBeenCalledTimes(2)
  for (const [, request] of boundary.input.mock.calls) {
    expect(request).toMatchObject({
      operationKind: 'existing_install_repair',
      includePresets: true,
      catalog: { presets: [{ packageName: 'auto-mas-test' }] },
    })
  }
  expect(boundary.query.mock.calls[0][2].catalogTarget).toEqual(
    boundary.query.mock.calls[1][2].catalogTarget
  )
})

it('缺预置或撤包不明时停在离线修复，重试保留原区间与已经确认的排除项', async () => {
  writeJson(config, { initializedVersion: origin })
  boundary.query.mockImplementationOnce(async (_, state) => {
    state.excludedVersions['auto-mas-test'] = ['1.0']
    return { code: 'YANK_QUERY_INCOMPLETE', message: '撤包未查清' }
  })
  const failure = await service.run(version, origin, vi.fn())
  expect(failure.runtimeFailure?.conflictReport).toMatchObject({
    startupOutcome: 'query_incomplete',
    stage: 'yanks',
  })
  const id = active().operationId
  expect(actions).not.toContain('solve')
  expect(backend.startForHandoff).not.toHaveBeenCalled()
  expect(readJson(config)).toEqual({ initializedVersion: origin })
  expect(await service.run(version, origin, vi.fn())).toEqual({
    success: true,
    completedStages: ['backend'],
  })
  expect(lastId).toBe(id)
  expect(boundary.input.mock.calls[0][1]).toMatchObject({
    target: { originAppVersion: origin, appVersion: version },
    excludedVersions: { 'auto-mas-test': ['1.0'] },
  })
})

it('查询发现锁定版本已撤回时保留排除项，不确认、换入或启动', async () => {
  current = { version, commit }
  boundary.query.mockImplementation(async (_, state, options) => {
    state.yanksChecked = true
    state.yanksStatus = options.requestedInstalls ? 'yanked' : 'ok'
    if (options.requestedInstalls) state.excludedVersions['auto-mas-test'] = ['2.0']
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: false,
    code: 'VERSION_REVOKED',
    runtimeFailure: {
      conflictReport: { conflicts: [{ packageName: 'auto-mas-test', revokedVersions: ['2.0'] }] },
    },
  })
  expect(actions.filter(a => a === 'solve')).toHaveLength(2)
  expect(active().lock).toBeNull()
  expect(active().failureEvidence.excludedVersions).toEqual({ 'auto-mas-test': ['2.0'] })
  expect(boundary.confirm).not.toHaveBeenCalled()
  expect(actions).not.toContain('prepare')
  expect(actions).not.toContain('swap')
  expect(backend.startForHandoff).not.toHaveBeenCalled()
})

it('未知交接协议不覆盖原记录或清理候选', async () => {
  const op = await pendingUpgrade()
  const unknown = { ...op, handoffProtocol: 2 }
  writeJson(file, unknown)
  await expect(service.run(version, origin, vi.fn())).rejects.toThrow('无法识别操作记录')
  expect(readJson(file)).toEqual(unknown)
  expect(existsSync(join(root, op.candidate!.venvDir!))).toBe(true)
  expect(actions).toEqual([])
})

it('首次安装不接受残缺清单', async () => {
  boundary.query.mockImplementationOnce(async (_, state) => {
    state.catalog = { status: 'ok', targetVersion: version, presets: [], migrations: {} }
    state.yanksChecked = true
  })
  expect(await service.run(version, undefined, vi.fn())).toMatchObject({
    success: false,
    code: 'RELEASE_CATALOG_INCOMPLETE',
  })
  expect(active().status).toBe('needs_repair')
  expect(backend.startForHandoff).not.toHaveBeenCalled()
})

it('拒绝方案时没有候选则只保留修复记录', async () => {
  boundary.confirm.mockResolvedValueOnce(false)
  const result = await service.run(version, origin, vi.fn())
  expect(result.code).toBe('OPERATION_CANCELLED')
  const id = active().operationId
  expect(active()).toMatchObject({ operationId: id, status: 'needs_repair', candidate: null })
  expect(actions).not.toContain('discard-candidate')
  expect(actions).not.toContain('swap')
  expect(actions).not.toContain('boot')
})

it.each([false, true])('已有安装核对插件登记摘要，登记改变时不能复用（变化 %s）', async drift => {
  current = { version, commit }
  writeJson(config, {
    initializedVersion: version,
    initializedEnvironment: {
      appVersion: version,
      sourceCommit: commit,
      environmentDigest,
      sdkVersion: sdk,
      excludedVersions: {},
      installedPluginsDigest: digest([['auto-mas-test', '1.0']]),
    },
  })
  if (!drift)
    writeFileSync(
      path('resources/preset/native.uv.lock'),
      'warm startup does not consume the preset'
    )
  if (!drift)
    boundary.query.mockImplementationOnce(async (_, state) => {
      state.yanksChecked = true
      state.yanksStatus = 'ok'
      state.packages = [{ packageName: 'auto-mas-test', version: '1.0' }]
    })
  if (drift)
    boundary.input.mockImplementationOnce(async (_, request) => ({
      status: 'ok',
      readyToSolve: true,
      uninstallConflicts: [],
      baselineSdkVersion: sdk,
      plugins: [],
      solverInput: {
        schemaVersion: 1,
        operationId: request.operationId,
        target: { ...identity, appVersion: version, targetSourceCommit: commit },
      },
    }))
  writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(actions).toContain('baseline-digest')
  expect(actions.includes('solve')).toBe(drift)
  expect(actions.includes('swap')).toBe(drift)
  if (drift) expect(boundary.confirm).not.toHaveBeenCalled()
  if (!drift) {
    expect(boundary.input).not.toHaveBeenCalled()
    expect(actions).toEqual(['workspace check', 'baseline-digest', 'boot', 'activate'])
    expect(existsSync(file)).toBe(false)
    expect(existsSync(join(dirname(file), 'history'))).toBe(false)
  }
  expect(boundary.query.mock.calls[0][2]).toMatchObject({ checkYanks: true })
  expect(actions).toContain('boot')
})

it('热更失败时先还原再复查撤包，保留迁移诊断并跳过失败提交', async () => {
  dataRestored = true
  current = { version, commit: oldCommit }
  const op = newOperation(version, version, release, false, {})
  op.kind = 'same_sdk_hot_update'
  op.stage = 'handoff_pending'
  op.status = 'waiting_handoff'
  op.target.originAppVersion = version
  op.baseline.sdkVersion = sdk
  const dir = 'runtime/candidates/' + op.operationId
  op.candidate = {
    candidateDigest,
    stagedSourceDir: dir + '/repo',
    venvDir: dir + '/venv',
    verifiedAt: new Date().toISOString(),
  }
  writeJson(path(dir + '/repo/res/runtime-capabilities.json'), caps)
  writeJson(file, op)
  backend.startForHandoff.mockResolvedValueOnce({
    success: false,
    businessFailure: {
      stage: 'config_migration',
      code: 'BUSINESS_MIGRATION_FAILED',
      message: '迁移失败',
      missingPackages: [],
    },
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(backend.startForHandoff.mock.calls[1][0].AUTO_MAS_RESTORE_MANIFEST).toBe(undefined)
  expect(boundary.query.mock.calls.at(-1)?.[2].requestedInstalls).toBeUndefined()
  expect(readJson(join(dirname(file), 'skipped-commits.json'))).toEqual([commit])
  expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
    status: 'rolled_back',
    failureEvidence: { failedStage: 'config_migration', recoveryResult: 'restored_previous' },
  })
})

it.each([true, false])('恢复在线候选时先拦截撤包，是否已安装 %s', async prepared => {
  const op = await pendingUpgrade()
  current = { version, commit }
  op.stage = prepared ? 'backing_up' : 'draining_and_preparing'
  op.kind = 'online_plugin_batch'
  op.target.originAppVersion = op.baseline.appVersion = version
  op.baseline.sourceCommit = commit
  op.candidate!.stagedSourceDir = null
  if (!prepared) op.candidate = null
  writeJson(config, { initializedVersion: version })
  writeJson(file, op)
  boundary.query.mockImplementation(async (_, state, options) => {
    state.yanksChecked = true
    state.yanksStatus = options.requestedInstalls ? 'yanked' : 'ok'
    if (options.requestedInstalls) state.excludedVersions['auto-mas-test'] = ['2.0']
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: false,
    code: 'VERSION_REVOKED',
  })
  expect(active().failureEvidence.excludedVersions).toEqual({ 'auto-mas-test': ['2.0'] })
  expect(actions).not.toContain('prepare')
  expect(actions).not.toContain('backup-quiescent')
  expect(actions).not.toContain('swap')
})

it.each(['first_run', 'full_upgrade'] as const)('成功版本写入后断电可续结案 %s', async kind => {
  const op = await pendingUpgrade()
  op.kind = kind
  op.status = 'in_progress'
  op.stage = 'verifying_boot'
  if (kind === 'first_run') op.target.originAppVersion = null
  writeJson(file, op)
  current = { version, commit }
  writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
  writeJson(config, {
    initializedVersion: version,
    initializedEnvironment: {
      operationId: op.operationId,
      appVersion: version,
      sourceCommit: commit,
      sdkVersion: sdk,
      environmentDigest,
      installedPluginsDigest: digest([]),
      excludedVersions: {},
    },
  })
  boundary.query.mockImplementation(async (_, state) => {
    state.yanksChecked = true
    state.yanksStatus = 'ok'
    state.packages = []
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(actions).not.toContain('recover')
  expect(actions).not.toContain('swap')
  expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
    status: 'ready',
  })
})

it.each([
  { changed: false, emptyVersions: false },
  { changed: true, emptyVersions: false },
  { changed: false, emptyVersions: true },
])(
  '同 SDK 热更仅在两份源码的依赖一致时复用现役环境（约束改变 $changed，版本留空 $emptyVersions）',
  async ({ changed, emptyVersions }) => {
    current = { version, commit: oldCommit }
    const op = newOperation(version, version, release, false, {})
    op.kind = 'same_sdk_hot_update'
    op.target.originAppVersion = version
    op.baseline.sdkVersion = sdk
    if (emptyVersions) {
      op.baseline.sdkVersion = op.target.sdkVersion = ''
      op.target.pythonVersion = ''
    }
    writeJson(file, op)
    writeJson(
      path('runtime/candidates/' + op.operationId + '/repo/res/runtime-capabilities.json'),
      caps
    )
    writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
    writeJson(config, {
      initializedVersion: version,
      initializedEnvironment: {
        appVersion: version,
        sourceCommit: oldCommit,
        sdkVersion: sdk,
        environmentDigest,
        installedPluginsDigest: digest([['auto-mas-test', '1.0']]),
        excludedVersions: {},
      },
    })
    boundary.query.mockImplementationOnce(async (_, state) => {
      state.yanksChecked = true
      state.yanksStatus = 'ok'
      state.packages = [{ packageName: 'auto-mas-test', version: '1.0' }]
    })
    const original = boundary.input.getMockImplementation()!
    boundary.input.mockImplementation(async (source, request) => {
      if (request.target.sdkVersion === '' || request.target.pythonVersion === '')
        return { status: 'error', code: 'INVALID_VERSION' }
      const value = await original(source, request)
      value.solverInput.target.targetSourceCommit = request.target.targetSourceCommit
      value.solverInput.hostDependencies = ['dep']
      value.solverInput.hostConstraints = [changed && source.stagedSourceRoot ? 'dep==2' : 'dep==1']
      return value
    })
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(actions).toContain('swap')
    expect(actions.includes('solve')).toBe(changed)
    expect(actions.includes('prepare')).toBe(changed)
    if (!changed) {
      expect(boundary.confirm).not.toHaveBeenCalled()
      expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
        candidate: { reuseActiveVenv: true, venvDir: null, candidateDigest: environmentDigest },
        lock: null,
      })
    }
  }
)

it.each(['rolled_back', 'needs_repair'] as const)(
  '复用环境后保留暖启动所需的 SDK 和插件摘要（%s）',
  async status => {
    current = { version, commit }
    const op = newOperation(version, version, undefined, false, {})
    op.status = status
    if (status === 'rolled_back') op.stage = 'completed'
    writeJson(file, op)
    writeFileSync(path('.auto-mas-version'), version + '\nlegacy')
    writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
    const saved = {
      appVersion: version,
      sourceCommit: commit,
      sdkVersion: sdk,
      environmentDigest,
      installedPluginsDigest: digest([]),
      excludedVersions: {},
    }
    writeJson(config, { initializedVersion: version, initializedEnvironment: saved })
    boundary.query.mockImplementation(async (_, state) => {
      Object.assign(state, { yanksChecked: true, yanksStatus: 'ok', packages: [] })
    })
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(readJson(config)).toMatchObject({ initializedEnvironment: saved })
    expect(actions.filter(a => a === 'baseline-digest')).toHaveLength(1)
    expect(existsSync(file)).toBe(false)
    actions = []
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(actions).toEqual(['workspace check', 'baseline-digest', 'boot', 'activate'])
  }
)

it.each(['retry', 'quit', 'local-window'] as const)(
  '业务放行不代表交接锁已释放（%s）',
  async action => {
    vi.stubEnv('AUTO_MAS_RUNTIME_MODE', 'managed')
    vi.stubEnv('AUTO_MAS_RUNTIME_EXE', process.execPath)
    const { InitializationService } = await import('./initializationService')
    const guard = vi
      .spyOn(await import('./installGuard'), 'installBlockMessage')
      .mockResolvedValue(null)
    const init = new InitializationService(root)
    writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
    boundary.query.mockImplementation(async (_, state) => {
      Object.assign(state, {
        yanksChecked: true,
        yanksStatus: 'ok',
        packages: [{ packageName: 'auto-mas-test', version: '2.0' }],
      })
    })
    const cleanup = Promise.withResolvers<void>()
    const first = boundary.create.getMockImplementation()!
    let held = false
    boundary.create.mockImplementation(options => ({
      ...first(options),
      acquireOperationLock: async () => {
        if (held) throw new Error('上轮交接锁仍未释放')
        held = true
        return async () => {
          held = false
        }
      },
      operation: async (action: string, id: string) => {
        if (action === 'settle') await cleanup.promise
        return operation(action, id)
      },
    }))
    current = { version, commit }
    writeJson(config, { initializedVersion: version })
    try {
      const result = await init.startDesktopStartup(
        { version, initializedVersion: version, autoUpdate: false },
        p => {
          if (p.startupPlan) init.respondStartupPlan(p.startupPlan.operationId, true)
        }
      )
      expect(result, result.error).toMatchObject({ success: true })
      expect(held).toBe(true)
      if (action === 'retry') {
        const retry = init.retryDesktopStartup()
        await new Promise(resolve => setImmediate(resolve))
        cleanup.resolve()
        expect(await retry).toMatchObject({ success: true })
      } else if (action === 'quit') {
        backend.stopBackendForApplicationExit.mockResolvedValueOnce({ success: true })
        let closed = false
        const quit = init.stopDesktopStartup(true, 'normal').then(() => {
          closed = true
        })
        await new Promise(resolve => setImmediate(resolve))
        expect(backend.stopBackendForApplicationExit).toHaveBeenCalledWith('normal', undefined)
        expect(closed).toBe(false)
        cleanup.resolve()
        await quit
      } else {
        const proof = Symbol('后端已经退出')
        backend.localWindowExitProof.mockReturnValue(proof)
        backend.reserveLocalWindowExit.mockReturnValue(true)
        expect(init.localWindowExitProof()).toBeUndefined()
        expect(init.reserveLocalWindowExit(proof)).toBe(false)
        expect(backend.reserveLocalWindowExit).not.toHaveBeenCalled()
        cleanup.resolve()
        await init.runtimeUpdateBlockMessage()
        expect(init.localWindowExitProof()).toBe(proof)
        expect(init.reserveLocalWindowExit(proof)).toBe(true)
      }
      await init.runtimeUpdateBlockMessage()
      expect(held).toBe(false)
    } finally {
      cleanup.resolve()
      guard.mockRestore()
      vi.unstubAllEnvs()
    }
  }
)
