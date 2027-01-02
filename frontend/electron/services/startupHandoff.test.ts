import { mkdtempSync, mkdirSync, existsSync, writeFileSync, readFileSync, rmSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { activeManifest } from './operationHandoffService'
import { prepareOnlineHotUpdate } from './onlineHotUpdate'
import { cancelScheduledWakeupQuit, finishScheduledWakeupQuit } from './scheduledWakeup'
import { StartupHandoff } from './startupHandoff'
import { patchConfigFile, saveWindowState } from '../utils/configFile'
import { planCandidate } from './startupCandidate'
import { PluginBatchService } from './pluginBatchService'
import type { InitializationProgress } from './initializationService'
import {
  digest,
  newOperation,
  readJson,
  writeJson,
  type StartupOperation,
} from './startupOperation'
import { sha256 } from './installedRelease'
import * as startupPreview from './runtime/startupPreview'
import {
  readReleaseMetadata,
  readSolverInputPreview,
  type ReleaseMetadata,
} from './runtime/solverInputPreview'

const boundary = vi.hoisted(() => ({
  relaunch: vi.fn(),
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
vi.mock('electron', () => ({
  app: { releaseSingleInstanceLock: vi.fn(), relaunch: boundary.relaunch },
  dialog: {},
  net: { fetch: (...args: Parameters<typeof fetch>) => globalThis.fetch(...args) },
}))
vi.mock('./runtime/runtimeClientFactory', () => ({ createRuntimeClient: boundary.create }))
vi.mock('./runtime', async importOriginal => ({
  ...(await importOriginal<typeof import('./runtime')>()),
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
const catalogHash = digest([[{ packageName: 'auto-mas-test' }], [], []])
function catalog(state: ReleaseMetadata, originVersion = version) {
  state.catalog = {
    status: 'ok',
    originVersion,
    targetVersion: version,
    presets: [{ packageName: 'auto-mas-test' }],
    migrations: {},
    adapters: [],
    companions: [],
  }
}
let wheels: { package: string; version: string }[]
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
let swapFailureCode: string
let dataRestored: boolean
let backupFailure: boolean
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
    if (backupFailure)
      return {
        ...result(id, { code: 'BACKEND_STILL_RUNNING', retryable: true }),
        success: false,
        exitCode: 1,
      }
    details.backup = {
      executor: 'runtime_startup',
      verifiedAtStop: 'created_quiescent',
      backupId: id,
      archivePath: 'backup/AUTO-MAS-op-' + id + '.zip',
      archiveSha256: digest('zip'),
      directories: op.backup.directories ?? ['config', 'data', 'history'],
      completedAt: new Date().toISOString(),
      restoreRequiredBeforeConfigLoad: false,
    }
  }
  if (action === 'verify-takeover')
    Object.assign(details, {
      venvState: 'installed',
      sourceState: 'pending',
      nextStep: 'resume_swap',
    })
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
    if (op.failureEvidence.t02YanksStatus === 'incomplete')
      Object.assign(details, { recoveryResult: 'retained_current', dataRestored: true })
    else if (op.kind === 'full_upgrade' && dataRestored)
      Object.assign(details, {
        recoveryResult: 'retained_new_sdk_restored_data',
        dataRestored: true,
      })
    else if (op.kind === 'full_upgrade' || op.replacedRevoked)
      Object.assign(details, { recoveryResult: 'retained_current', dataRestored: false })
    else
      Object.assign(details, {
        recoveryResult: 'restored_previous',
        skippedCommit: commit,
        dataRestored,
      })
  }
  if (action === 'discard-candidate') {
    expect(op.status).toBe('needs_repair')
    details.cleanupPending = false
  }
  if (action === 'settle') {
    expect(op.stage).toBe('completed')
    details.cleanupPending = false
  }
  return result(id, details)
})

beforeEach(async () => {
  vi.clearAllMocks()
  wheels = [{ package: 'auto-mas-test', version: '2.0' }]
  root = mkdtempSync(join(tmpdir(), 't10-'))
  config = path('config/frontend_config.json')
  file = activeManifest(root)
  actions = []
  swapApplied = swapFailed = dataRestored = backupFailure = false
  swapFailureCode = 'RENAME_FAILED'
  current = { version: origin, commit: oldCommit }
  const hashes: Record<string, string> = {}
  for (const name of ['version-plugins.json', 'solver-input.json']) {
    const relative = 'resources/preset/' + name
    if (name === 'solver-input.json')
      writeJson(path(relative), {
        target: { appVersion: version, ...identity, targetSourceCommit: commit },
        hostDependencies: [],
        hostConstraints: [],
      })
    else writeFileSync(path(relative), name)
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
    acquireOperationLock: async () => Object.assign(async () => {}, { capabilities }),
    baselineDigest: async ({ onState }) => {
      actions.push('baseline-digest')
      onState({ stage: 'workspace.check', details: { workspace: { healthy: true, ...current } } })
      return result('', { environmentDigest })
    },
    run: async (argv: string[]) => {
      const command = argv.slice(0, 2).join(' ')
      actions.push(argv.includes('--verify-existing') ? 'workspace verify-existing' : command)
      if (command === 'version') return result('', { mirrorResolve: true })
      if (command === 'mirror resolve')
        return result('', {
          kind: 'package-index',
          sources: [
            { key: 'mirror', simpleUrl: 'https://index.test/simple/' },
            { key: 'other', simpleUrl: 'https://other.test/simple/' },
          ],
          metadataOrder: ['mirror', 'other'],
        })
      if (command === 'workspace check') return result('', { healthy: true, ...current })
      if (command === 'environment ensure') expect(argv).toEqual(['environment', 'ensure'])
      if (command === 'workspace stage') {
        expect(appRoot).toBe(root)
        expect(argv).toContain('--release-commit')
        const id = argv[argv.indexOf('--operation-id') + 1]
        writeJson(path('runtime/candidates/' + id + '/repo/res/runtime-capabilities.json'), caps)
        writeFileSync(
          path('runtime/candidates/' + id + '/repo/pyproject.toml'),
          '[project]\ndependencies=["dep"]'
        )
        writeFileSync(path('runtime/candidates/' + id + '/repo/uv.lock'), 'version=1')
      }
      const pinned = argv.indexOf('--release-commit')
      return result('', {
        commit: pinned < 0 ? commit : argv[pinned + 1],
        staged: true,
        sdkVersion: sdk,
        hostDependencies: ['dep'],
      })
    },
    solveCandidate: async ({ operationId: id, solverInput }) => {
      actions.push('solve')
      const dir = 'runtime-state/operations/' + id
      writeJson(path(dir + '/solver-input.json'), solverInput)
      const lockPath = dir + '/native.uv.lock'
      // uv 将选中的索引写入原生锁，换源时即使包版本不变也会得到另一份锁。
      const lock = solverInput.sources?.[0]?.simpleUrl ?? 'lock'
      writeFileSync(path(lockPath), lock)
      return result(id, {
        wheels,
        lockPath,
        lockSha256: await sha256(path(lockPath)),
        outcome: 'solved',
        lockSizeBytes: Buffer.byteLength(lock),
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
        // 在线热更按运行平台建记录；CI 不一定是 Windows，按记录回报目标平台。
        platform: active().target.platform,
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
    if (active().stage === 'completed') {
      expect(active().activationPending).toBe(true)
      expect(['ready', 'rolled_back']).toContain(active().status)
    } else expect(active().stage).toBe(dataRestored ? 'rolling_back' : 'verifying_boot')
    return { success: true }
  })
  backend.activateAfterHandoff.mockImplementation(async () => {
    if (existsSync(file)) expect(active().stage).toBe('completed')
    actions.push('activate')
  })
  writeFileSync(path('runtime.exe'), 'test runtime')
  const launch = {
    mode: 'managed',
    appRoot: root,
    dataRoot: root,
    runtimePath: path('runtime.exe'),
  } as const
  service = new StartupHandoff(launch, backend, boundary.confirm)
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  rmSync(root, { recursive: true, force: true })
})

it('v5.9 无后端预检入口，按跨版本字典补装并在换入后首次启动业务', async () => {
  boundary.query.mockImplementation(readReleaseMetadata)
  boundary.input.mockImplementation(readSolverInputPreview)
  writeJson(path('config/scripts.yaml'), {
    order: [{ type: 'MaaConfig', uid: 'one' }],
    data: { one: {} },
  })
  const fetch = vi.fn(async (url: string) => {
    if (url.includes('version-plugins'))
      return Response.json({
        schema: 1,
        targetVersion: version,
        pending: [],
        presets: [{ pluginName: 'other', packageName: 'auto-mas-other' }],
        adapters: [
          { pluginName: 'test', packageName: 'auto-mas-test', configTypes: ['MaaConfig'] },
        ],
        companions: [],
        migrations: { [origin]: ['other'], 'v5.10.0-beta.1': ['test'] },
      })
    if (url.endsWith('/simple/auto-mas-test/'))
      return new Response(
        '<!DOCTYPE html><html><body><a href="auto_mas_test-2.0-py3-none-any.whl">whl</a></body></html>',
        { status: 200, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
      )
    throw new Error(url)
  })
  vi.stubGlobal('fetch', fetch)
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(boundary.input.mock.calls[0][0].kind).toBe('offline')
  const { operationId } = boundary.input.mock.calls[0][1]
  const input = readJson<{ requirements: string[] }>(
    path('runtime-state/operations/' + operationId + '/solver-input.json')
  )
  expect(input?.requirements).toEqual(['auto-mas-test'])
  expect(input).not.toHaveProperty('sources')
  expect(fetch.mock.calls.map(([url]) => url)).toContain('https://index.test/simple/auto-mas-test/')
  expect(existsSync(path('pypi-source.json'))).toBe(false)
  expect(actions.indexOf('solve')).toBeLessThan(actions.indexOf('swap'))
  expect(actions.indexOf('swap')).toBeLessThan(actions.indexOf('boot'))
  expect(fetch.mock.calls.map(([url]) => new URL(url).hostname)).not.toContain('127.0.0.1')
})

it.each([
  ['基线一致', {}, sdk],
  ['版本变化', { appVersion: origin }, undefined],
  ['提交变化', { sourceCommit: oldCommit }, undefined],
  ['环境变化', { environmentDigest: candidateDigest }, undefined],
])('在线批次仅传递匹配当前基线的 SDK（%s）', async (_, change, expected) => {
  current = { version, commit }
  const launch = {
    mode: 'managed',
    appRoot: root,
    dataRoot: root,
    runtimePath: 'runtime.exe',
  } as const
  const op = newOperation(version, version, undefined, false, {})
  op.kind = 'online_plugin_batch'
  op.target.platform = identity.platform
  await planCandidate(
    launch,
    boundary.create(launch),
    op,
    undefined,
    {
      appVersion: version,
      sourceCommit: commit,
      environmentDigest,
      sdkVersion: sdk,
      excludedVersions: {},
      ...change,
    },
    new AbortController().signal,
    vi.fn(),
    async () => true,
    { baseUrl: 'http://127.0.0.1:8240', requestedInstalls: [], revalidate: vi.fn() }
  )
  const request = boundary.input.mock.calls[0][1]
  expect(request.target.targetSourceCommit).toBe(commit)
  expect(request.target.sdkVersion).toBe(expected)
})

it('T15 同锁重验不比较市场文案，但仍比较版本、SDK、配置影响和真实锁字节', async () => {
  current = { version, commit }
  const launch = {
    mode: 'managed',
    appRoot: root,
    dataRoot: root,
    runtimePath: 'runtime.exe',
  } as const
  const op = newOperation(version, version, undefined, false, {})
  op.kind = 'online_plugin_batch'
  op.target.platform = identity.platform
  const realInput = boundary.input.getMockImplementation()!
  let customize = (value: Awaited<ReturnType<typeof realInput>>) => value
  boundary.input.mockImplementation(async (...args) => customize(await realInput(...args)))
  let revalidate!: () => Promise<void>
  await planCandidate(
    launch,
    boundary.create(launch),
    op,
    undefined,
    undefined,
    new AbortController().signal,
    vi.fn(),
    async () => true,
    {
      baseUrl: 'http://127.0.0.1:8240',
      requestedInstalls: [
        { uid: 'market', packageName: 'auto-mas-test', pluginName: 'test', version: '2.0' },
      ],
      revalidate: validate => {
        revalidate = validate
      },
    }
  )

  expect(boundary.input.mock.calls[0][1].catalog).toMatchObject({
    targetVersion: version,
    presets: [{ packageName: 'auto-mas-test' }],
  })
  customize = input => ({
    ...input,
    plugins: [
      {
        ...input.plugins[0],
        displayName: '另一个名字',
        displayNameI18n: { 'zh-CN': '新名字' },
        descriptionI18n: { 'zh-CN': '新介绍' },
        tagsI18n: { 'zh-CN': ['新标签'] },
      },
    ],
  })
  boundary.query.mockClear()
  await expect(revalidate()).resolves.toBeUndefined()
  expect(boundary.query).toHaveBeenCalledOnce()
  expect(boundary.query.mock.calls[0][2]).toMatchObject({
    pinsOnly: false,
    requestedInstalls: [{ packageName: 'auto-mas-test', version: '2.0' }],
  })
  customize = input => ({ ...input, baselineSdkVersion: '6.0' })
  await expect(revalidate()).rejects.toMatchObject({ code: 'BASELINE_CHANGED' })
  customize = input => ({ ...input, installedPackages: { 'auto-mas-test': '1.9' } })
  await expect(revalidate()).rejects.toMatchObject({ code: 'BASELINE_CHANGED' })
  customize = input => ({
    ...input,
    plugins: [{ ...input.plugins[0], affectedData: { scripts: 2, plans: 2, games: 0 } }],
  })
  await expect(revalidate()).rejects.toMatchObject({ code: 'BASELINE_CHANGED' })
  customize = input => input
  const lookup = boundary.query.getMockImplementation()!
  boundary.query.mockImplementationOnce(async (...args) => {
    await lookup(...args)
    args[1].excludedVersions['auto-mas-test'] = ['2.0']
  })
  await expect(revalidate()).rejects.toMatchObject({ code: 'BASELINE_CHANGED' })
  writeFileSync(path(op.lock!.path), 'modified')
  await expect(revalidate()).rejects.toMatchObject({ code: 'BASELINE_CHANGED' })
})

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
  '整包按原区间重新求解，只有同锁同基线可复用候选，旧确认不覆盖新方案（漂移 %s）',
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
    expect(actions).toContain('solve')
    expect(boundary.confirm).toHaveBeenCalledOnce()
    expect(actions.includes('verify')).toBe(!drift)
  }
)

describe('受管桌面启动自动恢复', () => {
  async function desktop() {
    vi.stubEnv('AUTO_MAS_RUNTIME_MODE', 'managed')
    vi.stubEnv('AUTO_MAS_RUNTIME_EXE', process.execPath)
    const { InitializationService } = await import('./initializationService')
    vi.spyOn(await import('./installGuard'), 'installBlockMessage').mockResolvedValue(null)
    current = { version, commit }
    installedPlugin('runtime/environment/venv', 'test', '2.0')
    writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
    const presets = [{ pluginName: 'test', packageName: 'auto-mas-test' }]
    writeJson(config, {
      initializedVersion: version,
      initializedEnvironment: {
        appVersion: version,
        sourceCommit: commit,
        environmentDigest,
        sdkVersion: sdk,
        catalogDigest: digest([presets, [], []]),
        installedPluginsDigest: digest([['auto-mas-test', '2.0']]),
        excludedVersions: {},
      },
    })
    const key = 'resources/preset/version-plugins.json'
    writeJson(path(key), {
      schema: 1,
      targetVersion: version,
      pending: [],
      presets,
      adapters: [],
      companions: [],
      migrations: {},
    })
    const manifest = readJson<{ sha256: Record<string, string> }>(
      path('resources/preset/release.json')
    )!
    manifest.sha256[key] = (await sha256(path(key)))!
    writeJson(path('resources/preset/release.json'), manifest)
    boundary.query.mockImplementation(readReleaseMetadata)
    return new InitializationService(root)
  }
  const preferences = { version, initializedVersion: version, autoUpdate: false }
  function network(online: () => boolean) {
    vi.stubGlobal('fetch', async (url: string) => {
      if (url.includes('version-plugins') || !online()) throw new TypeError('offline')
      return new Response('<a href="auto_mas_test-2.0-py3-none-any.whl">whl</a>')
    })
  }
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.useRealTimers()
  })

  it('自启时所有源断网，恢复后同一启动任务自动进入并只放行一次', async () => {
    const init = await desktop()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] })
    const start = Date.now()
    network(() => Date.now() - start >= 30_000)
    const running = init.startDesktopStartup({ ...preferences, autoStart: true })
    expect(init.waitForDesktopStartup()).toBe(running)
    // 目录读取仍经过真实文件系统，只推进重试等待。
    await vi.waitFor(
      () => {
        vi.advanceTimersByTime(1000)
        expect(init.getDesktopStartupSnapshot()?.state).not.toBe('running')
      },
      { interval: 10, timeout: 3000 }
    )
    expect(await running).toMatchObject({ success: true })
    expect(actions).not.toContain('swap')
    expect(actions.filter(action => action === 'activate')).toEqual(['activate'])
  })

  it('持续离线耗尽预算后交给原修复入口，等待中重入不会新建启动任务', async () => {
    const init = await desktop()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] })
    network(() => false)
    const progress = vi.fn()
    const running = init.startDesktopStartup(preferences, progress)
    await vi.waitFor(() =>
      expect(progress).toHaveBeenCalledWith(expect.objectContaining({ runtimeStatus: 'retrying' }))
    )
    expect(init.retryDesktopStartup()).toBe(running)
    await vi.waitFor(
      () => {
        vi.advanceTimersByTime(1000)
        expect(init.getDesktopStartupSnapshot()?.state).toBe('failed')
      },
      { interval: 10, timeout: 3000 }
    )
    const failure = await running
    expect(failure).toMatchObject({
      success: false,
      code: 'YANK_QUERY_INCOMPLETE',
      retryable: true,
    })
    expect(failure.runtimeFailure?.conflictReport?.queryIssues).toContainEqual(
      expect.objectContaining({ reason: 'connection_error' })
    )
    expect(backend.startForHandoff).not.toHaveBeenCalled()
    expect(init.waitForDesktopStartup()).toBe(running)
    network(() => true)
    expect(await init.retryDesktopStartup()).toMatchObject({ success: true })
  })

  it('关闭会立即取消等待，未生成操作的预检不写修复记录', async () => {
    const init = await desktop()
    network(() => false)
    backend.stopBackendForApplicationExit.mockResolvedValueOnce({ success: true })
    const progress = vi.fn()
    const running = init.startDesktopStartup(preferences, progress)
    await vi.waitFor(() =>
      expect(progress).toHaveBeenCalledWith(expect.objectContaining({ runtimeStatus: 'retrying' }))
    )
    await init.stopDesktopStartup(true, 'normal')
    expect(await running).toMatchObject({ success: false, code: 'OPERATION_CANCELLED' })
    expect(backend.startForHandoff).not.toHaveBeenCalled()
    expect(existsSync(file)).toBe(false)
  })

  it('首源 503 后镜像缺包仍自动重试，恢复后只放行一次', async () => {
    const init = await desktop()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] })
    const hosts: string[] = []
    vi.stubGlobal('fetch', async (url: string) => {
      if (url.includes('version-plugins')) throw new TypeError('offline')
      hosts.push(new URL(url).hostname)
      if (hosts.length === 1) return new Response(null, { status: 503 })
      if (hosts.length === 2) return new Response(null, { status: 404 })
      return new Response('<a href="auto_mas_test-2.0-py3-none-any.whl">whl</a>')
    })
    const progress = vi.fn()
    const running = init.startDesktopStartup(preferences, progress)
    await vi.waitFor(() =>
      expect(progress).toHaveBeenCalledWith(expect.objectContaining({ runtimeStatus: 'retrying' }))
    )
    await vi.advanceTimersByTimeAsync(2000)
    expect(await running).toMatchObject({ success: true })
    expect(hosts).toEqual(['index.test', 'other.test', 'index.test'])
    expect(actions.filter(action => action === 'activate')).toHaveLength(1)
  })

  it('所有来源均为 404 时不等待，不跳过撤包检查', async () => {
    const init = await desktop()
    vi.stubGlobal('fetch', async (url: string) => {
      if (url.includes('version-plugins')) throw new TypeError('offline')
      return new Response(null, { status: 404 })
    })
    const progress = vi.fn()
    expect(await init.startDesktopStartup(preferences, progress)).toMatchObject({
      success: false,
      code: 'YANK_QUERY_INCOMPLETE',
    })
    expect(progress).not.toHaveBeenCalledWith(
      expect.objectContaining({ runtimeStatus: 'retrying' })
    )
    expect(backend.startForHandoff).not.toHaveBeenCalled()
  })

  it.each([
    { processExited: false },
    { processExited: true, windowsError: 5 },
    { processExited: true, activationRequested: true },
    { processExited: true, businessDeferred: false },
  ])('退出未确认、权限或放行边界不安全时不重启后端 %o', async context => {
    const init = await desktop()
    network(() => true)
    backend.startForHandoff.mockResolvedValueOnce({
      success: false,
      code: 'BACKEND_SPAWN_FAILED',
      retryable: true,
      runtimeFailure: { businessDeferred: true, ...context },
    })
    expect(await init.startDesktopStartup(preferences)).toMatchObject({
      success: false,
      code: 'BACKEND_SPAWN_FAILED',
    })
    expect(backend.startForHandoff).toHaveBeenCalledTimes(1)
    expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
  })

  it.runIf(process.platform === 'win32')(
    '配置可读写但暂时不能替换时只重试结算',
    async () => {
      const init = await desktop()
      network(() => true)
      writeJson(config, { initializedVersion: version })
      // Node 打开的文件允许共享删除。用独立的 Windows 句柄保留读写、阻止原子替换。
      const reader = spawn(
        'powershell.exe',
        [
          '-NoProfile',
          '-NonInteractive',
          '-Command',
          "$ErrorActionPreference='Stop'; $f=[IO.File]::Open($env:TEST_CONFIG,'Open','Read','ReadWrite');" +
            "try { [Console]::WriteLine('ready'); [Console]::ReadLine() } finally { $f.Dispose() }",
        ],
        { windowsHide: true, env: { ...process.env, TEST_CONFIG: config } }
      )
      const closed = once(reader, 'close')
      try {
        const [ready] = await Promise.race([once(reader.stdout, 'data'), closed])
        expect(String(ready).trim()).toBe('ready')
        const started = await init.startDesktopStartup(preferences, update => {
          if (update.startupPlan) init.respondStartupPlan(update.startupPlan.operationId, true)
          if (update.runtimeStatus === 'retrying') reader.stdin.end()
        })
        expect(started.success).toBe(true)
        for (const action of ['backup-quiescent', 'swap', 'boot', 'activate'])
          expect(actions.filter(a => a === action)).toHaveLength(1)
        expect(readJson(config)).toMatchObject({ initializedEnvironment: { appVersion: version } })
        expect(existsSync(file)).toBe(false)
      } finally {
        reader.stdin.end()
        await closed
      }
    },
    15000
  )

  it('换入记录和结算配置短暂被占用，重读配置后保存，不重复换入或启动后端', async () => {
    const init = await desktop()
    network(() => true)
    writeJson(config, { initializedVersion: version })
    const storage = await import('./startupOperation')
    const write = storage.writeJson
    let busy = true
    let checkpointBusy = true
    const persist = storage.checkpoint
    vi.spyOn(storage, 'checkpoint').mockImplementation((root, op, stage, status) => {
      if (checkpointBusy && stage === 'verifying_boot') {
        checkpointBusy = false
        throw Object.assign(new Error('busy'), { code: 'EBUSY' })
      }
      persist(root, op, stage, status)
    })
    vi.spyOn(storage, 'writeJson').mockImplementation((file, value) => {
      if (busy && file === config) {
        busy = false
        write(config, { initializedVersion: version, theme: 'dark' })
        throw Object.assign(new Error('busy'), { code: 'EBUSY' })
      }
      write(file, value)
    })
    const started = await init.startDesktopStartup(preferences, ({ startupPlan }) => {
      if (startupPlan) init.respondStartupPlan(startupPlan.operationId, true)
    })
    expect(started.success).toBe(true)
    expect(checkpointBusy).toBe(false)
    for (const action of ['backup-quiescent', 'swap'])
      expect(actions.filter(a => a === action)).toHaveLength(1)
    expect(readJson(config)).toMatchObject({
      theme: 'dark',
      initializedEnvironment: { appVersion: version },
    })
    expect(backend.startForHandoff).toHaveBeenCalledTimes(1)
    expect(backend.activateAfterHandoff).toHaveBeenCalledTimes(1)
  })

  it('候选下载短时失败后沿用已确认的锁，只换入并放行一次', async () => {
    const init = await desktop()
    network(() => true)
    writeJson(config, { initializedVersion: version })
    const base = boundary.create.getMockImplementation()!
    const ids: string[] = []
    boundary.create.mockImplementationOnce(opts => {
      const client = base(opts)
      return {
        ...client,
        prepareCandidate: async (args: { operationId: string }) => {
          ids.push(args.operationId)
          if (ids.length === 1)
            return {
              success: false,
              exitCode: 1,
              protocolErrors: [],
              code: 'UV_DOWNLOAD_FAILED',
              result: { retryable: true, details: { attempts: [{ failureKind: 'dns_failed' }] } },
            }
          return client.prepareCandidate(args)
        },
      }
    })
    const confirmations: string[] = []
    const running = init.startDesktopStartup(preferences, ({ startupPlan }) => {
      if (startupPlan) {
        confirmations.push(startupPlan.operationId)
        init.respondStartupPlan(startupPlan.operationId, true)
      }
    })
    expect(await running).toMatchObject({ success: true })
    expect(confirmations).toHaveLength(1)
    expect(ids).toEqual([confirmations[0], confirmations[0]])
    for (const action of ['solve', 'swap', 'activate'])
      expect(actions.filter(a => a === action)).toHaveLength(1)
  })

  it.each([
    { attempt: {}, httpStatus: undefined, expected: 2 },
    { attempt: { httpStatus: 403 }, httpStatus: undefined, expected: 1 },
    { attempt: { failureKind: 'network' }, httpStatus: 403, expected: 1 },
  ])(
    '首次准备源码时仅给未细分的远端查询失败一次机会 %o',
    async ({ attempt, httpStatus, expected }) => {
      vi.stubEnv('AUTO_MAS_RUNTIME_MODE', 'managed')
      vi.stubEnv('AUTO_MAS_RUNTIME_EXE', process.execPath)
      vi.spyOn(await import('./installGuard'), 'installBlockMessage').mockResolvedValue(null)
      const { InitializationService } = await import('./initializationService')
      const init = new InitializationService(root)
      const factory = boundary.create.getMockImplementation()!
      const ids: string[] = []
      boundary.create.mockImplementationOnce(opts => {
        const client = factory(opts)
        return {
          ...client,
          run: async (args: string[]) => {
            if (args[0] !== 'workspace' || args[1] !== 'stage') return client.run(args)
            ids.push(active().operationId)
            return {
              success: false,
              code: 'GIT_REMOTE_RESOLVE_FAILED',
              exitCode: 30,
              protocolErrors: [],
              hello: { command: 'workspace stage' },
              result: {
                retryable: true,
                stage: 'workspace.clone',
                message: '无法查询目标发布分支',
                details: {
                  httpStatus,
                  attempts: [
                    { operation: 'reference_discovery', failureKind: 'resolve_failed', ...attempt },
                  ],
                },
              },
            }
          },
        }
      })
      const result = await init.startDesktopStartup({ version, autoUpdate: false }, p => {
        if (p.startupPlan) init.respondStartupPlan(p.startupPlan.operationId, true)
      })
      expect(result).toMatchObject({ success: false, code: 'GIT_REMOTE_RESOLVE_FAILED' })
      expect(ids).toHaveLength(expected)
      expect(new Set(ids).size).toBe(1)
      expect(actions).not.toContain('swap')
      expect(backend.startForHandoff).not.toHaveBeenCalled()
    }
  )

  it('接手前一持锁方刚写入的更高版本时，释放租约并阻止降级', async () => {
    const init = await desktop()
    network(() => true)
    const unlock = vi.fn(async () => {})
    const factory = boundary.create.getMockImplementation()!
    boundary.create.mockImplementationOnce(opts => ({
      ...factory(opts),
      acquireOperationLock: vi
        .fn()
        .mockRejectedValueOnce(Object.assign(new Error('交接中'), { code: 'MUTATION_IN_PROGRESS' }))
        .mockImplementationOnce(async () => {
          writeJson(config, { initializedVersion: 'v5.10.0-beta.3' })
          return Object.assign(unlock, { capabilities })
        }),
    }))
    expect(await init.startDesktopStartup(preferences)).toMatchObject({
      success: false,
      code: 'STARTUP_BLOCKED',
      error: expect.stringContaining('v5.10.0-beta.3'),
    })
    expect(unlock).toHaveBeenCalledOnce()
    expect(backend.startForHandoff).not.toHaveBeenCalled()
    expect(existsSync(file)).toBe(false)
  })

  it('租约握手超时和后端创建失败各自恢复，已确认退出后只重启失败环节', async () => {
    const init = await desktop()
    network(() => true)
    const { RuntimeClientError } = await import('./runtime/protocol')
    const base = boundary.create.getMockImplementation()!
    boundary.create.mockImplementationOnce(opts => ({
      ...base(opts),
      acquireOperationLock: vi
        .fn()
        .mockImplementationOnce(async () => {
          throw new RuntimeClientError('RUNTIME_HANDSHAKE_TIMEOUT', '超时', {
            processExited: true,
            command: 'operation lease',
          })
        })
        .mockImplementation(base(opts).acquireOperationLock),
    }))
    backend.startForHandoff.mockResolvedValueOnce({
      success: false,
      code: 'BACKEND_SPAWN_FAILED',
      retryable: true,
      runtimeFailure: { businessDeferred: true, processExited: true },
    })
    expect(await init.startDesktopStartup(preferences)).toMatchObject({ success: true })
    expect(backend.startForHandoff).toHaveBeenCalledTimes(2)
    expect(backend.activateAfterHandoff).toHaveBeenCalledTimes(1)
    expect(actions).not.toContain('swap')
  })
})

it('整包接管查询失败后按原编号、原区间重试，已确认候选仍需复核', async () => {
  const op = await pendingUpgrade()
  const queryIssues = [{ packageName: 'plugin-x', version: '1.0.0b4', reason: 'timeout' }]
  boundary.query.mockResolvedValueOnce({
    code: 'YANK_QUERY_INCOMPLETE',
    message: '撤包未查清',
    queryIssues,
  })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    runtimeFailure: {
      conflictReport: { code: 'YANK_QUERY_INCOMPLETE', stage: 'yanks', queryIssues },
    },
  })
  expect(actions).not.toContain('boot')
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(lastId).toBe(op.operationId)
  expect(boundary.query.mock.calls[1][2].catalogTarget.originAppVersion).toBe(origin)
  expect(actions).not.toContain('discard-candidate')
  expect(actions).toContain('solve')
})

it('直接安装到另一版本后归档旧记录，不使用旧操作的候选或升级区间', async () => {
  const op = await pendingUpgrade()
  op.target.appVersion = 'v5.10.0-beta.1'
  op.target.originAppVersion = 'v5.8.0'
  writeJson(file, op)
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toEqual(op)
  expect(lastId).not.toBe(op.operationId)
  expect(actions).toContain('discard-candidate')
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
  expect(active().failureEvidence.swapState).toMatch(/环境已换入.*源码未移动.*续做原方案/)
  expect(actions).not.toContain('discard-candidate')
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
  await expect(
    service.run(version, origin, vi.fn(), {
      operationId: op.operationId,
      uninstalls: ['test'],
    })
  ).rejects.toThrow('修复记录已变化')
  expect(readFileSync(file)).toEqual(snapshot)

  swapFailed = false
  expect((await service.run(version, origin, vi.fn())).success).toBe(true)
  expect(lastId).toBe(op.operationId)
  expect(actions.filter(a => a === 'solve')).toHaveLength(1)
  const archived = readJson<StartupOperation>(
    join(dirname(file), 'history', op.operationId + '.json')
  )
  expect(archived?.userDecisions.confirmedUninstalls).toEqual(op.userDecisions.confirmedUninstalls)
})

it('整包插件加载失败不还原数据，保留失败阶段和成功版本，修复重试不重复还原', async () => {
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
        recovery: 'retained_current',
        dataRestored: false,
        lastSuccessfulStage: 'swap',
        conflicts: [{ packageName: 'auto-mas-test' }],
      },
    },
  })
  expect(readJson(config)).toEqual({ initializedVersion: origin })
  expect(actions).not.toContain('activate')
  current = { version, commit }
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(actions.filter(action => action === 'recover')).toHaveLength(1)
  expect(actions.filter(action => action === 'settle')).toHaveLength(1)
})

it('现役摘要失败取消只读查询，不暂存源码或准备工具', async () => {
  const started = Promise.withResolvers<void>()
  const create = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...create(options),
    baselineDigest: async ({ onState }) => {
      onState({ stage: 'workspace.check', details: { workspace: { healthy: true, ...current } } })
      await started.promise
      return { ...result('', {}), success: false, code: 'ENVIRONMENT_MISMATCH' }
    },
  }))
  boundary.query.mockImplementationOnce(async (_, __, ___, signal: AbortSignal) => {
    started.resolve()
    await new Promise<void>(resolve =>
      signal.addEventListener('abort', () => resolve(), { once: true })
    )
    signal.throwIfAborted()
  })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    code: 'ENVIRONMENT_MISMATCH',
  })
  expect(actions).not.toContain('workspace stage')
  expect(actions).not.toContain('environment ensure')
  expect(actions).not.toContain('solve')
})

it('直接覆盖在握手前失败保留新版和原数据', async () => {
  backend.startForHandoff.mockResolvedValueOnce({ success: false, error: '未能握手' })
  const res = await service.run(version, origin, vi.fn())
  expect(res.success).toBe(false)
  const op = active()
  expect(op.kind).toBe('full_upgrade')
  expect(op.processHandoff.oldBackend).toBeNull()
  expect(op.failureEvidence.recoveryResult).toBe('retained_current')
  expect(op.backup.restoreRequiredBeforeConfigLoad).toBe(false)
  expect(boundary.input.mock.calls[0][0]).toMatchObject({
    repoRoot: join(root, 'repo'),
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
    if (code === 'VERSION_REVOKED') expect(active().candidate).toBeNull()
    else expect(active().candidate).not.toBeNull()
    swapFailed = false
    expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
    expect(actions.filter(a => a === 'solve')).toHaveLength(2)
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

it('修复页的卸载选择仍需完整锁和数据影响确认', async () => {
  const op = await pendingUpgrade()
  op.status = 'needs_repair'
  op.stage = 'preparing'
  op.candidate = null
  writeJson(file, op)
  const retry = {
    operationId: op.operationId,
    uninstalls: [],
  }
  expect(await service.run(version, origin, vi.fn(), retry)).toMatchObject({ success: true })
  expect(boundary.confirm).toHaveBeenCalledOnce()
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

it.each([true, false])('备份与换入期间丢弃窗口和托盘偏好写入，交接成功=%s', async succeeds => {
  writeJson(config, {
    initializedVersion: origin,
    UI: { IfShowTray: true, location: '10,10' },
    lastCloseAction: 'quit',
    confirmBeforeClose: true,
  })
  const original = readFileSync(config, 'utf8')
  backupFailure = !succeeds
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementation(options => ({
    ...base(options),
    operation: async (action: string, id: string) => {
      if (action === 'backup-quiescent') {
        expect(() =>
          patchConfigFile(config, { confirmBeforeClose: false, lastCloseAction: 'tray' })
        ).toThrow('未保存关闭偏好')
        saveWindowState(config, { location: '20,30', size: '1200,800', maximized: false })
        saveWindowState(config, { location: '40,50', size: '1280,900', maximized: false })
        expect(readFileSync(config, 'utf8')).toBe(original)
      }
      if (action === 'swap') {
        saveWindowState(config, { maximized: true })
        expect(readFileSync(config, 'utf8')).toBe(original)
      }
      return operation(action, id)
    },
  }))
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: succeeds })
  expect(actions).toContain('backup-quiescent')
  if (succeeds) {
    expect(readJson(config)).toMatchObject({
      confirmBeforeClose: true,
      lastCloseAction: 'quit',
      initializedVersion: version,
      initializedEnvironment: { sourceCommit: commit },
    })
    expect(readJson<{ UI: object }>(config)?.UI).toEqual({ IfShowTray: true, location: '10,10' })
  } else {
    expect(readFileSync(config, 'utf8')).toBe(original)
  }
  saveWindowState(config, { maximized: false })
  expect(readJson(config)).toMatchObject({ UI: { maximized: false } })
})

it('两目录模式仅留历史附件时仍按首装写入操作清单', async () => {
  capabilities.push('operation.two_dir_backup.v1')
  try {
    writeJson(path('history/kept.json'), { keep: true })
    const boot = Promise.withResolvers<{ success: boolean }>()
    backend.startForHandoff.mockReturnValueOnce(boot.promise)
    const pending = service.run(version, undefined, vi.fn())
    await vi.waitFor(() => expect(backend.startForHandoff).toHaveBeenCalledOnce())
    const op = active()
    boot.resolve({ success: true })
    await pending
    expect(op.kind).toBe('first_run')
    expect(op.backup.directories).toEqual(['config', 'data'])
    expect(readJson(path('history/kept.json'))).toEqual({ keep: true })
  } finally {
    capabilities.pop()
  }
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
  expect(boundary.input.mock.calls[0][0].releaseInput.target.appVersion).toBe(version)
  expect(actions[0]).toBe('environment ensure')
  expect(actions.indexOf('solve')).toBeLessThan(actions.indexOf('workspace stage'))
  boot.resolve({ success: true })
  expect(await pending).toMatchObject({ success: true })
  expect(readJson(config)).toMatchObject({ initializedVersion: version })
  expect(actions.slice(-2)).toEqual(['settle', 'activate'])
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
        target: { lastSuccessfulAppVersion: null },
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
  expect((await service.run(version, undefined, vi.fn())).success).toBe(true)
  expect(boundary.input).toHaveBeenCalledTimes(1)
  for (const [, request] of boundary.input.mock.calls) {
    expect(request).toMatchObject({
      operationKind: 'existing_install_repair',
      includePresets: true,
      catalog: { presets: [{ packageName: 'auto-mas-test' }] },
    })
  }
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
    catalog(state)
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
  expect(actions).not.toContain('workspace stage')
  expect(active().userDecisions.confirmedAt).toBeNull()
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
      catalogDigest: catalogHash,
      sourceCommit: commit,
      environmentDigest,
      sdkVersion: sdk,
      excludedVersions: {},
      installedPluginsDigest: digest([['auto-mas-test', '1.0']]),
    },
  })
  if (!drift)
    boundary.query.mockImplementationOnce(async (_, state) => {
      catalog(state)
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
  if (drift) expect(boundary.confirm).toHaveBeenCalledOnce()
  if (!drift) {
    expect(boundary.input).not.toHaveBeenCalled()
    expect(boundary.query.mock.calls.at(-1)?.[2].catalogTarget).toEqual({
      appVersion: version,
      originAppVersion: version,
    })
    expect(actions).toEqual(['baseline-digest', 'boot', 'activate'])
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
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: true,
    recoveryKind: 'hot',
    recoveryMessage: expect.stringContaining('迁移失败'),
  })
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
    catalog(state)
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
      catalogDigest: catalogHash,
      sourceCommit: commit,
      sdkVersion: sdk,
      environmentDigest,
      installedPluginsDigest: digest([]),
      excludedVersions: {},
    },
  })
  boundary.query.mockImplementation(async (_, state) => {
    catalog(state)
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
  '同 SDK 热更源码变化总是重解并确认（约束改变 $changed，版本留空 $emptyVersions）',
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
      catalog(state)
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
    expect(actions).toContain('solve')
    expect(actions).toContain('prepare')
    expect(boundary.confirm).toHaveBeenCalledOnce()
    expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
      lock: { sha256: expect.any(String) },
      candidate: { venvDir: expect.stringContaining('/venv') },
    })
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
      catalogDigest: catalogHash,
      sourceCommit: commit,
      sdkVersion: sdk,
      environmentDigest,
      installedPluginsDigest: digest([]),
      excludedVersions: {},
    }
    writeJson(config, { initializedVersion: version, initializedEnvironment: saved })
    boundary.query.mockImplementation(async (_, state) => {
      catalog(state)
      Object.assign(state, { yanksChecked: true, yanksStatus: 'ok', packages: [] })
    })
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(readJson(config)).toMatchObject({ initializedEnvironment: saved })
    expect(actions.filter(a => a === 'baseline-digest')).toHaveLength(1)
    expect(existsSync(file)).toBe(false)
    actions = []
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(boundary.query.mock.calls.at(-1)?.[2].catalogTarget).toEqual({
      appVersion: version,
      originAppVersion: version,
    })
    expect(actions).toEqual(['baseline-digest', 'boot', 'activate'])
  }
)

it('结案返回前不放行业务也不返回启动成功', async () => {
  vi.stubEnv('AUTO_MAS_RUNTIME_MODE', 'managed')
  vi.stubEnv('AUTO_MAS_RUNTIME_EXE', process.execPath)
  const { InitializationService } = await import('./initializationService')
  const guard = vi
    .spyOn(await import('./installGuard'), 'installBlockMessage')
    .mockResolvedValue(null)
  const init = new InitializationService(root)
  writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
  boundary.query.mockImplementation(async (_, state) => {
    catalog(state)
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
    const result = init.startDesktopStartup(
      { version, initializedVersion: version, autoUpdate: false },
      p => {
        if (p.startupPlan) init.respondStartupPlan(p.startupPlan.operationId, true)
      }
    )
    await vi.waitFor(() => expect(active().stage).toBe('completed'))
    expect(readJson(config)).toMatchObject({ initializedVersion: version })
    expect(held).toBe(true)
    expect(actions).not.toContain('activate')
    const proof = Symbol('verified closed backend')
    backend.localWindowExitProof.mockReturnValue(proof)
    expect(init.localWindowExitProof()).toBeUndefined()
    expect(init.reserveLocalWindowExit(proof)).toBe(false)
    expect(backend.reserveLocalWindowExit).not.toHaveBeenCalled()
    cleanup.resolve()
    expect(await result).toMatchObject({ success: true })
    expect(actions.slice(-2)).toEqual(['settle', 'activate'])
    await init.runtimeUpdateBlockMessage()
    expect(held).toBe(false)
  } finally {
    cleanup.resolve()
    guard.mockRestore()
    vi.unstubAllEnvs()
  }
})

describe('运行中准备同 SDK 热更（T14）', () => {
  const launch = () =>
    ({ mode: 'managed', appRoot: root, dataRoot: root, runtimePath: 'runtime.exe' }) as const
  const oldBackend = { pid: 4242, startedAt: new Date().toISOString() }
  const prepare = (remoteCommit = commit, signal?: AbortSignal) =>
    prepareOnlineHotUpdate(launch(), boundary.create({ appRoot: root }), {
      appVersion: version,
      releaseVersion: version,
      baseUrl: 'http://127.0.0.1:12345',
      remoteCommit,
      oldBackend,
      signal,
    })
  const skippedFile = () => join(dirname(file), 'skipped-commits.json')

  function installed(sdkVersion = sdk) {
    current = { version, commit: oldCommit }
    writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
    writeJson(config, {
      initializedVersion: version,
      initializedEnvironment: {
        appVersion: version,
        sourceCommit: oldCommit,
        catalogDigest: catalogHash,
        sdkVersion,
        environmentDigest,
        installedPluginsDigest: digest([['auto-mas-test', '1.0']]),
        excludedVersions: {},
      },
    })
    boundary.query.mockImplementation(async (_, state, options) => {
      if (options.catalogTarget) catalog(state)
      state.yanksChecked = true
      state.yanksStatus = 'ok'
      state.packages = [{ packageName: 'auto-mas-test', version: '1.0' }]
    })
  }

  /** 现役与目标源码各生成一份 T06 输入；可分别改写目标的 SDK 与宿主约束。 */
  function sources(
    target: { sdkVersion?: string; baselineSdk?: string; constraint?: string } = {}
  ) {
    const original = boundary.input.getMockImplementation()!
    boundary.input.mockImplementation(async (source, request) => {
      const value = await original(source, request)
      const staged = source.kind === 'online' || !!source.stagedSourceRoot
      value.baselineSdkVersion = target.baselineSdk ?? sdk
      value.solverInput.target.targetSourceCommit = request.target.targetSourceCommit
      value.solverInput.target.platform = request.target.platform
      value.solverInput.target.sdkVersion = staged
        ? (target.sdkVersion ?? target.baselineSdk ?? sdk)
        : (target.baselineSdk ?? sdk)
      value.solverInput.hostDependencies = ['dep']
      value.solverInput.hostConstraints = [staged ? (target.constraint ?? 'dep==1') : 'dep==1']
      return value
    })
  }

  it('Runtime 实际 SDK 不同，立即停止，不查询撤包或业务后端', async () => {
    installed('5.10.0b2.dev55')
    expect(await prepare()).toMatchObject({ status: 'rejected', requiresFullUpgrade: true })
    expect(boundary.query).not.toHaveBeenCalled()
    expect(boundary.input).not.toHaveBeenCalled()
    expect(actions).not.toContain('solve')
  })

  it('同 SDK 热更按操作锁协商的两目录范围写入交接清单', async () => {
    installed()
    wheels = [{ package: 'auto-mas-test', version: '1.0' }]
    sources()
    capabilities.push('operation.two_dir_backup.v1')
    try {
      expect(await prepare()).toMatchObject({ status: 'ready' })
      expect(active()).toMatchObject({
        kind: 'same_sdk_hot_update',
        backup: { directories: ['config', 'data'] },
      })
    } finally {
      capabilities.pop()
    }
  })

  it.each(['normal', 'restart'])('下次启动直接换入暂存源码，并保留启动来源 %s', async reason => {
    installed()
    // 包版本不变：后台准备直接接受方案，无需启动时确认。
    wheels = [{ package: 'auto-mas-test', version: '1.0' }]
    sources()
    const result = await prepare()
    expect(boundary.input.mock.calls[0][0]).toEqual({
      kind: 'online',
      baseUrl: 'http://127.0.0.1:12345',
    })
    expect(boundary.input.mock.calls[0][1]).toMatchObject({
      hostDependencies: ['dep'],
      uvLock: 'version=1',
    })
    expect(result).toMatchObject({ status: 'ready', confirmAtStartup: false })
    expect(boundary.input.mock.calls[0][1].catalog).toMatchObject({
      targetVersion: version,
      originVersion: version,
      presets: [{ packageName: 'auto-mas-test' }],
    })
    expect(boundary.query.mock.calls[0][2].checkYanks).toBe(false)
    expect(boundary.query.mock.calls[1][0].onlinePlugins).toEqual([
      { packageName: 'auto-mas-test', version: '1.0' },
    ])
    expect(boundary.input.mock.invocationCallOrder[0]).toBeLessThan(
      boundary.query.mock.invocationCallOrder[1]
    )
    const op = active()
    expect(op).toMatchObject({
      kind: 'same_sdk_hot_update',
      stage: 'handoff_pending',
      status: 'waiting_handoff',
      target: { appVersion: version, originAppVersion: version, targetSourceCommit: commit },
      baseline: { appVersion: version, sdkVersion: sdk, sourceCommit: oldCommit },
      // 下次启动凭旧后端身份确认它已退出，才允许备份与换入。
      processHandoff: { oldBackend },
      candidate: {
        stagedSourceDir: 'runtime/candidates/' + op.operationId + '/repo',
      },
    })
    // 准备后可能正常关机再开机，直到重新拉起才能确定来源。
    expect(op.processHandoff.oldBackend?.exitReason).toBeUndefined()
    // 运行中只暂存与核对，不触碰现役环境。
    expect(actions).toContain('workspace stage')
    expect(actions).toContain('prepare')
    expect(actions).not.toContain('swap')
    expect(boundary.confirm).not.toHaveBeenCalled()

    actions = []
    const argv = process.argv
    try {
      finishScheduledWakeupQuit({ restart: reason === 'restart' })
      if (reason === 'restart') process.argv = [argv[0], ...boundary.relaunch.mock.calls[0][0].args]
      else expect(boundary.relaunch).not.toHaveBeenCalled()
      expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    } finally {
      cancelScheduledWakeupQuit()
      process.argv = argv
    }
    expect(actions).not.toContain('workspace stage')
    expect(actions).toContain('workspace verify-existing')
    expect(boundary.confirm).not.toHaveBeenCalled()
    expect(boundary.input.mock.calls.at(-1)?.[1].catalog).toEqual(
      boundary.input.mock.calls[0][1].catalog
    )
    // 换入前按最新撤包快照重解；锁未变时只复核已备好的候选，不重新准备。
    expect(actions).toContain('verify')
    expect(actions).not.toContain('prepare')
    expect(actions).toContain('swap')
    expect(backend.startForHandoff).toHaveBeenCalledWith(
      expect.objectContaining({ AUTO_MAS_START_REASON: reason }),
      true,
      expect.anything()
    )
    expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
      status: 'ready',
      target: { targetSourceCommit: commit },
      processHandoff: { oldBackend: { exitReason: reason } },
    })
  })

  it.each(['before-preview', 'during-preview', 'retry'] as const)(
    '同 SDK 热更在联机预检完成前中断后，仍启动旧环境并可重新联机准备（%s）',
    async mode => {
      installed()
      wheels = [{ package: 'auto-mas-test', version: '1.0' }]
      const preset = path('resources/preset/solver-input.json')
      writeJson(preset, {
        target: { ...identity, appVersion: version, targetSourceCommit: oldCommit },
        hostDependencies: ['dep'],
        hostConstraints: ['dep==1'],
      })
      const manifest = path('resources/preset/release.json')
      const savedManifest = readJson<{ sha256: Record<string, string> }>(manifest)!
      savedManifest.sha256['resources/preset/solver-input.json'] = (await sha256(preset))!
      writeJson(manifest, { ...savedManifest, sourceCommit: oldCommit })
      const originalInput = boundary.input.getMockImplementation()!
      const controller = new AbortController()
      if (mode === 'before-preview') {
        const originalQuery = boundary.query.getMockImplementation()!
        boundary.query.mockImplementationOnce(async (...args) => {
          await originalQuery(...args)
          controller.abort()
        })
      }
      const fetch = vi.fn(async () => {
        controller.abort()
        throw controller.signal.reason
      })
      vi.stubGlobal('fetch', fetch)
      boundary.input.mockImplementation(readSolverInputPreview)
      await expect(prepare(commit, controller.signal)).rejects.toMatchObject({ name: 'AbortError' })
      expect(fetch).toHaveBeenCalledTimes(mode === 'before-preview' ? 0 : 1)
      const op = active()
      expect(op).toMatchObject({
        kind: 'same_sdk_hot_update',
        stage: 'preparing',
        status: 'waiting_handoff',
        target: { sdkVersion: sdk, targetSourceCommit: commit },
        candidate: null,
        lock: null,
      })
      expect(op.hostDigest).toBeUndefined()
      expect(existsSync(join(dirname(file), op.operationId, 'solver-input.json'))).toBe(false)
      if (mode === 'retry') {
        // 旧版已在同一准备记录上返回过该失败，修复页的重试也应能恢复。
        op.status = 'needs_repair'
        op.failureEvidence.code = 'TARGET_HOST_METADATA_MISSING'
        op.failureEvidence.failedStage = 'candidate.input'
        writeJson(file, op)
      }
      actions = []
      const restart = new StartupHandoff(launch(), backend, boundary.confirm)
      expect(
        await restart.run(
          version,
          version,
          vi.fn(),
          mode === 'retry' ? { operationId: op.operationId, uninstalls: [] } : undefined
        )
      ).toMatchObject({ success: true })
      expect(actions).toEqual([
        'baseline-digest',
        'workspace verify-existing',
        'settle',
        'baseline-digest',
        'boot',
        'activate',
      ])
      expect(readJson(config)).toMatchObject({
        initializedEnvironment: { sourceCommit: oldCommit },
      })
      expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
        status: 'cancelled',
        target: { targetSourceCommit: commit },
        failureEvidence: { code: 'TARGET_HOST_METADATA_MISSING', failedStage: 'candidate.input' },
      })
      expect(existsSync(file)).toBe(false)

      boundary.input.mockImplementation(originalInput)
      sources()
      expect(await prepare()).toMatchObject({ status: 'ready', confirmAtStartup: false })
      expect(active().operationId).not.toBe(op.operationId)
      expect(readJson(config)).toMatchObject({
        initializedEnvironment: { sourceCommit: oldCommit },
      })
    }
  )

  it('已准备的热更丢失宿主求解材料时仍报告错误，不静默弃置候选', async () => {
    installed()
    wheels = [{ package: 'auto-mas-test', version: '1.0' }]
    const manifest = path('resources/preset/release.json')
    writeJson(manifest, { ...readJson<Record<string, unknown>>(manifest), sourceCommit: oldCommit })
    sources()
    expect(await prepare()).toMatchObject({ status: 'ready' })
    const op = active()
    const snapshot = join(dirname(file), op.operationId, 'solver-input.json')
    expect(op.hostDigest).toBeTruthy()
    expect(op.lock).toBeTruthy()
    rmSync(snapshot)
    boundary.input.mockImplementation(readSolverInputPreview)
    actions = []
    expect(await service.run(version, version, vi.fn())).toMatchObject({
      success: false,
      code: 'TARGET_HOST_METADATA_MISSING',
    })
    expect(active()).toMatchObject({
      operationId: op.operationId,
      status: 'needs_repair',
      failureEvidence: { code: 'TARGET_HOST_METADATA_MISSING', failedStage: 'candidate.input' },
    })
    expect(actions).not.toContain('settle')
    expect(actions).not.toContain('boot')
    expect(actions).not.toContain('swap')
  })

  it.each([true, false])(
    '热更重启重读磁盘插件并复用同锁候选（交接有宿主摘要 %s）',
    async hasDigest => {
      installed()
      installedPlugin('runtime/environment/venv', 'test', '1.0')
      const stagedCommit = commit
      const manifest = path('resources/preset/release.json')
      writeJson(manifest, {
        ...readJson<Record<string, unknown>>(manifest),
        sourceCommit: oldCommit,
      })
      const query = boundary.query.getMockImplementation()!
      boundary.query.mockImplementation(async (source, state, options) => {
        await query(source, state, options)
        if (state.catalog)
          Object.assign(state.catalog.presets[0], { pluginName: 'test', minVersion: '0.1.1b2' })
      })
      wheels = [{ package: 'auto-mas-test', version: '1.0' }]
      sources({ constraint: 'dep==2' })
      const online = boundary.input.getMockImplementation()!
      boundary.input.mockImplementationOnce(async (...args) => {
        const result = await online(...args)
        Object.assign(result.plugins[0], {
          enabled: false,
          dependents: [],
          effectiveSpecifier: 'auto-mas-test>=1.0',
          affectedData: { scripts: 0, plans: 0, games: 0, configTypes: [] },
        })
        Object.assign(result.solverInput, {
          requirements: ['auto-mas-test>=1.0'],
          allowSdkRanges: true,
          sdkPinnedPackages: ['auto-mas-test'],
          excludedVersions: {},
        })
        return result
      })
      expect(await prepare(stagedCommit)).toMatchObject({
        status: 'ready',
        confirmAtStartup: false,
      })
      const op = active()
      const snapshot = path('runtime-state/operations/' + op.operationId + '/solver-input.json')
      const expectedHostDigest = op.hostDigest
      expect(expectedHostDigest).toBeTruthy()
      if (!hasDigest) {
        delete op.hostDigest
        writeJson(file, op)
      }
      boundary.input.mockImplementation(readSolverInputPreview)
      actions = []
      const outcome = await service.run(version, version, vi.fn())
      expect(outcome, outcome.error).toMatchObject({ success: true })
      expect(readJson(snapshot)).toMatchObject({
        target: { targetSourceCommit: stagedCommit },
        hostConstraints: ['dep==2'],
        requirements: ['auto-mas-test>=1.0'],
      })
      expect(actions).toContain('workspace verify-existing')
      expect(actions).toContain('solve')
      expect(actions).toContain('swap')
      expect(actions).not.toContain('prepare')
      expect(boundary.confirm).not.toHaveBeenCalled()
      expect(readJson(config)).toMatchObject({
        initializedEnvironment: {
          operationId: op.operationId,
          hostDigest: expectedHostDigest,
          sourceCommit: stagedCommit,
        },
      })
    }
  )

  it('重复检查不重复暂存；远端前进时保留已备好的候选，并刷新旧后端身份', async () => {
    installed()
    // 包版本不变：后台准备直接接受方案，无需启动时确认。
    wheels = [{ package: 'auto-mas-test', version: '1.0' }]
    sources()
    const first = (await prepare()) as { operationId: string }
    const kept = { status: 'ready', operationId: first.operationId, remoteCommit: commit }
    expect(await prepare()).toMatchObject({ ...kept, confirmAtStartup: false })
    // Runtime 只能清理当前记录的候选，不能先毁掉已备好的候选再去验证新提交。
    expect(await prepare('c'.repeat(40))).toMatchObject(kept)
    expect(actions.filter(a => a === 'workspace stage')).toHaveLength(1)
    expect(actions).not.toContain('settle')
    expect(active().target.targetSourceCommit).toBe(commit)

    // 后端崩溃被重新拉起后，记录改指向当前进程。
    const restarted = { pid: 5151, startedAt: new Date(Date.now() + 1000).toISOString() }
    expect(
      await prepareOnlineHotUpdate(launch(), boundary.create({ appRoot: root }), {
        appVersion: version,
        releaseVersion: version,
        baseUrl: 'http://127.0.0.1:12345',
        remoteCommit: commit,
        oldBackend: restarted,
      })
    ).toMatchObject(kept)
    expect(active().processHandoff.oldBackend).toEqual(restarted)
    expect(active().status).toBe('waiting_handoff')
    expect(await prepare()).toMatchObject(kept)
  })

  it('确认期间暂存源码丢失时重新暂存原提交，作废旧确认再求解', async () => {
    installed()
    sources({ constraint: 'dep==2' })
    expect(await prepare()).toMatchObject({ status: 'ready', confirmAtStartup: true })
    const op = active()
    const dir = join(root, op.candidate!.stagedSourceDir!)
    boundary.confirm.mockImplementationOnce(async () => {
      rmSync(dir, { recursive: true })
      return true
    })
    actions = []
    expect(await service.run(version, version, vi.fn())).toMatchObject({
      success: false,
      code: 'STAGED_SOURCE_CHANGED',
    })
    expect(actions.filter(action => action.startsWith('workspace '))).toEqual([
      'workspace verify-existing',
      'workspace stage',
    ])
    expect(actions).not.toContain('swap')
    expect(active()).toMatchObject({
      operationId: op.operationId,
      target: { targetSourceCommit: commit },
      userDecisions: { confirmedAt: null },
    })
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(boundary.confirm).toHaveBeenCalledTimes(2)
    expect(actions).toContain('swap')
  })

  it('包版本有变化时照常备好候选，只把确认留到下次启动，运行中不弹窗', async () => {
    installed()
    sources({ constraint: 'dep==2' })
    expect(await prepare()).toMatchObject({ status: 'ready', confirmAtStartup: true })
    expect(boundary.confirm).not.toHaveBeenCalled()
    expect(actions).toContain('prepare')
    const op = active()
    expect(op).toMatchObject({
      stage: 'handoff_pending',
      status: 'waiting_handoff',
      userDecisions: { confirmedAt: null },
    })
    expect(op.lock).not.toBeNull()
    expect(op.candidate).not.toBeNull()
    actions = []

    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    // 启动换入前展示方案；确认后复核并复用运行中备好的候选。
    expect(boundary.confirm).toHaveBeenCalledOnce()
    expect(actions).toContain('verify')
    expect(actions).not.toContain('prepare')
    expect(actions).toContain('swap')
  })

  it.each([
    { name: '相邻开发修订', baselineSdk: '5.10.0b2.dev5', sdkVersion: '5.10.0b2.dev6' },
    { name: '开发修订转正', baselineSdk: '5.10.0b2.dev5', sdkVersion: '5.10.0b2' },
    { name: '契约变更递增预发布号', baselineSdk: '5.10.0b2', sdkVersion: '5.10.0b3' },
  ])('$name：SDK 不同则拒绝热更并指引整包升级，现役不受影响', async target => {
    installed(target.baselineSdk)
    sources(target)
    expect(await prepare()).toMatchObject({
      status: 'rejected',
      code: 'SDK_VERSION_MISMATCH',
      retryable: false,
      requiresFullUpgrade: true,
    })
    expect(existsSync(file)).toBe(false)
    expect(actions).toContain('settle')
    expect(actions).not.toContain('solve')
    expect(actions).not.toContain('swap')
    expect(backend.stopForHandoff).not.toHaveBeenCalled()
  })

  it('换入后启动失败回退并记下失败提交，此后不再准备同一提交', async () => {
    installed()
    sources()
    expect(await prepare()).toMatchObject({ status: 'ready' })
    dataRestored = true
    backend.startForHandoff.mockResolvedValueOnce({
      success: false,
      businessFailure: { stage: 'plugin_load', code: 'PLUGIN_LOAD_FAILED', message: '加载失败' },
    })
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(actions).toContain('recover')
    expect(readJson(skippedFile())).toEqual([commit])

    actions = []
    expect(await prepare()).toEqual({ status: 'skipped' })
    expect(actions).toEqual([])
    expect(existsSync(file)).toBe(false)
  })

  it.each([
    { name: '准备中途退出留下的记录', leftover: true },
    { name: '启动时拒绝插件变化', leftover: false },
  ])('$name：热更在换入前失败时放弃热更，按现役环境启动', async ({ leftover }) => {
    installed()
    let op: StartupOperation
    if (leftover) {
      // 运行中准备到一半应用退出：记录停在 preparing，目标源码已暂存。
      sources()
      expect(await prepare()).toMatchObject({ status: 'ready' })
      op = active()
      op.stage = 'preparing'
      op.status = 'in_progress'
      op.candidate = null
      writeJson(file, op)
      // 启动复核时发现目标 SDK 不同。
      sources({ sdkVersion: '5.10.0b2.dev9' })
    } else {
      sources({ constraint: 'dep==2' })
      expect(await prepare()).toMatchObject({ status: 'ready', confirmAtStartup: true })
      op = active()
      boundary.confirm.mockResolvedValue(false)
    }
    actions = []
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(actions).not.toContain('swap')
    expect(actions).toContain('settle')
    expect(actions).toContain('boot')
    expect(backend.activateAfterHandoff).toHaveBeenCalled()
    expect(existsSync(file)).toBe(false)
    expect(readJson(join(dirname(file), 'history', op.operationId + '.json'))).toMatchObject({
      stage: 'completed',
      status: 'cancelled',
      failureEvidence: { code: leftover ? 'SDK_VERSION_MISMATCH' : 'OPERATION_CANCELLED' },
    })
  })

  it('T06 直接报告 SDK 不同时按不可重试拒绝，定时检查不再重复下载', async () => {
    installed()
    const original = boundary.input.getMockImplementation()!
    boundary.input.mockImplementation(async (source, request) =>
      source.kind === 'online'
        ? {
            status: 'error',
            code: 'SDK_VERSION_MISMATCH',
            message:
              '显式 target.sdkVersion (5.10.0b2) 与实际 auto-mas-core (5.10.0b2.dev6) 不一致',
            retryable: false,
            queryIncomplete: false,
          }
        : original(source, request)
    )
    expect(await prepare()).toMatchObject({
      status: 'rejected',
      code: 'SDK_VERSION_MISMATCH',
      retryable: false,
      requiresFullUpgrade: true,
    })
    expect(existsSync(file)).toBe(false)
  })

  it('热更接管时撤包查询未完成，保留原操作供重试，查清后才换入', async () => {
    installed()
    sources()
    expect(await prepare()).toMatchObject({ status: 'ready' })
    const { operationId } = active()
    boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '撤包未查清' })
    actions = []
    expect(await service.run(version, version, vi.fn())).toMatchObject({
      success: false,
      runtimeFailure: { conflictReport: { outcome: 'query_incomplete' } },
    })
    expect(active()).toMatchObject({ operationId, status: 'needs_repair' })
    expect(actions).not.toContain('swap')
    expect(actions).not.toContain('boot')

    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(actions).toContain('swap')
    expect(lastId).toBe(operationId)
  })

  it('旧后端退出或备份未确认时保留现场进入修复，不当作放弃热更', async () => {
    installed()
    sources()
    expect(await prepare()).toMatchObject({ status: 'ready' })
    const op = active()
    backupFailure = true
    expect(await service.run(version, version, vi.fn())).toMatchObject({
      success: false,
      code: 'BACKEND_STILL_RUNNING',
    })
    expect(active()).toMatchObject({
      operationId: op.operationId,
      kind: 'same_sdk_hot_update',
      status: 'needs_repair',
    })
    expect(actions).not.toContain('settle')
    expect(actions).not.toContain('swap')
  })

  it('换入时新旧均撤包被隔离：现场留给修复页，不当作放弃热更', async () => {
    installed()
    sources()
    expect(await prepare()).toMatchObject({ status: 'ready' })
    const op = active()
    const base = boundary.create.getMockImplementation()!
    boundary.create.mockImplementationOnce(options => ({
      ...base(options),
      operation: async (action: string, id: string) => {
        if (action === 'swap')
          return result(id, {
            oldBackendExited: true,
            nextStage: 'preparing',
            previousParked: true,
          })
        return operation(action, id)
      },
    }))
    const failed = await service.run(version, version, vi.fn())
    expect(failed).toMatchObject({ success: false, code: 'VERSION_REVOKED' })
    expect(active()).toMatchObject({
      operationId: op.operationId,
      kind: 'same_sdk_hot_update',
      stage: 'preparing',
      status: 'needs_repair',
      previousParked: true,
    })
    expect(actions).not.toContain('settle')
    expect(actions).not.toContain('boot')
  })

  it('放弃热更时清理未完成：保留已结案记录并提示重试，不白跑一轮启动', async () => {
    installed()
    sources({ constraint: 'dep==2' })
    expect(await prepare()).toMatchObject({ status: 'ready', confirmAtStartup: true })
    const op = active()
    boundary.confirm.mockResolvedValue(false)
    const base = boundary.create.getMockImplementation()!
    boundary.create.mockImplementationOnce(options => ({
      ...base(options),
      operation: async (action: string, id: string) => {
        if (action === 'settle') return result(id, { cleanupPending: true })
        return operation(action, id)
      },
    }))
    actions = []
    await expect(service.run(version, version, vi.fn())).rejects.toThrow('候选清理未完成')
    expect(active()).toMatchObject({
      operationId: op.operationId,
      stage: 'completed',
      status: 'cancelled',
    })
    expect(actions).not.toContain('boot')
  })

  it('远端落到已跳过的提交时，已备好的热更仍报就绪', async () => {
    installed()
    wheels = [{ package: 'auto-mas-test', version: '1.0' }]
    sources()
    const first = (await prepare()) as { operationId: string }
    const failed = 'd'.repeat(40)
    writeJson(skippedFile(), [failed])
    expect(await prepare(failed)).toMatchObject({
      status: 'ready',
      operationId: first.operationId,
      remoteCommit: commit,
    })
    expect(active().operationId).toBe(first.operationId)
  })

  it('求解无解时带回冲突插件与依赖者明细，现役不受影响', async () => {
    installed()
    sources()
    const conflicts = [
      {
        packageName: 'dep',
        requirements: ['dep==1', 'dep==2'],
        dependents: [{ pluginName: 'test', requirement: 'dep==2', path: ['auto-mas-test'] }],
      },
    ]
    const base = boundary.create.getMockImplementation()!
    boundary.create.mockImplementationOnce(options => ({
      ...base(options),
      solveCandidate: async ({ operationId: id }: { operationId: string }) => ({
        ...result(id, { code: 'DEPENDENCY_UNSOLVABLE', retryable: false }),
        success: false,
        exitCode: 1,
        conflictReport: {
          operationId: id,
          code: 'DEPENDENCY_UNSOLVABLE',
          stage: 'candidate.solve',
          retryable: false,
          outcome: 'unsolvable',
          message: '插件依赖冲突',
          conflicts,
        },
      }),
    }))
    expect(await prepare()).toMatchObject({
      status: 'rejected',
      code: 'DEPENDENCY_UNSOLVABLE',
      requiresFullUpgrade: false,
      conflictReport: { outcome: 'unsolvable', conflicts },
    })
    expect(existsSync(file)).toBe(false)
    expect(actions).not.toContain('swap')
  })

  it('已有其他未完成操作时不改动现场', async () => {
    installed()
    const op = newOperation(version, version, undefined, false, {})
    op.kind = 'online_plugin_batch'
    op.stage = 'draining_and_preparing'
    writeJson(file, op)
    const before = readFileSync(file, 'utf8')
    expect(await prepare()).toMatchObject({ status: 'busy' })
    expect(readFileSync(file, 'utf8')).toBe(before)
    expect(actions).toEqual([])
  })

  it('交接锁被占用或尚未完成启动检查时稍后重试', async () => {
    installed()
    const client = boundary.create({ appRoot: root })
    client.acquireOperationLock = async () => {
      throw new Error('无法独占交接锁')
    }
    await expect(
      prepareOnlineHotUpdate(launch(), client, {
        appVersion: version,
        releaseVersion: version,
        baseUrl: 'http://127.0.0.1:12345',
        remoteCommit: commit,
        oldBackend,
      })
    ).resolves.toEqual({ status: 'busy', message: '无法独占交接锁' })
    writeJson(config, { initializedVersion: origin })
    expect(await prepare()).toMatchObject({ status: 'busy' })
    expect(existsSync(file)).toBe(false)
  })
})

it('只有宿主间接依赖变化也展示完整方案，取消后不准备候选', async () => {
  current = { version, commit }
  writeJson(config, { initializedVersion: version })
  wheels = [
    { package: 'certifi', version: '1.0' },
    { package: 'httpcore', version: '1.0.9' },
  ]
  const input = boundary.input.getMockImplementation()!
  boundary.input.mockImplementationOnce(async (source, request) => {
    const preview = await input(source, request)
    preview.installedPackages = { certifi: '1.0', httpcore: '1.0.8', stale: '0.1' }
    preview.plugins = []
    preview.solverInput.requirements = []
    preview.solverInput.hostDependencies = ['httpx']
    return preview
  })
  boundary.confirm.mockResolvedValueOnce(false)
  expect((await service.run(version, version, vi.fn())).code).toBe('OPERATION_CANCELLED')
  expect(boundary.confirm).toHaveBeenCalledOnce()
  expect(boundary.confirm.mock.calls[0][0]).toMatchObject({
    choices: [],
    changes: {
      resolved: [{ packageName: 'httpcore', version: '1.0.9', installedVersion: '1.0.8' }],
      removed: [{ packageName: 'stale', version: '0.1' }],
      lockSha256: active().lock?.sha256,
      uninstalls: [],
    },
  })
  expect(active().userDecisions.confirmedAt).toBeNull()
  expect(actions).not.toContain('prepare')
  expect(actions).not.toContain('swap')
})

it('仅数据影响变化时重新确认，取消不复用旧确认时间或换入', async () => {
  const op = await pendingUpgrade()
  await service.run(version, origin, vi.fn())
  const confirmed = readJson<StartupOperation>(
    join(dirname(file), 'history', op.operationId + '.json')
  )!
  expect(confirmed.userDecisions.confirmedPlan).toBeTruthy()
  confirmed.stage = 'backing_up'
  confirmed.status = 'in_progress'
  confirmed.target.lastSuccessfulAppVersion = origin
  confirmed.preservedPrevious = null
  writeJson(config, { initializedVersion: origin })
  writeJson(file, confirmed)
  const input = boundary.input.getMockImplementation()!
  boundary.input.mockImplementationOnce(async (s, r) => {
    const res = await input(s, r)
    res.plugins[0].affectedData.plans = 10
    return res
  })
  boundary.confirm.mockResolvedValueOnce(false)
  actions = []
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    code: 'OPERATION_CANCELLED',
  })
  expect(boundary.confirm.mock.calls.at(-1)?.[0].choices[0].affectedData.plans).toBe(10)
  expect(active().userDecisions.confirmedAt).toBeNull()
  expect(actions).toContain('solve')
  expect(actions).not.toContain('swap')
})

it.each(['backup', 'cancel'])('在 %s 阶段退出只清理未应用候选', async phase => {
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementation(options => {
    const client = base(options)
    return {
      ...client,
      operation: async (action: string, id: string) => {
        if (action === 'backup-quiescent') {
          if (phase === 'cancel') service.cancel()
          throw new Error('未完成备份')
        }
        return operation(action, id)
      },
    }
  })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: false })
  if (phase === 'backup') {
    expect(active().candidate).not.toBeNull()
    expect(actions).not.toContain('discard-candidate')
    await service.discardOnExit()
  }
  expect(active()).toMatchObject({ stage: 'backing_up', status: 'needs_repair', candidate: null })
  expect(actions).toContain('prepare')
  expect(actions).toContain('discard-candidate')
  expect(actions).not.toContain('swap')
  expect(actions).not.toContain('boot')
})

it('热更同时替换已撤回的包时不回退旧提交，断网重试仍保留排除集', async () => {
  current = { version, commit: oldCommit }
  const op = newOperation(version, version, release, false, {})
  op.kind = 'same_sdk_hot_update'
  op.target.originAppVersion = version
  op.baseline.sdkVersion = sdk
  writeJson(
    path('runtime/candidates/' + op.operationId + '/repo/res/runtime-capabilities.json'),
    caps
  )
  writeJson(file, op)
  boundary.query.mockImplementationOnce(async (_, state) => {
    catalog(state)
    state.yanksChecked = true
    state.yanksStatus = 'yanked'
    state.excludedVersions['auto-mas-test'] = ['1.0']
  })
  backend.startForHandoff.mockResolvedValueOnce({ success: false, error: '加载失败' })
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: false })
  expect(active()).toMatchObject({
    replacedRevoked: true,
    failureEvidence: { recoveryResult: 'retained_current' },
  })
  expect(backend.startForHandoff).toHaveBeenCalledOnce()
  current = { version, commit }
  boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '断网' })
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: false })
  expect(active()).toMatchObject({
    retainedOperations: [op.operationId],
    failureEvidence: { excludedVersions: { 'auto-mas-test': ['1.0'] } },
  })
  expect(actions).not.toContain('settle')
  expect(actions).not.toContain('activate')
})

it('复用现役时启动失败可选择最近归档，还原后重新预检', async () => {
  current = { version, commit }
  writeJson(config, {
    initializedVersion: version,
    initializedEnvironment: {
      appVersion: version,
      sourceCommit: commit,
      environmentDigest,
      sdkVersion: sdk,
      catalogDigest: catalogHash,
      installedPluginsDigest: digest([]),
      excludedVersions: {},
    },
  })
  writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
  boundary.query.mockImplementation(async (_, state) => {
    catalog(state)
    Object.assign(state, { yanksChecked: true, yanksStatus: 'ok', packages: [] })
  })
  const id = '01K9T1B000A1B2C3D4E5F6G7H8'
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementation(options => ({
    ...base(options),
    operation: async (action: string, op: string) => {
      if (action === 'latest-backup') {
        expect(op).toBeTruthy()
        expect(op).toBe(active().operationId)
        return result(op, {
          backup: {
            backupId: id,
            archiveSha256: digest('zip'),
            completedAt: new Date().toISOString(),
          },
        })
      }
      if (action === 'restore-backup') {
        expect(op).toBe(active().operationId)
        expect(active().restoreBackupID).toBe(id)
        expect(active().restoreBackupSHA256).toBe(digest('zip'))
        actions.push(action)
        return result(op, { oldBackendExited: true, dataRestored: true })
      }
      return operation(action, op)
    },
  }))
  backend.startForHandoff.mockResolvedValueOnce({ success: false, error: '启动失败' })
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: false,
    runtimeFailure: { conflictReport: { backup: { id }, stage: 'business_start' } },
  })
  expect(actions).not.toContain('activate')
  expect(
    await service.run(version, version, vi.fn(), {
      operationId: active().operationId,
      uninstalls: [],
      restoreBackupId: id,
    })
  ).toMatchObject({ success: true })
  expect(actions.indexOf('restore-backup')).toBeLessThan(actions.lastIndexOf('baseline-digest'))
  expect(actions.slice(-3)).toEqual(['boot', 'settle', 'activate'])
})

it('结案清理失败仍保留 ready 记录，下一轮只补清理', async () => {
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...base(options),
    operation: async (action: string, id: string) => {
      if (action === 'settle') throw new Error('占用')
      return operation(action, id)
    },
  }))
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(active()).toMatchObject({ stage: 'completed', status: 'ready' })
  expect(actions.at(-1)).toBe('activate')
  current = { version, commit }
  actions = []
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(actions[0]).toBe('settle')
  expect(actions).not.toContain('recover')
})

it('首装联合求解无解不会准备源码、启动工具或候选', async () => {
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...base(options),
    solveCandidate: async () => ({
      conflictReport: {
        outcome: 'unsolvable',
        message: '无解',
        code: 'DEPENDENCY_UNSOLVABLE',
        stage: 'candidate.solve',
        retryable: false,
        conflicts: [],
      },
    }),
  }))
  expect(await service.run(version, undefined, vi.fn())).toMatchObject({
    success: false,
    code: 'DEPENDENCY_UNSOLVABLE',
  })
  expect(actions).toEqual(['environment ensure'])
  expect(boundary.confirm).not.toHaveBeenCalled()
  expect(active().candidate).toBeNull()
})

it('热更回退后旧环境也失败时仍阻断业务，并记录跳过的提交', async () => {
  const op = newOperation(version, version, release, false, {})
  current = { version, commit: oldCommit }
  op.kind = 'same_sdk_hot_update'
  op.target.originAppVersion = version
  op.baseline.sdkVersion = sdk
  writeJson(
    path('runtime/candidates/' + op.operationId + '/repo/res/runtime-capabilities.json'),
    caps
  )
  writeJson(file, op)
  dataRestored = true
  backend.startForHandoff
    .mockResolvedValueOnce({ success: false, error: '迁移失败' })
    .mockResolvedValueOnce({ success: false, error: '恢复后仍无法启动' })
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: false,
    error: '恢复后仍无法启动',
  })
  expect(readJson(join(dirname(file), 'skipped-commits.json'))).toEqual([commit])
  expect(active().status).toBe('needs_repair')
  expect(actions).not.toContain('activate')
})

it('换入时目录仍被占用则仅报告能观察到的位置，不清理或放行业务', async () => {
  const op = await pendingUpgrade()
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...base(options),
    operation: async (action: string, id: string) => {
      if (action === 'verify-takeover') throw new Error('占用')
      if (action === 'swap') {
        mkdirSync(join(root, 'runtime/previous', op.operationId, 'venv'), { recursive: true })
        throw new Error('移动失败')
      }
      return operation(action, id)
    },
  }))
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    error: expect.stringMatching(/旧副本.*候选.*解除占用/),
  })
  expect(active().stage).toBe('swapping')
  expect(actions).not.toContain('discard-candidate')
  expect(actions).not.toContain('boot')
})

it.each(['auto', 'custom', 'digest-mismatch', 'changed-index'] as const)(
  '整包接管只复用已核验的在线选源，实际锁变化仍要重新确认（%s）',
  async mode => {
    const op = await pendingUpgrade()
    const sources =
      mode === 'auto'
        ? undefined
        : [
            { key: 'user', simpleUrl: 'https://mirror.example/simple/' },
            { key: 'fallback', simpleUrl: 'https://backup.example/simple/' },
          ]
    const preset =
      mode === 'changed-index'
        ? [{ key: 'new', simpleUrl: 'https://new.example/simple/' }]
        : [{ key: 'pypi', simpleUrl: 'https://pypi.org/simple/' }]
    const reuse = mode === 'auto' || mode === 'custom'
    const original = boundary.input.getMockImplementation()!
    boundary.input.mockImplementation(async (...args) => {
      const result = await original(...args)
      result.solverInput.sources = sources
      result.plugins[0].action = 'upgrade'
      return result
    })
    await service.run(version, origin, vi.fn())
    const saved = readJson<StartupOperation>(
      join(dirname(file), 'history', op.operationId + '.json')
    )!
    saved.target.lastSuccessfulAppVersion = origin
    saved.stage = 'handoff_pending'
    saved.status = 'waiting_handoff'
    saved.preservedPrevious = null
    if (mode === 'digest-mismatch') saved.hostDigest = digest('unrelated')
    writeJson(config, { initializedVersion: origin })
    writeJson(file, saved)
    actions = []
    boundary.confirm.mockClear()
    boundary.input.mockImplementation(async (...args) => {
      const result = await original(...args)
      result.solverInput.sources = preset
      return result
    })
    expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
    const input = join(dirname(file), op.operationId, 'solver-input.json')
    expect(readJson<{ sources?: unknown }>(input)?.sources).toEqual(
      mode === 'changed-index' ? preset : reuse ? sources : undefined
    )
    expect(actions).toContain('solve')
    expect(actions.includes('verify')).toBe(reuse)
    expect(actions.includes('prepare')).toBe(!reuse)
    expect(boundary.confirm).toHaveBeenCalledTimes(reuse ? 0 : 1)
    if (!reuse) expect(boundary.confirm.mock.calls[0][0].choices[0].action).toBe('upgrade')
  }
)

it('交接输入仅缺少暂存目录时保留同锁候选，不再准备或确认', async () => {
  const op = await pendingUpgrade()
  await service.run(version, origin, vi.fn())
  const saved = readJson<StartupOperation>(
    join(dirname(file), 'history', op.operationId + '.json')
  )!
  saved.target.lastSuccessfulAppVersion = origin
  saved.stage = 'handoff_pending'
  saved.status = 'waiting_handoff'
  saved.preservedPrevious = null
  saved.candidate!.stagedSourceDir = null
  const input = join(dirname(file), op.operationId, 'solver-input.json')
  const previous = readJson<Record<string, unknown>>(input)!
  delete previous.stagedSourceDir
  writeJson(input, previous)
  writeJson(config, { initializedVersion: origin })
  writeJson(file, saved)
  actions = []
  boundary.confirm.mockClear()
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(actions).toContain('verify')
  expect(actions).not.toContain('prepare')
  expect(boundary.confirm).not.toHaveBeenCalled()
})
it.each(['before-backup', 'replan', 'marked-before-checkpoint'] as const)(
  'T15 中断转修复后首轮校验失败，下一次就绪仍可找回原号原选择 (%s)',
  async kind => {
    const op = await pendingOnline()
    const selection = {
      installs: [
        { uid: 'market', pluginName: 'test', packageName: 'auto-mas-test', version: '2.0' },
      ],
      uninstalls: [],
    }
    op.pluginBatch = { selection }
    op.stage = 'backing_up'
    op.status = 'needs_repair'
    if (kind !== 'before-backup') {
      op.backup = { executor: 'python_online' }
      op.failureEvidence.code = 'VERSION_REVOKED'
    }
    if (kind === 'marked-before-checkpoint')
      writeJson(config, {
        initializedVersion: version,
        lastOnlinePluginBatch: { operationId: op.operationId, repreview: true },
      })
    writeJson(file, op)
    const history = join(root, 'runtime-state/operations/history', op.operationId + '.json')
    const launch = {
      mode: 'managed',
      appRoot: root,
      dataRoot: root,
      runtimePath: 'runtime.exe',
    } as const
    const reopen = () =>
      new PluginBatchService(
        () => launch,
        () => backend as never,
        () => version,
        vi.fn()
      )
    boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '暂未查明' })
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: false })
    expect(readJson(config)).toMatchObject({
      lastOnlinePluginBatch: { operationId: op.operationId, repreview: true },
    })
    const original = kind !== 'replan' ? readJson(history) : undefined
    if (kind !== 'replan') {
      expect(original).toMatchObject({ operationId: op.operationId, pluginBatch: { selection } })
      expect(active().operationId).not.toBe(op.operationId)
    } else
      expect(active()).toMatchObject({
        operationId: op.operationId,
        kind: 'existing_install_repair',
      })
    expect(reopen().status()).toEqual({ phase: 'idle' })
    expect(actions).not.toContain('swap')
    expect(backend.startForHandoff).not.toHaveBeenCalled()

    const retry = active()
    retry.processHandoff.owner.pid = 2147483647
    writeJson(file, retry)
    const read = boundary.input.getMockImplementation()!
    boundary.input.mockImplementation(async (source, request) => {
      expect(request.operationKind).toBe('existing_install_repair')
      return read(source, request)
    })
    expect(
      (await new StartupHandoff(launch, backend, boundary.confirm).run(version, version, vi.fn()))
        .success
    ).toBe(true)
    backend.getStatus.mockReturnValue({ isRunning: true })
    expect(reopen().status()).toMatchObject({
      phase: 'failed',
      operationId: op.operationId,
      selection,
    })
    if (original) expect(readJson(history)).toEqual(original)
  }
)

async function pendingOnline() {
  const op = await pendingUpgrade()
  current = { version, commit }
  op.kind = 'online_plugin_batch'
  op.baseline.sourceCommit = commit
  op.target.originAppVersion = op.baseline.appVersion = version
  op.candidate!.stagedSourceDir = null
  writeJson(config, { initializedVersion: version })
  writeJson(file, op)
  return op
}
it('普通在线批次停稳还原同批数据，复查撤包后才启动旧后端', async () => {
  await pendingOnline()
  dataRestored = true
  backend.startForHandoff.mockResolvedValueOnce({
    success: false,
    businessFailure: { stage: 'plugin_load', code: 'LOAD_FAILED', message: '加载失败' },
  })
  const query = boundary.query.getMockImplementation()!
  boundary.query.mockImplementation(async (...args) => {
    actions.push('query')
    return query(...args)
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: true,
    recoveryKind: 'plugins',
  })
  expect(actions.slice(-5)).toEqual(['recover', 'query', 'boot', 'settle', 'activate'])
})
it('批次回退前的撤包复查断网，重启就绪后仍能按原编号看到回退原因', async () => {
  const op = await pendingOnline()
  op.pluginBatch = {
    selection: {
      installs: [
        { uid: 'market', pluginName: 'test', packageName: 'auto-mas-test', version: '2.0' },
      ],
      uninstalls: [],
    },
  }
  op.backup = { executor: 'python_online' }
  writeJson(file, op)
  dataRestored = true
  backend.startForHandoff.mockImplementationOnce(async () => {
    boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '断网' })
    return {
      success: false,
      businessFailure: { stage: 'plugin_load', code: 'LOAD_FAILED', message: '加载失败' },
    }
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: false })
  expect(actions).toContain('recover')
  expect(active().failureEvidence.dataRestored).toBe(true)
  expect(active().failureEvidence.recoveryResult).toBe('repair_required')
  expect(active().failureEvidence.t02YanksStatus).toBe('incomplete')
  expect(actions).not.toContain('activate')
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  backend.getStatus.mockReturnValue({ isRunning: true })
  const reopened = new PluginBatchService(
    () => ({ mode: 'managed', appRoot: root, dataRoot: root, runtimePath: 'runtime.exe' }),
    () => backend as never,
    () => version,
    vi.fn()
  )
  expect(reopened.status()).toMatchObject({
    phase: 'rolled_back',
    operationId: op.operationId,
    message: expect.stringContaining('LOAD_FAILED'),
  })
})
it('在线批次查询抖动保留原候选，退出才清理，已确认原锁可以重建', async () => {
  await pendingOnline()
  boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '暂不可用' })
  expect((await service.run(version, version, vi.fn())).success).toBe(false)
  expect(active().candidate).not.toBeNull()
  await service.discardOnExit()
  expect(active().candidate).toBeNull()
  expect(active().lock).not.toBeNull()
  expect(actions.filter(item => item === 'discard-candidate')).toHaveLength(1)
})
it('整包读取修复选项时退出，仍按原号清理未应用候选', async () => {
  const op = await pendingUpgrade()
  const create = boundary.create.getMockImplementation()!
  const leaseSteps: string[] = []
  boundary.create.mockImplementation(options => ({
    ...create(options),
    acquireOperationLock: async () => {
      leaseSteps.push('acquire')
      return async () => {
        leaseSteps.push('release')
      }
    },
    operation: async (action: string, id: string) => {
      if (action === 'swap')
        return result(id, { oldBackendExited: true, nextStage: 'preparing', previousParked: true })
      if (action === 'discard-candidate') {
        expect(id).toBe(op.operationId)
        leaseSteps.push(action)
      }
      return operation(action, id)
    },
  }))
  const reading = Promise.withResolvers<void>()
  const leave = Promise.withResolvers<void>()
  vi.spyOn(startupPreview, 'readLocalPackages').mockImplementationOnce(async () => {
    reading.resolve()
    await leave.promise
    return { installed: [], packages: {} }
  })
  const running = service.run(version, origin, vi.fn())
  await reading.promise
  expect(active()).toMatchObject({
    operationId: op.operationId,
    stage: 'preparing',
    status: 'needs_repair',
  })
  service.cancel()
  leave.resolve()
  await Promise.allSettled([running])
  expect(leaseSteps).toEqual(['acquire', 'release', 'acquire', 'discard-candidate', 'release'])
  await service.discardOnExit()
  expect(actions.filter(item => item === 'discard-candidate')).toHaveLength(1)
  expect(active()).toMatchObject({
    operationId: op.operationId,
    stage: 'preparing',
    status: 'needs_repair',
    failureEvidence: { code: 'VERSION_REVOKED' },
  })
  expect(readJson(config)).toEqual({ initializedVersion: origin })
  expect(backend.startForHandoff).not.toHaveBeenCalled()
})

function installedPlugin(site: string, name: string, installed: string) {
  writeFileSync(
    path(
      site +
        (process.platform === 'win32' ? '/Lib' : '/lib/python3.12') +
        '/site-packages/' +
        name +
        '.dist-info/METADATA'
    ),
    'Name: auto-mas-' +
      name +
      '\nVersion: ' +
      installed +
      '\nKeywords: auto-mas-plugin,auto-mas-id:' +
      name +
      '\n'
  )
}

it('双向撤包时脱离 swapping，修复页可重新选择插件', async () => {
  const parked = await pendingUpgrade()
  installedPlugin('runtime/previous/' + parked.operationId + '/venv', 'test', '1.0')
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...base(options),
    operation: async (action: string, id: string) => {
      if (action === 'swap')
        return result(id, { oldBackendExited: true, nextStage: 'preparing', previousParked: true })
      return operation(action, id)
    },
  }))
  const failed = await service.run(version, origin, vi.fn())
  expect(failed.code).toBe('VERSION_REVOKED')
  expect(failed.runtimeFailure?.conflictReport?.retryOnly).not.toBe(true)
  expect(failed.runtimeFailure?.conflictReport?.choices?.[0].pluginName).toBe('test')
  expect(active()).toMatchObject({
    stage: 'preparing',
    previousParked: true,
    lock: null,
    candidate: null,
  })
  expect(actions).not.toContain('boot')
  const id = active().operationId
  mkdirSync(join(root, 'runtime/previous', id, 'venv'), { recursive: true })
  actions = []
  expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
  expect(actions).not.toContain('baseline-digest')
  expect(actions).toContain('solve')
  expect(actions).toContain('prepare')
  expect(actions).toContain('activate')
})

it.each([
  'parked',
  'retained_current',
  'restored_previous',
  'retained_new_sdk_restored_data',
] as const)('修复时根据实际保留的环境重新读取可卸载插件 %s', async recovery => {
  const upgrade = recovery === 'retained_new_sdk_restored_data'
  const op = upgrade ? await pendingUpgrade() : await pendingOnline()
  op.failureEvidence.choices = undefined
  if (recovery === 'parked') {
    op.stage = 'swapping'
    op.status = 'in_progress'
  }
  writeJson(file, op)
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...base(options),
    operation: async (action: string, id: string) => {
      if (action === 'swap' && recovery === 'parked')
        return result(id, { oldBackendExited: true, nextStage: 'preparing', previousParked: true })
      if (action === 'recover') {
        current = { version, commit }
        dataRestored = true
        return result(id, { oldBackendExited: true, recoveryResult: recovery, dataRestored: true })
      }
      return operation(action, id)
    },
  }))
  if (recovery !== 'parked')
    backend.startForHandoff.mockResolvedValueOnce({
      success: false,
      businessFailure: { stage: 'plugin_load', code: 'LOAD_FAILED', message: '加载失败' },
    })
  const query = boundary.query.getMockImplementation()!
  boundary.query.mockImplementation(async (source, state, options) => {
    await query(source, state, options)
    if (dataRestored && recovery === 'restored_previous') state.yanksStatus = 'yanked'
  })
  const site =
    recovery === 'parked'
      ? 'runtime/previous/' + op.operationId + '/venv'
      : 'runtime/environment/venv'
  installedPlugin(site, 'test', upgrade ? '2.0' : '1.0')
  if (upgrade) installedPlugin(site, 'new', '3.0')
  const failure = await service.run(version, upgrade ? origin : version, vi.fn())
  const choices = failure.runtimeFailure?.conflictReport?.choices
  expect(choices?.map(p => [p.pluginName, p.installedVersion]).sort()).toEqual(
    upgrade
      ? [
          ['new', '3.0'],
          ['test', '2.0'],
        ]
      : [['test', '1.0']]
  )
  expect(active().failureEvidence.choices?.map(p => p.pluginName)).toEqual(
    choices?.map(p => p.pluginName)
  )
})
it('候选求解中的 Python 下载进度传到初始化回调', async () => {
  await pendingUpgrade()
  const base = boundary.create.getMockImplementation()!
  const transfer = {
    stage: 'candidate.solve',
    status: 'running',
    item: 'python.tar.gz',
    source: 'github',
    current: 45,
    total: 100,
    bytesPerSecond: 12,
    message: '下载 Python',
  }
  boundary.create.mockImplementationOnce(options => {
    const client = base(options)
    return {
      ...client,
      solveCandidate: async (
        request: Parameters<typeof client.solveCandidate>[0] & {
          onProgress?: (value: unknown) => void
        }
      ) => {
        request.onProgress?.(transfer)
        return client.solveCandidate(request)
      },
    }
  })
  const publish = vi.fn()
  expect((await service.run(version, origin, publish)).success).toBe(true)
  expect(publish).toHaveBeenCalledWith('下载 Python', transfer)
})

it('未随摘要返回源码检查的旧 Runtime 仍单独核对当前提交', async () => {
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementationOnce(options => ({
    ...base(options),
    baselineDigest: async () => result('', { environmentDigest }),
  }))
  expect((await service.run(version, origin, vi.fn())).success).toBe(true)
  expect(actions.filter(a => a === 'workspace check')).toHaveLength(1)
})

it('在线批次撤包后调整卸载项重新求解，多轮无解仍允许清空选择', async () => {
  const op = await pendingOnline()
  installedPlugin('runtime/environment/venv', 'test', '1.0')
  const query = boundary.query.getMockImplementation()!
  boundary.query.mockImplementation(async (source, state, options) => {
    await query(source, state, options)
    if (options.requestedInstalls) {
      state.yanksStatus = 'yanked'
      state.excludedVersions['auto-mas-test'] = ['2.0']
    }
  })
  const failure = await service.run(version, version, vi.fn())
  expect(failure.code).toBe('VERSION_REVOKED')
  expect(failure.runtimeFailure?.conflictReport?.choices?.[0].pluginName).toBe('test')
  // 旧后端暂未退出时，保留原批次及可选插件，允许在同一修复页重试。
  operation.mockResolvedValueOnce({
    ...result(op.operationId, { code: 'BACKEND_STILL_RUNNING', retryable: true }),
    success: false,
    exitCode: 1,
  })
  const busy = await service.run(version, version, vi.fn(), {
    operationId: op.operationId,
    uninstalls: ['test'],
  })
  expect(busy).toMatchObject({
    success: false,
    code: 'BACKEND_STILL_RUNNING',
    retryable: true,
    runtimeFailure: {
      conflictReport: {
        operationId: op.operationId,
        stage: 'verify-takeover',
        retryable: true,
        choices: [{ pluginName: 'test' }],
      },
    },
  })
  expect(active()).toMatchObject({
    status: 'needs_repair',
    kind: 'online_plugin_batch',
    candidate: op.candidate,
    lock: op.lock,
    userDecisions: op.userDecisions,
  })
  expect(actions).not.toContain('swap')
  const preview = boundary.input.getMockImplementation()!
  boundary.input.mockImplementation(async (source, request) => ({
    ...(await preview(source, request)),
    readyToSolve: false,
  }))
  for (const uninstalls of [['test'], []]) {
    const next = await service.run(version, version, vi.fn(), {
      operationId: op.operationId,
      uninstalls,
    })
    expect(next.runtimeFailure?.conflictReport).toMatchObject({
      outcome: 'unsolvable',
      confirmedUninstalls: uninstalls,
    })
    expect(boundary.input.mock.calls.at(-1)?.[1]).toMatchObject({
      operationKind: 'existing_install_repair',
      confirmedUninstalls: uninstalls,
    })
    expect(active().userDecisions.confirmedUninstalls).toEqual(uninstalls)
  }
  expect(actions).not.toContain('swap')
})

it.each(['verifying_boot', 'completed'] as const)(
  '放行失败从 %s 安全重试，已提交的候选不重复换入',
  async stage => {
    backend.activateAfterHandoff.mockRejectedValueOnce(new Error('timeout'))
    expect(await service.run(version, undefined, vi.fn())).toMatchObject({
      success: false,
      code: 'ACTIVATION_UNCONFIRMED',
      retryable: true,
    })
    const op = active()
    expect(op).toMatchObject({ stage: 'completed', activationPending: true })
    if (stage === 'verifying_boot') {
      op.stage = stage
      op.status = 'in_progress'
      delete op.activationPending
    }
    const resumeFrom = '2026-01-01T10:00:00Z'
    op.processHandoff.oldBackend = {
      pid: 123,
      startedAt: resumeFrom,
      exitReason: 'update_restart',
      timedResumeFrom: resumeFrom,
    }
    writeJson(file, op)
    current = { version, commit }
    writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
    boundary.query.mockImplementation(async (_, state) => {
      catalog(state)
      Object.assign(state, {
        yanksChecked: true,
        yanksStatus: 'ok',
        packages: [{ packageName: 'auto-mas-test', version: '2.0' }],
      })
    })
    actions = []
    const good = readJson<Record<string, unknown>>(config)!
    writeJson(config, {
      ...good,
      initializedEnvironment: {
        ...(good.initializedEnvironment as object),
        environmentDigest: digest(['tamper']),
      },
    })
    await expect(service.run(version, version, vi.fn())).rejects.toThrow(/环境摘要|待放行环境/)
    expect(actions).not.toContain('boot')
    writeJson(config, good)
    expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
    expect(actions).not.toContain('swap')
    expect(actions).not.toContain('recover')
    expect(backend.startForHandoff).toHaveBeenLastCalledWith(
      expect.objectContaining({
        AUTO_MAS_OPERATION_ID: op.operationId,
        AUTO_MAS_START_REASON: 'update_restart',
        AUTO_MAS_TIMED_RESUME_FROM: resumeFrom,
      }),
      true,
      expect.anything()
    )
    expect(
      readJson<StartupOperation>(join(dirname(file), 'history', op.operationId + '.json'))
        ?.activationPending
    ).toBeUndefined()
  }
)

it('同版新增补装先确认再记账，后续暖启动不重复安装', async () => {
  current = { version, commit }
  writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
  writeJson(config, {
    initializedVersion: version,
    initializedEnvironment: {
      appVersion: version,
      sourceCommit: commit,
      sdkVersion: sdk,
      environmentDigest,
      installedPluginsDigest: digest([]),
      catalogDigest: catalogHash,
      appliedNode: ['old'],
      excludedVersions: {},
    },
  })
  boundary.query.mockImplementation(async (_, state, options) => {
    if (options.catalogTarget) {
      catalog(state)
      state.catalog!.currentNode = ['old', 'new']
    }
    Object.assign(state, {
      yanksChecked: true,
      yanksStatus: 'ok',
      packages: [{ packageName: 'auto-mas-test', version: '2.0' }],
    })
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(boundary.input.mock.calls[0][1].catalog.migrations).toEqual({ [version]: ['new'] })
  expect(readJson(config)).toMatchObject({
    initializedEnvironment: { appliedNode: ['old', 'new'] },
  })
  actions = []
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(actions).not.toContain('solve')
})

it.each(['version', 'registry'])(
  '有历史安装依据 %s 但缺少源码和环境时保留数据并提示恢复',
  async evidence => {
    rmSync(join(root, 'repo'), { recursive: true })
    if (evidence === 'registry') writeFileSync(path('config/plugin_registry.yaml'), 'plugins: []')
    else writeJson(config, { initializedVersion: origin })
    await expect(service.run(version, undefined, vi.fn())).rejects.toThrow('从备份恢复原安装目录')
    expect(actions).not.toContain('swap')
    expect(actions).not.toContain('solve')
  }
)

it('只保留用户数据且从未成功初始化时按预置重建，停稳备份先于换入', async () => {
  rmSync(join(root, 'repo'), { recursive: true })
  writeFileSync(path('data/retained'), 'user')
  expect(await service.run(version, undefined, vi.fn())).toMatchObject({ success: true })
  expect(actions).not.toContain('baseline-digest')
  expect(actions.indexOf('backup-quiescent')).toBeGreaterThan(-1)
  expect(actions.indexOf('swap')).toBeGreaterThan(actions.indexOf('backup-quiescent'))
  expect(readFileSync(path('data/retained'), 'utf8')).toBe('user')
})

it('接管后查询失败仍显示自动启动失败，重试不再显示', async () => {
  const op = await pendingUpgrade()
  writeJson(path('.auto-mas-install-' + op.operationId + '.json'), {
    operationId: op.operationId,
    stage: 'launch',
    success: false,
  })
  boundary.query.mockResolvedValueOnce({ code: 'YANK_QUERY_INCOMPLETE', message: '撤包未查清' })
  expect(await service.run(version, origin, vi.fn())).toMatchObject({
    success: false,
    installLaunchFailed: true,
  })
  const next = await service.run(version, origin, vi.fn())
  expect(next.success).toBe(true)
  expect(next.installLaunchFailed).toBeUndefined()
})
it.each(['missing', 'matching', 'different', 'migration_failed'])(
  '丢失环境，源码为 %s 时按原登记核对后重建',
  async source => {
    if (source === 'missing' || source === 'migration_failed')
      rmSync(join(root, 'repo'), { recursive: true })
    if (source === 'matching') current = { version, commit }
    writeJson(config, { initializedVersion: origin })
    writeJson(path('config/plugin_registry.yaml'), {
      order: [{ uid: 'one', type: 'PluginRecord' }],
      data: {
        one: {
          info: {
            plugin_name: 'test',
            package_name: 'auto_mas_test',
            version: '1.0',
            source: 'installed',
            enabled: false,
          },
        },
      },
    })
    if (source === 'migration_failed') {
      dataRestored = true
      backend.startForHandoff.mockResolvedValueOnce({
        success: false,
        businessFailure: {
          stage: 'config_migration',
          code: 'BUSINESS_MIGRATION_FAILED',
          message: '迁移失败',
        },
      })
      expect(await service.run(version, origin, vi.fn())).toMatchObject({
        success: false,
        runtimeFailure: {
          conflictReport: { recovery: 'retained_new_sdk_restored_data', dataRestored: true },
        },
      })
      const op = active()
      expect(op.backup.backupId).toBe(op.operationId)
      expect(op.preservedPrevious).toBeNull()
      expect(op.status).toBe('needs_repair')
      expect(readJson(config)).toEqual({ initializedVersion: origin })
      expect(backend.startForHandoff).toHaveBeenCalledOnce()
      current = { version, commit }
      dataRestored = false
      writeJson(path('repo/res/runtime-capabilities.json'), caps)
      writeFileSync(path('runtime/environment/venv/auto-mas-managed-plugins.marker'), '')
      expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
      expect(actions.filter(action => action === 'recover')).toHaveLength(1)
      expect(readJson(config)).toMatchObject({ initializedVersion: version })
      return
    }
    if (source === 'different') {
      expect(await service.run(version, origin, vi.fn())).toMatchObject({
        success: false,
        error: expect.stringContaining('从备份恢复'),
      })
      expect(actions).not.toContain('swap')
      expect(actions).not.toContain('solve')
      return
    }
    expect(await service.run(version, origin, vi.fn())).toMatchObject({ success: true })
    expect(actions.includes('workspace stage')).toBe(source === 'missing')
    expect(boundary.input.mock.calls[0][0].retained).toMatchObject([
      { pluginName: 'test', version: '1.0' },
    ])
    expect(boundary.input.mock.calls[0][1].includePresets).toBe(false)
    expect(boundary.query.mock.calls[0][2].catalogTarget.originAppVersion).toBe(origin)
    expect(actions.indexOf('backup-quiescent')).toBeGreaterThan(-1)
    expect(actions.indexOf('swap')).toBeGreaterThan(actions.indexOf('backup-quiescent'))
  }
)
it('热更迁移和回滚相继失败仍保留两段诊断，并跳过失败提交', async () => {
  const base = boundary.create.getMockImplementation()!
  boundary.create.mockImplementation(options => ({
    ...base(options),
    operation: async (action: string, id: string) => {
      if (action === 'recover')
        return {
          ...result(id, { code: 'RESTORE_FAILED', retryable: true }),
          success: false,
          exitCode: 1,
        }
      return operation(action, id)
    },
  }))
  current = { version, commit: oldCommit }
  const op = newOperation(version, version, release, false, {})
  op.kind = 'same_sdk_hot_update'
  op.target.originAppVersion = version
  op.baseline.sdkVersion = sdk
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
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: false,
    runtimeFailure: {
      conflictReport: {
        initialFailure: { stage: 'config_migration', code: 'BUSINESS_MIGRATION_FAILED' },
        stage: 'recover',
        code: 'RESTORE_FAILED',
      },
    },
  })
  expect(readJson(join(dirname(file), 'skipped-commits.json'))).toEqual([commit])
})

it('在线交接中断后先确认原后端退出，保留相同批次和锁直至重试通过', async () => {
  const op = await pendingOnline()
  operation.mockResolvedValueOnce({
    ...result(op.operationId, { code: 'BACKEND_STILL_RUNNING', retryable: true }),
    success: false,
    exitCode: 1,
  })
  expect(await service.run(version, version, vi.fn())).toMatchObject({
    success: false,
    code: 'BACKEND_STILL_RUNNING',
  })
  expect(active()).toMatchObject({
    operationId: op.operationId,
    lock: op.lock,
    candidate: op.candidate,
    status: 'needs_repair',
  })
  expect(actions).not.toContain('verify')
  expect(actions).not.toContain('swap')
  expect(await service.run(version, version, vi.fn())).toMatchObject({ success: true })
  expect(lastId).toBe(op.operationId)
  expect(actions.indexOf('verify-takeover')).toBeGreaterThanOrEqual(0)
  expect(actions.indexOf('verify-takeover')).toBeLessThan(actions.indexOf('verify'))
  expect(actions.indexOf('verify')).toBeLessThan(actions.indexOf('swap'))
})

it.each(['prepared', 'started', 'damaged', 'absent'])(
  '生命周期中断仅按同批独立回执接管 %s',
  async kind => {
    const op = await pendingOnline()
    op.backup = { executor: 'python_online', lifecycle: true }
    const item = {
      name: 'test',
      uid: 'u',
      action: 'reload' as const,
      version: '1.0',
      mounted: true,
      cleanup: [],
    }
    const id = op.operationId
    const identity = { operationId: id, digest: digest(['planned']) }
    op.pluginBatch = {
      selection: { installs: [], uninstalls: [] },
      lifecycle: {
        ...identity,
        instanceId: 'old',
        lock: op.lock!.sha256,
        targets: { 'auto-mas-test': '2.0' },
        enabled: { test: true },
        items: [item],
      },
    }
    writeJson(file, op)
    const receipt = join(dirname(file), id, 'lifecycle.json')
    if (kind === 'prepared') writeJson(receipt, { ...identity, phase: 'prepared' })
    if (kind === 'started')
      writeJson(receipt, {
        ...identity,
        success: false,
        items: [{ name: 'test', action: 'reload', status: 'started' }],
      })
    if (kind === 'damaged')
      writeJson(receipt, { ...identity, phase: 'prepared', postDigest: digest(['bad']) })
    dataRestored = kind === 'started'
    const outcome = service.run(version, version, vi.fn())
    if (kind === 'damaged' || kind === 'absent') {
      await expect(outcome).rejects.toThrow(/生命周期|拆卸进度/)
      expect(active()).toMatchObject({
        operationId: id,
        status: 'needs_repair',
        failureEvidence: { code: 'LIFECYCLE_RECEIPT_INVALID' },
      })
      expect(actions).not.toContain('boot')
      expect(actions).not.toContain('recover')
    } else {
      expect(await outcome).toMatchObject({ success: true })
      expect(actions.includes('recover')).toBe(kind === 'started')
      const archived = readJson<StartupOperation>(join(dirname(file), 'history', id + '.json'))
      expect(archived?.status).toBe(kind === 'started' ? 'rolled_back' : 'cancelled')
      backend.getStatus.mockReturnValue({ isRunning: true })
      const reopened = new PluginBatchService(
        () => ({ mode: 'managed', appRoot: root, dataRoot: root, runtimePath: 'runtime.exe' }),
        () => backend as never,
        () => version,
        vi.fn()
      )
      expect(reopened.status()).toMatchObject({
        operationId: id,
        phase: kind === 'started' ? 'rolled_back' : 'failed',
      })
    }
  }
)

it.each(['retain', 'cascade', 'unauthorized', 'missing'] as const)(
  '联动求解 %s 从显式根出发，排除缺包，只有冲突和授权同时成立才可增加卸载',
  async mode => {
    current = { version, commit }
    const launch = {
      mode: 'managed',
      appRoot: root,
      dataRoot: root,
      runtimePath: 'runtime.exe',
    } as const
    const op = newOperation(version, version, undefined, false, {})
    op.kind = 'online_plugin_batch'
    op.target.platform = identity.platform
    op.userDecisions.confirmedUninstalls = ['parent']
    op.userDecisions.explicitUninstalls = ['parent']
    op.userDecisions.allowedCascade = mode === 'unauthorized' ? [] : ['test']
    const missing = mode === 'missing'
    if (missing)
      writeJson(path('config/plugin_registry.yaml'), {
        order: [{ uid: 'offline', type: 'PluginRecord' }],
        data: {
          offline: {
            info: {
              plugin_name: 'offline',
              source: 'installed',
              package_name: 'offline-pkg',
              version: '1',
              enabled: true,
              code_drift: 'package_removed',
            },
          },
        },
      })
    const input = boundary.input.getMockImplementation()!
    boundary.input.mockImplementation(async (source, request) => {
      const v = await input(source, request)
      const removing = request.confirmedUninstalls.includes('test')
      const common = {
        installedVersion: '1.0',
        requiresDist: [],
        dependents: [],
        affectedData: { scripts: 0, plans: 0, games: 0 },
      }
      v.plugins = [
        {
          ...common,
          pluginName: 'parent',
          packageName: 'parent-pkg',
          displayName: 'Parent',
          dependents: ['test'],
          action: 'uninstall',
        },
        {
          ...common,
          pluginName: 'test',
          packageName: 'auto-mas-test',
          displayName: 'Child',
          requiresDist: ['parent-pkg'],
          action: removing ? 'uninstall' : 'keep',
        },
      ]
      v.solverInput.requirements = removing ? ['host-lib'] : ['auto-mas-test>=1']
      return v
    })
    const client = boundary.create(launch)
    const solve = client.solveCandidate
    const exclusions: string[][] = []
    client.solveCandidate = async (args: Parameters<typeof solve>[0]) => {
      const excluded = args.solverInput.excludedPackages
      exclusions.push(excluded)
      if (mode !== 'retain' && exclusions.length === 1)
        return {
          conflictReport: {
            outcome: 'unsolvable',
            code: 'DEPENDENCY_UNSOLVABLE',
            stage: 'candidate.solve',
            retryable: false,
            message: 'no solution',
            conflicts: [
              { packageName: missing ? 'offline-pkg' : 'parent-pkg', dependents: ['Child'] },
              { packageName: 'auto-mas-test', dependents: [] },
            ],
          },
        }
      if (excluded.includes('auto-mas-test')) wheels = [{ package: 'host-lib', version: '1.0' }]
      return solve(args)
    }
    const confirm = vi.fn(async () => true)
    const signal = new AbortController().signal
    const run = planCandidate(launch, client, op, undefined, undefined, signal, vi.fn(), confirm, {
      baseUrl: 'http://127.0.0.1:8240',
      requestedInstalls: [],
      revalidate: vi.fn(),
    })
    if (missing || mode === 'unauthorized') {
      await expect(run).rejects.toMatchObject({
        code: missing ? 'MISSING_PLUGIN_REQUIRED' : 'DEPENDENCY_UNSOLVABLE',
        ...(missing && { message: expect.stringContaining('Child → offline') }),
      })
      expect(confirm).not.toHaveBeenCalled()
      expect(exclusions).toEqual([missing ? ['offline-pkg', 'parent-pkg'] : ['parent-pkg']])
    } else {
      await run
      const cascade = mode === 'cascade'
      expect(exclusions).toEqual(
        cascade ? [['parent-pkg'], ['auto-mas-test', 'parent-pkg']] : [['parent-pkg']]
      )
      expect(confirm).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({
          changes: expect.objectContaining({
            explicitUninstalls: ['parent'],
            uninstalls: cascade ? ['parent', 'test'] : ['parent'],
            ...(!cascade && {
              resolved: expect.arrayContaining([
                expect.objectContaining({ packageName: 'auto-mas-test', version: '2.0' }),
              ]),
            }),
          }),
        }),
        signal
      )
    }
  }
)
