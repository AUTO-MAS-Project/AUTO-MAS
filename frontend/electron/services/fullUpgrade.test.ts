import AdmZip from 'adm-zip'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, writeFile, rm } from 'node:fs/promises'
import { EventEmitter } from 'node:events'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { AppUpdateService } from './appUpdateService'
import { FullUpgrade } from './fullUpgrade'
import { PluginPreviewService } from './pluginPreviewService'

const mocks = vi.hoisted(() => ({
  fetch: vi.fn(),
  solve: vi.fn(),
  input: vi.fn(),
  metadata: vi.fn(),
  tasks: vi.fn(),
  digest: vi.fn(),
  control: vi.fn(),
  prepare: vi.fn(),
  verify: vi.fn(),
  settle: vi.fn(),
  download: vi.fn(),
  close: vi.fn(),
  stop: vi.fn(),
  release: vi.fn(),
  restart: vi.fn(),
  idle: vi.fn(),
  spawn: vi.fn(),
  quit: vi.fn(),
  leaseEnd: vi.fn(),
  missingLease: vi.fn(),
}))
vi.mock('node:child_process', async original => ({
  ...(await original<typeof import('node:child_process')>()),
  spawn: mocks.spawn,
}))
vi.mock('electron', () => ({ session: { fromPartition: () => ({ fetch: mocks.fetch }) } }))
vi.mock('./updateStaging', () => ({
  currentUpdateOwner: async (pid = process.pid) => ({
    pid,
    startedAt: '2026-12-12T00:00:00Z',
    executable: process.execPath,
  }),
  ensureInstallerIdle: mocks.idle,
  UpdateMaterial: {
    create: async () => ({ directory: root, dispose: async () => {}, setPhase: async () => {} }),
  },
}))
vi.mock('./backendDownloadService', async original => ({
  ...(await original<typeof import('./backendDownloadService')>()),
  downloadAndCopy: mocks.download,
}))
vi.mock('./logger', () => ({ getLogger: () => ({ warn: vi.fn(), info: vi.fn() }) }))
vi.mock('./runtime/solverInputPreview', async original => ({
  ...(await original<typeof import('./runtime/solverInputPreview')>()),
  readHotUpdateBaseline: async () => ({
    sdkVersion: '5.9.0',
    installedPluginsDigest: 'sha256:' + '3'.repeat(64),
  }),
}))
vi.mock('./runtime', async original => ({
  ...(await original<typeof import('./runtime')>()),
  readSolverInputPreview: mocks.input,
  readReleaseMetadata: mocks.metadata,
  createRuntimeClient: ({ appRoot }: { appRoot: string }) => ({
    appRoot,
    solveCandidate: mocks.solve,
    withOperationLease: mocks.missingLease()
      ? undefined
      : async (work: (check: () => void) => Promise<void>) => {
          try {
            await work(() => {})
          } finally {
            mocks.leaseEnd()
          }
        },
    operation: mocks.settle,
    prepareCandidate: mocks.prepare,
    verifyCandidate: mocks.verify,
    stop: async () => {},
    run: async (args: string[]) =>
      args[1] === 'stage'
        ? stage(args)
        : {
            success: true,
            hello: { capabilities: ['candidate.solve.v1', 'operation.coordinator.v1'] },
            result: { details: { commit: '1'.repeat(40), healthy: true, version: 'v5.9.0' } },
          },
    baselineDigest: mocks.digest,
  }),
}))

function stage(args: string[]) {
  const id = args.at(-1)
  return {
    success: true,
    protocolErrors: [],
    hello: { operationId: id },
    result: {
      operationId: id,
      details: {
        stagedSourceDir: `runtime/candidates/${id}/repo`,
        version: args[3],
        commit: args[5],
      },
    },
  }
}
const commit = 'a'.repeat(40)
const version = 'v5.10.0-beta.2'
const lock = 'version = 1\r\n'
const hash = createHash('sha256').update(lock).digest('hex')
let root: string
let app: AppUpdateService
let flow: FullUpgrade
let previewService: PluginPreviewService
const plugin = {
  pluginName: 'old',
  packageName: 'old-adapter',
  displayName: '旧插件',
  installedVersion: '1.0',
  affectedData: { scripts: 1, games: 0, plans: 2 },
  dependents: [],
  requiresDist: [],
}
const drain = {
  instanceId: 'backend-1',
  active: false,
  stoppingAll: false,
  creatingCount: 0,
  runningCount: 2,
  finishingCount: 1,
  activeTriggerCount: 0,
  activeCommunitySignCount: 0,
}
beforeEach(async () => {
  vi.resetAllMocks()
  root = await mkdtemp(join(tmpdir(), 'mas-t13-'))
  mocks.digest.mockResolvedValue({
    success: true,
    result: { details: { environmentDigest: 'sha256:' + '2'.repeat(64) } },
  })
  mocks.fetch.mockImplementation(async (url: string) => {
    if (url.includes('/commits/')) return Response.json({ sha: commit })
    if (url.includes('/releases/tags/'))
      return Response.json({
        tag_name: version,
        assets: [{ name: 'AUTO-MAS-Setup-' + version + '-x64.zip', digest: archiveHash }],
      })
    expect(url).toContain(commit)
    if (url.endsWith('plugins/auto_mas_core/pyproject.toml'))
      return new Response('[project]\nname="auto_mas_core"\nversion="5.10.0b2.dev3"')
    if (url.endsWith('.python-version')) return new Response('3.12.13')
    if (url.endsWith('uv.lock')) return new Response('version=1')
    if (url.endsWith('version-plugins.json')) return Response.json({ schemaVersion: 1 })
    return new Response('[project]\nversion="5.10.0b2"\ndependencies=["tomli"]')
  })
  vi.stubGlobal(
    'fetch',
    mocks.tasks.mockImplementation(async (url: URL, init?: RequestInit) => {
      expect(new URL(url).pathname).toBe('/api/core/change-drain')
      expect(init?.method ?? 'GET').toBe('GET')
      return Response.json(drain)
    })
  )
  mocks.metadata.mockImplementation(async (_source, state) => {
    state.catalog = { status: 'ok' }
  })
  mocks.input.mockImplementation(async (_source, request) => ({
    status: 'ok',
    readyToSolve: true,
    uninstallConflicts: [],
    baselineSdkVersion: '5.9.0',
    plugins: [
      plugin,
      { ...plugin, pluginName: 'new', packageName: 'new-adapter', installedVersion: null },
    ],
    solverInput: {
      schemaVersion: 1,
      operationId: request.operationId,
      target: request.target,
      requirements: request.confirmedUninstalls.includes('old')
        ? ['new-adapter']
        : ['new-adapter', 'old-adapter'],
      hostDependencies: [],
      sdkPinnedPackages: ['new-adapter'],
    },
  }))
  mocks.solve.mockImplementation(async ({ operationId, solverInput }) => {
    const dir = join(root, 'runtime-state', 'operations', operationId)
    await writeFile(join(dir, 'native.uv.lock'), lock)
    await writeFile(join(dir, 'solver-input.json'), JSON.stringify(solverInput))
    return {
      success: true,
      protocolErrors: [],
      hello: { operationId: '01M1F936H536YEB3RQ199EYK09' },
      result: {
        operationId: '01M1F936H536YEB3RQ199EYK09',
        details: {
          operationId,
          lockSha256: hash,
          lockSizeBytes: Buffer.byteLength(lock),
          uvVersion: '0.12.3',
          wheels: [
            { package: 'New_Adapter', version: '2.0' },
            ...(solverInput.requirements.includes('old-adapter')
              ? [{ package: 'old-adapter', version: '1.0' }]
              : []),
          ],
        },
      },
    }
  })
  const url = () => 'http://127.0.0.1:1'
  previewService = new PluginPreviewService(
    () => ({ mode: 'managed', appRoot: root, dataRoot: root, runtimePath: 'runtime' }),
    url
  )
  flow = new FullUpgrade(
    previewService,
    url,
    () => ({ version: '5.9.0', initializedVersion: 'v5.9.0' }),
    () => ({
      requestHandoffControl: mocks.control,
      reserveUpgradeShutdown: () => ({
        pid: 9001,
        closed: Promise.resolve(),
        close: mocks.close,
        stop: mocks.stop,
        release: mocks.release,
      }),
      startBackend: mocks.restart,
      getRuntimeApiEndpoints: () => ({ local: url(), websocket: 'ws://127.0.0.1:1' }),
    }),
    mocks.quit
  )
  app = new AppUpdateService(root, url, vi.fn(), undefined, flow)
})
afterEach(async () => {
  await app.cancel()
  vi.unstubAllGlobals()
  await rm(root, { recursive: true, force: true })
})

const start = (v = version) => flow.open(v, {}, new AbortController().signal)
it.each(['v5.9.0', 'v5.9.0-beta.10'])('主进程拒绝同版或降级 %s', async v => {
  await expect(start(v)).rejects.toThrow('高于')
  expect(mocks.fetch).not.toHaveBeenCalled()
})

it('升级预检固定真实 Core、补装项、任务和原生锁，确认只记用户选择', async () => {
  const { review } = await start()
  expect(mocks.input.mock.calls[0][1].catalog).toEqual({ status: 'ok' })
  expect(mocks.solve.mock.calls[0][0].solverInput.baseline).toMatchObject({
    appVersion: 'v5.9.0',
    sdkVersion: '5.9.0',
  })
  expect(review).toMatchObject({
    originAppVersion: 'v5.9.0',
    appVersion: version,
    sdkVersion: '5.10.0b2.dev3',
    tasks: { runningCount: 2, finishingCount: 1 },
    changes: [{ packageName: 'new-adapter', version: '2.0', installedVersion: null }],
  })
  const { operationId, revision } = review!
  const path = join(root, 'runtime-state', 'operations', operationId, 'native.uv.lock')
  expect(await readFile(path, 'utf8')).toBe(lock)
  await flow.confirm({ operationId, revision, policy: 'wait' })
  expect(mocks.solve).toHaveBeenCalledOnce()
  await expect(flow.confirm({ operationId, revision, policy: 'stop' })).rejects.toThrow()
  await flow.cancel()
  await expect(readFile(path)).rejects.toMatchObject({ code: 'ENOENT' })
})

const settings = { currentVersion: 'v1.0.0', settings: {} }

it('拒绝其他升级操作的求解结果', async () => {
  mocks.solve.mockResolvedValueOnce({
    success: true,
    protocolErrors: [],
    hello: { operationId: 'session' },
    result: {
      operationId: 'session',
      details: { operationId: 'another', lockSha256: hash, wheels: [] },
    },
  })
  await expect(start()).rejects.toThrow('不匹配')
})

it('同一份带协议错误的成功回执仅阻断整包交接，原只读预检仍可展示结果', async () => {
  const solve = mocks.solve.getMockImplementation()!
  mocks.solve.mockImplementation(async input => {
    const response = await solve(input)
    response.result.message = '协议错误'
    return { ...response, protocolErrors: [new Error('坏行')] }
  })
  mocks.missingLease.mockReturnValueOnce(true)
  await expect(
    previewService.openUpgrade({
      appVersion: version,
      originAppVersion: 'v5.9.0',
      sdkVersion: '5.10.0b2',
      pythonVersion: '3.12.13',
      pyprojectToml: '',
      uvLock: lock,
    })
  ).resolves.toHaveProperty('changes')
  await app.start(version, settings)
  expect(app.snapshot).toMatchObject({ status: 'failed', message: '协议错误' })
  expect(mocks.solve).toHaveBeenCalledTimes(2)
  expect(mocks.download).not.toHaveBeenCalled()
})

it('同版不会给出无效的重试入口', async () => {
  await app.start('v5.9.0', settings)
  expect(app.snapshot).toMatchObject({
    status: 'failed',
    conflictReport: { outcome: 'failed', retryable: false },
  })
  expect(mocks.fetch).not.toHaveBeenCalled()
})

it('宿主缺少交接能力时，预检拒绝继续，不求解、不下载、不关停', async () => {
  mocks.missingLease.mockReturnValueOnce(true)
  await app.start(version, settings)
  expect(app.snapshot).toMatchObject({ status: 'failed', conflictReport: { retryable: false } })
  for (const action of [mocks.solve, mocks.control, mocks.download, mocks.close, mocks.spawn])
    expect(action).not.toHaveBeenCalled()
})

it('重算复用操作号，旧确认和重复确认失效，取消不留可安装材料', async () => {
  setupPreparation()
  await app.start(version, settings)
  const { operationId, revision } = app.snapshot.review!
  expect(app.snapshot.status).toBe('awaiting_confirmation')
  const next = await app.recalculate(operationId, ['old'])
  expect(next.review).toMatchObject({
    operationId,
    originAppVersion: 'v5.9.0',
    changes: [
      { packageName: 'old-adapter', version: null },
      { packageName: 'new-adapter', version: '2.0' },
    ],
  })
  expect(next.review!.revision).not.toBe(revision)
  await expect(app.confirm({ operationId, revision, policy: 'stop' })).rejects.toThrow('失效')
  const decision = { operationId, revision: next.review!.revision, policy: 'stop' as const }
  const result = await app.confirm(decision)
  expect(result).toMatchObject({ status: 'confirmed', review: { policy: 'stop' } })
  expect(mocks.solve).toHaveBeenCalledTimes(2)
  await expect(app.confirm(decision)).rejects.toThrow('失效')
  await app.cancelPreview(operationId)
  expect(app.snapshot.status).toBe('cancelled')
  expect(app.snapshot.review).toBeUndefined()
})

it.each(['锁文件', '已装插件', '环境摘要', '后端实例', '在途任务'] as const)(
  '%s 发生变化后禁止沿用旧确认',
  async kind => {
    await app.start(version, settings)
    const { operationId, revision } = app.snapshot.review!
    const path = join(root, 'runtime-state', 'operations', operationId, 'native.uv.lock')
    if (kind === '锁文件') await writeFile(path, 'changed')
    if (kind === '已装插件') mocks.input.mockResolvedValueOnce({ status: 'ok', plugins: [] })
    if (kind === '环境摘要')
      mocks.digest.mockResolvedValueOnce({
        success: true,
        result: { details: { environmentDigest: 'sha256:' + '3'.repeat(64) } },
      })
    if (kind === '后端实例')
      mocks.tasks.mockResolvedValueOnce(Response.json({ ...drain, instanceId: 'backend-2' }))
    if (kind === '在途任务')
      mocks.tasks.mockResolvedValueOnce(Response.json({ ...drain, runningCount: 3 }))
    const result = await app.confirm({ operationId, revision, policy: 'stop' })
    expect(result.status).toBe('failed')
    expect(result.review).toBeUndefined()
    await expect(readFile(path)).rejects.toMatchObject({ code: 'ENOENT' })
  }
)

it('整包预检缺少已装 SDK 时阻止求解，重试后使用原操作号', async () => {
  const read = mocks.input.getMockImplementation()!
  mocks.input.mockImplementationOnce(async (...args) => ({
    ...(await read(...args)),
    baselineSdkVersion: null,
  }))
  await app.start(version, settings)
  expect(app.snapshot.conflictReport).toMatchObject({
    code: 'BASELINE_SDK_UNAVAILABLE',
    outcome: 'query_incomplete',
    retryable: true,
  })
  expect(mocks.solve).not.toHaveBeenCalled()
  const { operationId } = app.snapshot.conflictPreview!
  await expect(app.recalculate(operationId)).resolves.toMatchObject({ review: { operationId } })
})

it('整包冲突重算保留上次卸载选择，显式传入空列表才清除', async () => {
  mocks.solve.mockResolvedValue({
    conflictReport: { outcome: 'query_incomplete', retryable: true, conflicts: [] },
  })
  await app.start(version, settings)
  const { operationId } = app.snapshot.conflictPreview!
  for (const selection of [['old'], []]) {
    await app.recalculate(operationId, selection)
    await app.recalculate(operationId)
    expect(mocks.input.mock.lastCall?.[1].confirmedUninstalls).toEqual(selection)
  }
})

it('无解后只允许选择已装插件，调整后回到待确认', async () => {
  mocks.solve.mockResolvedValueOnce({
    conflictReport: { outcome: 'unsolvable', retryable: false, conflicts: [], message: '插件冲突' },
  })
  await app.start(version, settings)
  expect(app.snapshot).toMatchObject({
    status: 'failed',
    conflictReport: { outcome: 'unsolvable' },
  })
  const { operationId, choices } = app.snapshot.conflictPreview!
  expect(choices.map(c => c.pluginName)).toEqual(['old'])
  const result = await app.recalculate(operationId, ['old'])
  expect(mocks.input.mock.lastCall?.[1].confirmedUninstalls).toEqual(['old'])
  expect(result).toMatchObject({ status: 'awaiting_confirmation', review: { operationId } })
  expect(mocks.download).not.toHaveBeenCalled()
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('候选版本被撤回时保留排除项，要求重算', async () => {
  mocks.metadata
    .mockImplementationOnce(async (_source, state) => {
      state.catalog = { status: 'ok' }
    })
    .mockImplementationOnce(async (_source, state, options) => {
      expect(options.requestedInstalls).toEqual([{ packageName: 'new-adapter', version: '2.0' }])
      state.excludedVersions['new-adapter'] = ['2.0']
    })
  await app.start(version, settings)
  expect(app.snapshot).toMatchObject({
    status: 'failed',
    conflictReport: { code: 'CANDIDATE_YANKED', retryable: true },
  })
  await app.recalculate(app.snapshot.conflictPreview!.operationId)
  expect(mocks.input.mock.lastCall?.[1].excludedVersions).toEqual({ 'new-adapter': ['2.0'] })
  expect(app.snapshot.review).toBeUndefined()
})

it.each(['首次预检', '重算'])('取消%s会中断求解输入读取，迟到结果不再打开确认', async stage => {
  if (stage === '重算') await app.start(version, settings)
  const { promise: ready, resolve: entered } = Promise.withResolvers<void>()
  mocks.input.mockImplementationOnce(
    (_source, _input, signal: AbortSignal) =>
      new Promise((_resolve, reject) => {
        entered()
        signal.addEventListener('abort', () => reject(signal.reason), { once: true })
      })
  )
  const pending =
    stage === '重算'
      ? app.recalculate(app.snapshot.review!.operationId, [])
      : app.start(version, settings)
  await ready
  await app.cancel()
  await pending
  expect(app.snapshot.status).toBe('cancelled')
  expect(app.snapshot.review).toBeUndefined()
  expect(mocks.solve).toHaveBeenCalledTimes(stage === '重算' ? 1 : 0)
  expect(mocks.download).not.toHaveBeenCalled()
})

function fixture() {
  const zip = new AdmZip()
  zip.addFile(
    'release.json',
    Buffer.from(
      JSON.stringify({
        schemaVersion: 1,
        appVersion: version,
        platform: 'win32-x64',
        sdkVersion: '5.10.0b2.dev3',
        sourceCommit: commit,
        pythonVersion: '3.12.13',
      })
    )
  )
  zip.addFile('AUTO-MAS-Setup.exe', Buffer.from('installer fixture'))
  return zip.toBuffer()
}
const archive = fixture()
const archiveHash = 'sha256:' + createHash('sha256').update(archive).digest('hex')
const candidateDigest = 'sha256:' + '1'.repeat(64)
const ops = () => join(root, 'runtime-state', 'operations')
function setupPreparation(drained = true) {
  const gate = {
    ...drain,
    runningCount: drained ? 0 : 2,
    finishingCount: 0,
    ownerId: null as string | null,
    policy: 'wait',
    isDrained: drained,
    timedResumeFrom: '2026-12-13T00:00:00Z',
  }
  mocks.tasks.mockImplementation(async () => Response.json(gate))
  mocks.close.mockImplementation(async () => Response.json({ code: 200 }))
  mocks.restart.mockImplementation(async () => {
    Object.assign(gate, { instanceId: 'backend-2', active: false, ownerId: null })
    return { success: true }
  })
  mocks.spawn.mockImplementation(() => {
    const child = Object.assign(new EventEmitter(), { unref: vi.fn() })
    queueMicrotask(() => child.emit('spawn'))
    return child
  })
  mocks.control.mockImplementation(async (endpoint, body) => {
    if (endpoint === 'change-drain/begin')
      Object.assign(gate, { active: true, ownerId: body.ownerId, policy: body.policy })
    else {
      expect(body.ownerId).toBe(gate.ownerId)
      if (endpoint === 'change-drain/stop')
        Object.assign(gate, { policy: 'stop', runningCount: 0, isDrained: true })
      else if (endpoint === 'change-drain/abort')
        Object.assign(gate, { active: false, ownerId: null })
      else throw new Error('unexpected endpoint')
    }
    return Response.json(gate)
  })
  mocks.download.mockImplementation(async (_url, _req, path) => {
    expect(gate.active).toBe(true)
    await writeFile(path, archive)
  })
  const receipt = ({ operationId }: { operationId: string }) => ({
    success: true,
    protocolErrors: [],
    hello: { operationId },
    result: {
      operationId,
      details: {
        operationId,
        candidateDigest,
        lockSha256: hash,
        lockSizeBytes: Buffer.byteLength(lock),
        venvDir: `runtime/candidates/${operationId}/venv`,
        stagedSourceDir: `runtime/candidates/${operationId}/repo`,
        verified: true,
        platform: 'win32-x64',
        pythonVersion: '3.12.13',
        sdkVersion: '5.10.0b2.dev3',
        targetSourceCommit: commit,
        wheels: [
          { package: 'new-adapter', version: '2.0' },
          { package: 'old-adapter', version: '1.0' },
        ],
      },
    },
  })
  mocks.prepare.mockImplementation(async input => {
    expect(gate.active).toBe(true)
    const dir = join(root, 'runtime', 'candidates', input.operationId)
    await mkdir(join(dir, 'venv'), { recursive: true })
    await mkdir(join(dir, 'repo'), { recursive: true })
    return receipt(input)
  })
  mocks.verify.mockImplementation(async input => receipt(input))
  mocks.settle.mockImplementation(async (_cmd, operationId) => ({
    success: true,
    protocolErrors: [],
    exitCode: 0,
    hello: { operationId, capabilities: ['operation.handoff.v1'] },
    result: { operationId, details: { cleanupPending: false } },
  }))
  return gate
}
async function begin(policy: 'stop' | 'wait' = 'wait') {
  await app.start(version, { ...settings, settings: { Source: 'GitHub' } }, 'fluxdown')
  const { operationId, revision } = app.snapshot.review!
  await app.confirm({ operationId, revision, policy })
  return operationId
}

it('三项并行，封口后才下载，收尾前保存同号候选；从等待改为停止后仍可取消', async () => {
  const gate = setupPreparation(false)
  const { promise, resolve } = Promise.withResolvers<void>()
  mocks.stop.mockReturnValueOnce(promise)
  const operationId = await begin()
  try {
    await vi.waitFor(
      () =>
        expect(app.snapshot.preparation).toMatchObject({
          download: 'verified',
          environmentReady: true,
          drained: false,
        }),
      { timeout: 3000 }
    )
    expect(mocks.control).toHaveBeenCalledWith('change-drain/begin', {
      ownerId: 'operation:' + operationId,
      policy: 'wait',
    })
    expect(mocks.download.mock.calls[0][1].downloader).toBe('fluxdown')
    expect(mocks.verify).toHaveBeenCalledWith({ operationId, expectedDigest: candidateDigest })
    expect(mocks.solve).toHaveBeenCalledOnce()
    app.stopTasks(operationId)
    await vi.waitFor(() => expect(mocks.stop).toHaveBeenCalledOnce(), { timeout: 3800 })
    expect(app.snapshot.preparation?.phase).toBe('closing')
    expect(mocks.spawn).not.toHaveBeenCalled()
    const record = JSON.parse(await readFile(join(ops(), 'active.json'), 'utf8'))
    expect(record).toMatchObject({
      operationId,
      stage: 'draining_and_preparing',
      status: 'in_progress',
      target: { originAppVersion: 'v5.9.0', targetSourceCommit: commit },
      lock: { sha256: hash },
      userDecisions: { inFlightTaskPolicy: 'stop' },
      candidate: {
        candidateDigest,
        installerSha256: 'sha256:' + createHash('sha256').update('installer fixture').digest('hex'),
      },
      processHandoff: { oldBackend: null },
      timedResumeFrom: gate.timedResumeFrom,
    })
    expect(await readFile(join(root, record.candidate.installerPath), 'utf8')).toBe(
      'installer fixture'
    )
    expect(gate.active).toBe(true)
  } finally {
    const cancelled = app.cancel()
    resolve()
    await cancelled
  }
  expect(mocks.spawn).not.toHaveBeenCalled()
  expect(mocks.restart).toHaveBeenCalledWith({
    startReason: 'update_restart',
    timedResumeFrom: gate.timedResumeFrom,
  })
  expect(gate.active).toBe(false)
  expect(app.snapshot.status).toBe('cancelled')
  await expect(readFile(join(ops(), 'active.json'))).rejects.toMatchObject({ code: 'ENOENT' })
  expect(
    JSON.parse(await readFile(join(ops(), 'history', operationId + '.json'), 'utf8')).status
  ).toBe('cancelled')
})

it.each(['下载', '包丢失', '摘要', '候选', '验证', '停止', '封口响应丢失'] as const)(
  '%s 失败只解除本轮封口',
  async kind => {
    const gate = setupPreparation()
    if (kind === '下载') mocks.download.mockRejectedValueOnce(new Error('failed'))
    if (kind === '包丢失') mocks.download.mockResolvedValueOnce(undefined)
    if (kind === '摘要')
      mocks.download.mockImplementationOnce(async (_url, _req, path) => writeFile(path, 'broken'))
    if (kind === '候选') mocks.prepare.mockRejectedValueOnce(new Error('failed'))
    if (kind === '验证')
      mocks.verify.mockResolvedValueOnce({
        success: true,
        protocolErrors: [],
        hello: {},
        result: { details: {} },
      })
    if (kind === '停止') Object.assign(gate, { stopError: 'failed' })
    if (kind === '封口响应丢失')
      mocks.control.mockImplementationOnce(async (_endpoint, body) => {
        Object.assign(gate, { active: true, ownerId: body.ownerId })
        throw new Error('timeout')
      })
    const operationId = await begin('stop')
    await vi.waitFor(() => expect(app.snapshot.status).toBe('failed'), { timeout: 3000 })
    expect(mocks.control).toHaveBeenLastCalledWith('change-drain/abort', {
      ownerId: 'operation:' + operationId,
    })
    expect(gate.active).toBe(false)
    if (kind === '封口响应丢失' || kind === '停止') expect(mocks.download).not.toHaveBeenCalled()
    expect(mocks.close).not.toHaveBeenCalled()
    expect(mocks.spawn).not.toHaveBeenCalled()
    expect(mocks.settle).toHaveBeenCalledOnce()
  }
)

it('已有操作时不覆盖记录或停止接单', async () => {
  const gate = setupPreparation()

  await app.start(version, settings)
  const { operationId, revision } = app.snapshot.review!
  const path = join(ops(), 'active.json')
  await writeFile(path, 'another')
  await app.confirm({ operationId, revision, policy: 'wait' })
  await vi.waitFor(() => expect(app.snapshot.status).toBe('failed'))
  expect(await readFile(path, 'utf8')).toBe('another')
  expect(mocks.control).not.toHaveBeenCalled()
  expect(gate.active).toBe(false)
})

it('取消遇到后端实例变化时保留现场，不解封其他实例', async () => {
  const gate = setupPreparation(false)
  await begin()
  await vi.waitFor(() => expect(mocks.prepare).toHaveBeenCalled())
  gate.instanceId = 'different'
  await app.cancel()
  expect(mocks.control).toHaveBeenCalledTimes(1)
  expect(app.snapshot.status).toBe('failed')
  expect(app.snapshot.message).toContain('恢复未完成')
  expect(JSON.parse(await readFile(join(ops(), 'active.json'), 'utf8')).stage).toBe(
    'draining_and_preparing'
  )
})

it.each(['success', 'settings', 'unconfirmed', 'release-offline', 'cancel'] as const)(
  '换源等待原下载释放，保留本次求解和封口（%s）',
  async outcome => {
    const gate = setupPreparation(false)
    const { downloadAndCopy } = await vi.importActual<typeof import('./backendDownloadService')>(
      './backendDownloadService'
    )
    mocks.download.mockImplementation(downloadAndCopy)
    const shared = join(root, 'shared.zip')
    await writeFile(shared, archive)
    const entered = Promise.withResolvers<void>()
    const releasing = Promise.withResolvers<void>()
    const release = Promise.withResolvers<void>()
    const requests: string[] = []
    let saves = 0
    mocks.tasks.mockImplementation(async (url: URL, options: RequestInit) => {
      if (url.pathname === '/api/core/change-drain') return Response.json(gate)
      const body = JSON.parse(options.body as string)
      if (url.pathname === '/api/setting/update') {
        saves++
        if (outcome === 'settings') return Response.json({ code: 500, message: 'settings failed' })
        expect(body.data.Update.Source).toBe('CNB')
        return Response.json({ code: 200 })
      }
      if (url.pathname === '/api/download/request') {
        requests.push(body.request.url)
        return Response.json({ code: 200, accepted: true })
      }
      if (url.pathname === '/api/download/query') {
        if (body.url.includes('github.com'))
          return new Promise<Response>((_resolve, reject) => {
            options.signal?.addEventListener('abort', () => reject(options.signal?.reason), {
              once: true,
            })
            entered.resolve()
          })
        return Response.json({ code: 200, data: { state: 'succeeded', path: shared } })
      }
      if (url.pathname === '/api/download/release') {
        if (body.url.includes('github.com')) {
          releasing.resolve()
          await release.promise
          if (outcome === 'unconfirmed')
            return Response.json({ code: 409, message: 'download_writer_unconfirmed' })
          if (outcome === 'release-offline') throw new TypeError('release disconnected')
        }
        return Response.json({ code: 200 })
      }
      throw new Error(`Unexpected endpoint: ${url.pathname}`)
    })
    await begin()
    try {
      await entered.promise
      await app.switchToCnb()
      await releasing.promise
      expect(requests).toHaveLength(1)
      expect(saves).toBe(0)
      const cancel = outcome === 'cancel' ? app.cancel() : undefined
      release.resolve()
      await cancel
      if (outcome === 'success') {
        await vi.waitFor(() => expect(app.snapshot.preparation?.download).toBe('verified'), {
          timeout: 3000,
        })
        expect(requests[1]).toContain('cnb.cool')
        expect(app.snapshot.source).toBe('CNB')
        expect(mocks.prepare).toHaveBeenCalledOnce()
        expect(mocks.control).toHaveBeenCalledOnce()
      } else {
        await vi.waitFor(() =>
          expect(app.snapshot.status).toBe(outcome === 'cancel' ? 'cancelled' : 'failed')
        )
        expect(requests).toHaveLength(1)
        expect(saves).toBe(outcome === 'settings' ? 1 : 0)
        if (outcome === 'unconfirmed' || outcome === 'release-offline')
          expect(app.snapshot.conflictReport?.retryable).toBe(false)
      }
      expect(mocks.solve).toHaveBeenCalledOnce()
    } finally {
      release.resolve()
      await app.cancel()
    }
    expect(gate.active).toBe(false)
  }
)

it('候选较慢时先显示已验包，任务收尾与验包不能替代候选验证', async () => {
  setupPreparation()
  const prepare = mocks.prepare.getMockImplementation()!
  const { promise: waiting, resolve: release } = Promise.withResolvers<void>()
  mocks.prepare.mockImplementationOnce(async input => {
    await waiting
    return prepare(input)
  })
  await begin()
  try {
    await vi.waitFor(() =>
      expect(app.snapshot.preparation).toMatchObject({
        download: 'verified',
        drained: true,
        phase: 'preparing',
        environmentReady: false,
      })
    )
    expect(mocks.close).not.toHaveBeenCalled()
    release()
    await vi.waitFor(() => expect(mocks.quit).toHaveBeenCalledOnce(), { timeout: 3000 })
  } finally {
    release()
    await app.cancel()
  }
  expect(mocks.spawn).toHaveBeenCalledOnce()
})

it('下载过程中退出会中断本次写入并等待恢复接单，无迟到的完成事件', async () => {
  const gate = setupPreparation()
  mocks.download.mockImplementationOnce(
    (_url, _req, _path, { signal }) =>
      new Promise((_res, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason), { once: true })
      })
  )
  await begin()
  await vi.waitFor(() => expect(app.snapshot.preparation?.environmentReady).toBe(true))
  expect(app.snapshot.preparation?.download).toBe('downloading')
  await app.shutdown(true)
  expect(app.snapshot.status).toBe('cancelled')
  expect(gate.active).toBe(false)
  expect(mocks.settle).toHaveBeenCalledOnce()
})

it('任务收尾后再次检查撤包，拒绝已撤回的候选版本', async () => {
  const gate = setupPreparation(false)
  await begin()
  await vi.waitFor(() => expect(app.snapshot.preparation?.environmentReady).toBe(true))
  mocks.metadata.mockImplementationOnce(async (_source, state) => {
    state.excludedVersions['new-adapter'] = ['2.0']
  })
  Object.assign(gate, { isDrained: true, runningCount: 0 })
  await vi.waitFor(() => expect(app.snapshot.message).toContain('已撤包'), { timeout: 3000 })
  expect(gate.active).toBe(false)
})

it('取消已开始的停止操作时，解除变更封口后仍需等 stop_all 收尾', async () => {
  const gate = setupPreparation(false)
  await begin('stop')
  await vi.waitFor(() => expect(gate.active).toBe(true))
  gate.stoppingAll = true
  const cancelled = app.cancel()
  await vi.waitFor(() => expect(gate.active).toBe(false))
  expect(app.snapshot.preparation?.phase).toBe('resuming')
  expect(mocks.settle).not.toHaveBeenCalled()
  gate.stoppingAll = false
  await cancelled
  expect(app.snapshot.status).toBe('cancelled')
  expect(mocks.settle).toHaveBeenCalledOnce()
})

it('abort 已执行但回执丢失时回读成功即可归档，不重复停止任务', async () => {
  const gate = setupPreparation(false)
  await begin('wait')
  await vi.waitFor(() => expect(gate.active).toBe(true))
  mocks.control.mockImplementationOnce(async () => {
    Object.assign(gate, { active: false, ownerId: null })
    throw new Error('missing response')
  })
  await app.cancel()
  expect(mocks.control).toHaveBeenCalledTimes(2)
  expect(app.snapshot.status).toBe('cancelled')
})

it.each(['清理未完成', '进程异常退出', '能力不匹配'])(
  '结案回执%s时保留操作记录，不提前归档',
  async reason => {
    const gate = setupPreparation(false)
    const settle = mocks.settle.getMockImplementation()!
    mocks.settle.mockImplementationOnce(async (...args) => {
      const response = await settle(...args)
      if (reason === '清理未完成') response.result.details.cleanupPending = true
      if (reason === '进程异常退出') response.exitCode = 1
      if (reason === '能力不匹配') response.hello.capabilities = []
      return response
    })
    const operationId = await begin()
    await vi.waitFor(() => expect(gate.active).toBe(true))
    await app.cancel()
    expect(mocks.settle).toHaveBeenCalledExactlyOnceWith('settle', operationId, root)
    expect(app.snapshot).toMatchObject({ status: 'failed', conflictReport: { retryable: false } })
    expect((await activeRecord()).operationId).toBe(operationId)
    await expect(readFile(join(ops(), 'history', operationId + '.json'))).rejects.toMatchObject({
      code: 'ENOENT',
    })
  }
)

it('撤销过程中后端仍未恢复时保留操作现场，不报告取消成功', async () => {
  const gate = setupPreparation(false)
  await begin()
  await vi.waitFor(() => expect(gate.active).toBe(true))
  mocks.control.mockRejectedValue(new Error('unavailable'))
  await app.cancel()
  expect(gate.active).toBe(true)
  expect(app.snapshot.status).toBe('failed')
  expect(app.snapshot.message).toContain('尚未确认后端已恢复接单')
  expect(mocks.settle).not.toHaveBeenCalled()
})

async function activeRecord() {
  return JSON.parse(await readFile(join(ops(), 'active.json'), 'utf8'))
}

it('关停后一次写齐交接记录，只等待安装器创建，释放租约后退出', async () => {
  const gate = setupPreparation()
  const operationId = await begin()
  mocks.quit.mockImplementationOnce(async () => app.shutdown(true))
  await vi.waitFor(() => expect(mocks.quit).toHaveBeenCalledOnce(), { timeout: 3500 })
  const record = await activeRecord()
  expect(record).toMatchObject({
    operationId,
    stage: 'handoff_pending',
    status: 'waiting_handoff',
    kind: 'full_upgrade',
    writer: 'electron',
    schemaVersion: 1,
    handoffProtocol: 1,
    target: { originAppVersion: 'v5.9.0', appVersion: version, targetSourceCommit: commit },
    baseline: { appVersion: 'v5.9.0' },
    candidate: {
      candidateDigest,
      venvDir: 'runtime/candidates/' + operationId + '/venv',
      installerPath: 'runtime/candidates/' + operationId + '/installer/AUTO-MAS-Setup.exe',
    },
    lock: { sha256: hash, sizeBytes: Buffer.byteLength(lock), preservedVerbatim: true },
    processHandoff: {
      changeGateOwnerId: 'operation:' + operationId,
      owner: { pid: process.pid },
      oldBackend: {
        pid: 9001,
        startedAt: '2026-12-12T00:00:00Z',
        exitReason: 'update_restart',
        timedResumeFrom: gate.timedResumeFrom,
        exitedAt: expect.any(String),
      },
    },
  })
  expect(await readFile(join(root, record.lock.path), 'utf8')).toBe(lock)
  expect(mocks.spawn).toHaveBeenCalledExactlyOnceWith(
    join(root, record.candidate.installerPath),
    [
      '/SP-',
      '/SILENT',
      '/NOCANCEL',
      '/WAITFOREXIT',
      '/OPERATION_ID=' + operationId,
      '/LANG=Chinese',
      '/DIR=' + root,
    ],
    { detached: true, windowsHide: true, stdio: 'ignore' }
  )
  expect(mocks.close).toHaveBeenCalledBefore(mocks.stop)
  expect(mocks.stop).toHaveBeenCalledBefore(mocks.spawn)
  expect(mocks.spawn).toHaveBeenCalledBefore(mocks.leaseEnd)
  expect(mocks.leaseEnd).toHaveBeenCalledBefore(mocks.quit)
  expect(mocks.settle).not.toHaveBeenCalled()
  expect(mocks.restart).not.toHaveBeenCalled()
  expect(mocks.control).toHaveBeenCalledOnce()
})

it('创建请求发出后，取消、关窗和重复确认不会撤销安装或启动第二次', async () => {
  setupPreparation()
  const child = Object.assign(new EventEmitter(), { unref: vi.fn() })
  mocks.spawn.mockReturnValueOnce(child)
  const operationId = await begin()
  await vi.waitFor(() => expect(mocks.spawn).toHaveBeenCalledOnce(), { timeout: 3000 })
  const waiting = Promise.all([app.cancel(), app.shutdown(true)])
  await expect(
    app.confirm({ operationId, revision: app.snapshot.review!.revision, policy: 'wait' })
  ).rejects.toThrow()
  expect(mocks.quit).not.toHaveBeenCalled()
  child.emit('spawn')
  await waiting
  await app.cancel()
  expect(child.unref).toHaveBeenCalledOnce()
  expect(mocks.quit).toHaveBeenCalledOnce()
  expect(mocks.spawn).toHaveBeenCalledOnce()
  expect(mocks.restart).not.toHaveBeenCalled()
  expect((await activeRecord()).status).toBe('waiting_handoff')
})

it.each([true, false])(
  '关闭回执丢失，仅在同一实例确认更新退出后交接（补证 %s）',
  async confirmed => {
    const gate = setupPreparation()
    mocks.close.mockImplementationOnce(async () => {
      if (confirmed) Object.assign(gate, { exitReason: 'update_restart' })
      else mocks.tasks.mockRejectedValueOnce(new Error('connection closed'))
      throw new Error('lost response')
    })
    await begin()
    await vi.waitFor(() => expect(mocks.stop).toHaveBeenCalledOnce(), { timeout: 3000 })
    if (confirmed) {
      await vi.waitFor(() => expect(mocks.quit).toHaveBeenCalledOnce())
      expect(mocks.spawn).toHaveBeenCalledOnce()
      expect(mocks.restart).not.toHaveBeenCalled()
    } else {
      await vi.waitFor(() => expect(app.snapshot.status).toBe('failed'))
      expect(mocks.spawn).not.toHaveBeenCalled()
      expect(mocks.restart).toHaveBeenCalledOnce()
    }
  }
)

it('恢复旧版后未确认接单，保留归档且不报告取消成功', async () => {
  setupPreparation()
  mocks.restart.mockResolvedValueOnce({ success: true })
  const { promise, resolve: release } = Promise.withResolvers<void>()
  mocks.stop.mockReturnValueOnce(promise)
  const operationId = await begin()
  await vi.waitFor(() => expect(mocks.stop).toHaveBeenCalledOnce(), { timeout: 3000 })
  const cancelled = app.cancel()
  release()
  await cancelled
  expect(mocks.spawn).not.toHaveBeenCalled()
  expect(app.snapshot.status).toBe('failed')
  expect(app.snapshot.conflictReport).toMatchObject({
    retryable: false,
    message: expect.stringContaining('接单'),
  })
  expect(await readFile(join(ops(), 'history', operationId + '.json'), 'utf8')).toContain(
    operationId
  )
})

it('创建成功后无法自动退出只提示手动退出，不再开放重试', async () => {
  setupPreparation()
  mocks.quit.mockRejectedValueOnce(new Error('quit failed'))
  await begin()
  await vi.waitFor(() => expect(app.snapshot.status).toBe('failed'), { timeout: 3000 })
  expect(app.snapshot.conflictReport).toMatchObject({
    retryable: false,
    message: expect.stringContaining('手动退出'),
  })
  await expect(app.start(version, settings)).rejects.toThrow()
  expect(mocks.spawn).toHaveBeenCalledOnce()
  expect(mocks.restart).not.toHaveBeenCalled()
  expect((await activeRecord()).status).toBe('waiting_handoff')
})

it.each(['创建失败', '启动文件被替换', '锁被改写', '关闭请求丢失'] as const)(
  '%s 时确认未交付再恢复旧版',
  async kind => {
    setupPreparation()
    if (kind === '创建失败')
      mocks.spawn.mockImplementationOnce(() => {
        const child = new EventEmitter()
        queueMicrotask(() => child.emit('error', new Error('spawn failed')))
        return child
      })
    else if (kind === '关闭请求丢失') mocks.close.mockRejectedValueOnce(new Error('timeout'))
    else
      mocks.stop.mockImplementationOnce(async () => {
        const record = await activeRecord()
        await writeFile(
          join(root, kind === '锁被改写' ? record.lock.path : record.candidate.installerPath),
          'changed'
        )
      })
    const operationId = await begin()
    await vi.waitFor(() => expect(app.snapshot.status).toBe('failed'), { timeout: 3500 })
    expect(mocks.spawn).toHaveBeenCalledTimes(kind === '创建失败' ? 1 : 0)
    expect(mocks.quit).not.toHaveBeenCalled()
    const stopped = kind !== '关闭请求丢失'
    expect(mocks.restart).toHaveBeenCalledTimes(stopped ? 1 : 0)
    if (stopped) {
      expect(mocks.idle).toHaveBeenCalledBefore(mocks.settle)
      expect(mocks.release).toHaveBeenCalledBefore(mocks.restart)
      expect(mocks.control).toHaveBeenCalledOnce()
    } else
      expect(mocks.control).toHaveBeenLastCalledWith('change-drain/abort', {
        ownerId: 'operation:' + operationId,
      })
    expect(app.snapshot.conflictReport?.retryable).toBe(true)
    expect(
      JSON.parse(await readFile(join(ops(), 'history', operationId + '.json'), 'utf8')).status
    ).toBe('cancelled')
  }
)

it.each(['强停', '退出结果未知', '覆盖标记', '安装器仍运行', '操作已替换', '原版已变化'] as const)(
  '%s 时不并发拉起后端或清理现场',
  async kind => {
    setupPreparation()
    mocks.stop.mockImplementationOnce(async () => {
      if (kind === '强停' || kind === '退出结果未知') throw new Error(kind)
      if (kind === '覆盖标记') await writeFile(join(root, '.auto-mas-installing'), 'busy')
      if (kind === '操作已替换') await writeFile(join(ops(), 'active.json'), 'other')
      if (kind === '原版已变化') await writeFile(join(root, '.auto-mas-version'), 'v6.0.0\\nlegacy')
    })
    if (kind === '安装器仍运行') {
      mocks.spawn.mockImplementationOnce(() => {
        throw new Error('failed')
      })
      mocks.idle.mockRejectedValueOnce(new Error('busy'))
    }
    await begin()
    await vi.waitFor(() => expect(app.snapshot.status).toBe('failed'), { timeout: 3500 })
    expect(app.snapshot.conflictReport?.retryable).toBe(false)
    expect(mocks.quit).not.toHaveBeenCalled()
    expect(mocks.restart).not.toHaveBeenCalled()
    expect(mocks.settle).not.toHaveBeenCalled()
    expect(mocks.control).toHaveBeenCalledOnce()
    if (kind !== '安装器仍运行') expect(mocks.spawn).not.toHaveBeenCalled()
    if (kind === '强停' || kind === '退出结果未知') {
      expect((await activeRecord()).processHandoff.oldBackend).toBeNull()
    }
  }
)

it('安装器已创建，即使租约收尾出错也只继续退出', async () => {
  setupPreparation()
  mocks.leaseEnd.mockImplementationOnce(() => {
    throw new Error('lease lost')
  })
  await begin()
  await vi.waitFor(() => expect(mocks.quit).toHaveBeenCalledOnce(), { timeout: 3000 })
  expect((await activeRecord()).stage).toBe('handoff_pending')
  expect(mocks.spawn).toHaveBeenCalledOnce()
  expect(mocks.restart).not.toHaveBeenCalled()
  expect(mocks.settle).not.toHaveBeenCalled()
})

it('后端仍有同号封口但操作记录已被替换时不覆盖新记录', async () => {
  const gate = setupPreparation(false)
  await begin()
  await vi.waitFor(() => expect(app.snapshot.preparation?.environmentReady).toBe(true))
  const path = join(ops(), 'active.json')
  await writeFile(path, 'new owner')
  await app.cancel()
  expect(gate.active).toBe(false)
  expect(await readFile(path, 'utf8')).toBe('new owner')
  expect(mocks.settle).not.toHaveBeenCalled()
  expect(app.snapshot.status).toBe('failed')
})
