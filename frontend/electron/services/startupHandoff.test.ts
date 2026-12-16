import { mkdtempSync, mkdirSync, existsSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { activeManifest } from './operationHandoffService'
import { StartupHandoff } from './startupHandoff'
import {
  digest,
  lockOperation,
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
vi.mock('electron', () => ({ app: undefined, dialog: { showMessageBox: boundary.confirm } }))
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
let actions: string[]
let current: { version: string; commit: string }
let lastId: string
let swapApplied: boolean
let swapFailed: boolean
const backend = {
  getStatus: vi.fn(),
  startForHandoff: vi.fn(),
  stopForHandoff: vi.fn(),
  activateAfterHandoff: vi.fn(),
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
  if (action === 'verify-takeover' && op.stage === 'swapping' && swapApplied)
    Object.assign(details, {
      nextStage: 'verifying_boot',
      preservedPrevious: { venvDir: previous + '/venv' },
    })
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
    if (swapFailed)
      return {
        ...result(id, { code: 'RENAME_FAILED', retryable: true }),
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
        restoreManifest: file,
      })
  }
  if (action === 'settle') {
    expect(op.stage).toBe('completed')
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
  swapApplied = swapFailed = false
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
  boundary.confirm.mockResolvedValue({ response: 0 })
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
    baselineDigest: () => operation('baseline-digest', active().operationId),
    run: async (argv: string[]) => {
      const command = argv.slice(0, 2).join(' ')
      actions.push(command)
      if (command === 'workspace check') return result('', { healthy: true, ...current })
      if (appRoot !== root) writeJson(join(appRoot, 'repo/res/runtime-capabilities.json'), caps)
      return result('', { commit })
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
        candidateDigest,
        venvDir: 'runtime/candidates/' + id + '/venv',
        stagedSourceDir: current.commit === commit ? '' : 'runtime/candidates/' + id + '/repo',
        verifiedAt: new Date().toISOString(),
        lockSha256: active().lock?.sha256,
      })
    },
    verifyCandidate: async ({ operationId: id }) => {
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
    expect(active().operationId).toBe(lastId)
    expect(active().stage).toBe(env.AUTO_MAS_RESTORE_MANIFEST ? 'rolling_back' : 'verifying_boot')
    return { success: true }
  })
  backend.activateAfterHandoff.mockImplementation(async () => {
    expect(active().stage).toBe('completed')
    actions.push('activate')
  })
  service = new StartupHandoff(
    { mode: 'managed', appRoot: root, dataRoot: root, runtimePath: 'runtime.exe' },
    backend
  )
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
    expect(actions).toContain('verify')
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
  await service.discardPending()
  expect(actions).not.toContain('settle')
  expect(actions).not.toContain('boot')
  expect(active()).toMatchObject({
    operationId: op.operationId,
    stage: 'swapping',
    status: 'needs_repair',
  })
  swapApplied = true
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(actions.filter(action => action === 'swap')).toHaveLength(1)
  expect(lastId).toBe(op.operationId)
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
})

it('同一安装根不能并发接管，释放后可以重新获取', async () => {
  const releaseLock = await lockOperation(root)
  try {
    await expect(lockOperation(root)).rejects.toThrow('占用')
  } finally {
    releaseLock()
  }
  const unlock = await lockOperation(root)
  unlock()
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
  expect(actions.slice(-5)).toEqual([
    'verify',
    'verify-takeover',
    'backup-quiescent',
    'verify-takeover',
    'swap',
  ])
  boot.resolve({ success: true })
  expect(await pending).toMatchObject({ success: true })
  expect(readJson(config)).toMatchObject({ initializedVersion: version })
  expect(actions.slice(-2)).toEqual(['activate', 'settle'])
  expect(existsSync(file)).toBe(false)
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
  expect(existsSync(join(root, op.candidate!.venvDir))).toBe(true)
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

it('拒绝方案后只清理未换入候选并保留修复记录', async () => {
  boundary.confirm.mockResolvedValueOnce({ response: 1 })
  const result = await service.run(version, origin, vi.fn())
  expect(result.code).toBe('OPERATION_CANCELLED')
  const id = active().operationId
  await service.discardPending()
  expect(active()).toMatchObject({ operationId: id, status: 'needs_repair', candidate: null })
  expect(actions.at(-1)).toBe('settle')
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
  expect(boundary.query.mock.calls[0][2]).toMatchObject({ checkYanks: true })
  expect(actions).toContain('boot')
})

it('热更失败时恢复同批数据与旧提交，保留迁移诊断并跳过失败提交', async () => {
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
  expect(backend.startForHandoff.mock.calls[1][0].AUTO_MAS_RESTORE_MANIFEST).toBe(file)
  expect(readJson(join(dirname(file), 'skipped-commits.json'))).toEqual([commit])
  expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
    status: 'rolled_back',
    failureEvidence: { failedStage: 'config_migration', recoveryResult: 'restored_previous' },
  })
})
