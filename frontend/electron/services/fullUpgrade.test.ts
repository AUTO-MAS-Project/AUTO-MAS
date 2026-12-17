import AdmZip from 'adm-zip'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, stat, writeFile, rm } from 'node:fs/promises'
import { EventEmitter } from 'node:events'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { AppUpdateService } from './appUpdateService'
import { FullUpgrade } from './fullUpgrade'
import type { UpgradePreparationState } from './appUpdateTypes'
import { PluginPreviewService } from './pluginPreviewService'
import { createRuntimeClient } from './runtime'
import { digest, readOperation } from './startupOperation'
import { prepareStartupCandidate } from './startupCandidate'

const mocks = vi.hoisted(() => ({
  fetch: vi.fn(),
  owner: vi.fn(),
  publish: vi.fn(),
  stage: vi.fn(),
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
  missingHandoff: vi.fn(),
  lease: vi.fn(),
}))
vi.mock('node:child_process', async original => ({
  ...(await original<typeof import('node:child_process')>()),
  spawn: mocks.spawn,
}))
vi.mock('electron', () => ({ session: { fromPartition: () => ({ fetch: mocks.fetch }) } }))
vi.mock('./updateStaging', () => ({
  currentUpdateOwner: (pid = process.pid) => mocks.owner(pid),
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
vi.mock('./runtime', async original => {
  const api = await original<typeof import('./runtime')>()
  return {
    ...api,
    readSolverInputPreview: mocks.input,
    readReleaseMetadata: mocks.metadata,
    createRuntimeClient: ({ appRoot }: { appRoot: string }) => {
      // 保留真正的候选命令、落盘和回执解析。只替换 Runtime 进程与长期租约的边界。
      const client = new api.RuntimeClient({ appRoot, runtimePath: process.execPath })
      vi.spyOn(client, 'acquireOperationLock').mockImplementation(async onLost => {
        mocks.lease(onLost)
        return mocks.leaseEnd
      })
      vi.spyOn(client, 'run').mockImplementation(async args => {
        const command = args.slice(0, 2).join(' ')
        const id = args[args.indexOf('--operation-id') + 1]
        switch (command) {
          case 'version':
            return {
              ...receipt('version', {}),
              hello: {
                capabilities: mocks.missingHandoff()
                  ? ['candidate.solve.v1']
                  : ['candidate.solve.v1', 'operation.handoff.v1'],
              },
            }
          case 'workspace check':
            return receipt('check', { commit: '1'.repeat(40), healthy: true, version: 'v5.9.0' })
          case 'workspace stage':
            await mocks.stage(client)
            await mkdir(join(appRoot, 'runtime', 'candidates', id, 'repo'))
            return receipt('stage', {
              staged: true,
              version: args[args.indexOf('--version') + 1],
              commit: args[args.indexOf('--release-commit') + 1],
            })
          case 'operation baseline-digest':
            return mocks.digest()
          case 'candidate solve':
            return mocks.solve(
              {
                operationId: id,
                solverInput: JSON.parse(await readFile(ops(id, 'solver-input.json'), 'utf8')),
              },
              client
            )
          case 'candidate prepare':
            return mocks.prepare({ operationId: id }, client)
          case 'candidate verify':
            return mocks.verify({ operationId: id, expectedDigest: args.at(-1) })
          case 'operation settle':
            return mocks.settle('settle', id, args.at(-1))
          case 'environment ensure':
            return receipt('tools', {})
          default:
            throw new Error('意外的 Runtime 命令：' + command)
        }
      })
      return client
    },
  }
})

function receipt(operationId: string, details: object) {
  return {
    success: true,
    protocolErrors: [],
    exitCode: 0,
    hello: { operationId, capabilities: ['candidate.solve.v1'] },
    result: { operationId, details, success: true },
  }
}

function untilAbort(signal: AbortSignal) {
  return new Promise<never>((_, reject) => {
    signal.throwIfAborted()
    signal.addEventListener('abort', () => reject(signal.reason), { once: true })
  })
}

const commit = 'a'.repeat(40)
const version = 'v5.10.0-beta.2'
const lock = 'version = 1\r\n'
const hash = createHash('sha256').update(lock).digest('hex')
const nativeLock = { lockSha256: hash, lockSizeBytes: Buffer.byteLength(lock) }
const target = { platform: 'win32-x64', sdkVersion: '5.10.0b2.dev3', pythonVersion: '3.12.13' }
const oldWheel = { package: 'old-adapter', version: '1.0' }
const newWheel = { package: 'new-adapter', version: '2.0' }
const ops = (...parts: string[]) => join(root, 'runtime-state', 'operations', ...parts)
const activePath = () => ops('active.json')
const historyPath = (id: string) => ops('history', id + '.json')
const activeRecord = async () => JSON.parse(await readFile(activePath(), 'utf8'))
const historyRecord = async (id: string) => JSON.parse(await readFile(historyPath(id), 'utf8'))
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
  mocks.owner.mockImplementation(async pid => ({
    pid,
    startedAt: '2026-12-12T00:00:00Z',
    executable: process.execPath,
  }))
  root = await mkdtemp(join(tmpdir(), 'mas-t13-'))
  mocks.digest.mockResolvedValue(
    receipt('baseline', { environmentDigest: 'sha256:' + '2'.repeat(64) })
  )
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
      target: {
        appVersion: request.target.appVersion,
        targetSourceCommit: request.target.targetSourceCommit,
        sourceChannel: request.target.sourceChannel,
        sdkVersion: request.target.sdkVersion,
        platform: request.target.platform,
        pythonVersion: request.target.pythonVersion,
      },
      excludedVersions: request.excludedVersions,
      requirements: request.confirmedUninstalls.includes('old')
        ? ['new-adapter']
        : ['new-adapter', 'old-adapter'],
      hostDependencies: [],
      sdkPinnedPackages: ['new-adapter'],
    },
  }))
  mocks.solve.mockImplementation(async ({ operationId, solverInput }) => {
    const dir = ops(operationId)
    await writeFile(join(dir, 'native.uv.lock'), lock)
    // 会话号与落盘目录的操作号不同。
    return receipt('01M1F936H536YEB3RQ199EYK09', {
      operationId,
      ...nativeLock,
      outcome: 'solved',
      lockPath: 'runtime-state/operations/' + operationId + '/native.uv.lock',
      uvVersion: '0.12.3',
      wheels: [
        { ...newWheel, package: 'New_Adapter' },
        ...(solverInput.requirements.includes('old-adapter') ? [oldWheel] : []),
      ],
    })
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
  app = new AppUpdateService(root, url, mocks.publish, undefined, flow)
})
afterEach(async () => {
  await app.cancel()
  vi.unstubAllGlobals()
  await rm(root, { recursive: true, force: true })
})

const settings = { currentVersion: 'v1.0.0', settings: {} }
const start = (v = version) => flow.open(v, {}, new AbortController().signal)
it.each(['v5.9.0', 'v5.9.0-beta.10'])('主进程拒绝同版或降级 %s', async v => {
  await expect(start(v)).rejects.toThrow('高于')
  await app.start(v, settings)
  expect(app.snapshot).toMatchObject({
    status: 'failed',
    conflictReport: { outcome: 'failed', retryable: false },
  })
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
  const path = ops(operationId, 'native.uv.lock')
  expect(await readFile(path, 'utf8')).toBe(lock)
  const plan = flow.confirm({ operationId, revision, policy: 'wait' })
  expect(plan.decision.inFlightTaskPolicy).toBe('wait')
  expect(mocks.solve).toHaveBeenCalledOnce()
  expect(() => flow.confirm({ operationId, revision, policy: 'stop' })).toThrow('失效')
  await flow.cancel()
  await expect(readFile(path)).rejects.toMatchObject({ code: 'ENOENT' })
})

it('拒绝其他升级操作的求解结果', async () => {
  mocks.solve.mockResolvedValueOnce(
    receipt('session', { operationId: 'another', lockSha256: hash, wheels: [] })
  )
  await expect(start()).rejects.toThrow('不匹配')
})

it('同一份带协议错误的成功回执仅阻断整包交接，原只读预检仍可展示结果', async () => {
  const solve = mocks.solve.getMockImplementation()!
  mocks.solve.mockImplementation(async input => {
    const response = await solve(input)
    response.result.message = '协议错误'
    return { ...response, protocolErrors: [new Error('坏行')] }
  })
  mocks.missingHandoff.mockReturnValueOnce(true)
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

it('Runtime 未公告交接能力时，预检拒绝继续，不求解、不下载、不关停', async () => {
  mocks.missingHandoff.mockReturnValueOnce(true)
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
    const gate = setupPreparation(false)
    await app.start(version, settings)
    const { operationId, revision } = app.snapshot.review!
    const path = ops(operationId, 'native.uv.lock')
    if (kind === '锁文件') await writeFile(path, 'changed')
    if (kind === '已装插件') mocks.input.mockResolvedValueOnce({ status: 'ok', plugins: [] })
    if (kind === '环境摘要')
      mocks.digest.mockResolvedValueOnce(
        receipt('changed', { environmentDigest: 'sha256:' + '3'.repeat(64) })
      )
    if (kind === '后端实例')
      Object.assign(gate, { instanceId: 'backend-2', active: true, ownerId: 'another' })
    if (kind === '在途任务') gate.runningCount++
    const result = await app.confirm({ operationId, revision, policy: 'stop' })
    expect(result.status).toBe('failed')
    expect(result.review).toBeUndefined()
    if (kind === '后端实例') {
      expect(gate).toMatchObject({ instanceId: 'backend-2', active: true, ownerId: 'another' })
      expect(mocks.control).toHaveBeenCalledOnce()
    } else expect(gate.active).toBe(false)
    expect(mocks.download).not.toHaveBeenCalled()
    expect(mocks.prepare).not.toHaveBeenCalled()
    expect(gate.policy).toBe('wait')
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
  mocks.solve.mockImplementation(({ operationId }) => ({
    success: false,
    result: { stage: 'candidate.solve', details: { operationId, outcome: 'query_incomplete' } },
  }))
  await app.start(version, settings)
  const { operationId } = app.snapshot.conflictPreview!
  for (const selection of [['old'], []]) {
    await app.recalculate(operationId, selection)
    await app.recalculate(operationId)
    expect(mocks.input.mock.lastCall?.[1].confirmedUninstalls).toEqual(selection)
  }
})

it('无解后只允许选择已装插件，调整后回到待确认', async () => {
  mocks.solve.mockImplementationOnce(({ operationId }) => ({
    success: false,
    result: {
      stage: 'candidate.solve',
      code: 'DEPENDENCY_UNSOLVABLE',
      message: '插件冲突',
      details: { operationId, outcome: 'unsolvable' },
    },
  }))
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
    .mockImplementationOnce(mocks.metadata.getMockImplementation()!)
    .mockImplementationOnce(yankNewWheel)
  await app.start(version, settings)
  expect(mocks.metadata.mock.lastCall?.[2].requestedInstalls).toEqual([
    { packageName: newWheel.package, version: newWheel.version },
  ])
  expect(app.snapshot).toMatchObject({
    status: 'failed',
    conflictReport: { code: 'CANDIDATE_YANKED', retryable: true },
  })
  await app.recalculate(app.snapshot.conflictPreview!.operationId)
  expect(mocks.input.mock.lastCall?.[1].excludedVersions).toEqual({ 'new-adapter': ['2.0'] })
  expect(app.snapshot.review).toBeUndefined()
})

it('上一轮 Runtime 仍在写入时重算返回可重试的失败，保留目录并撤销旧确认', async () => {
  await app.start(version, settings)
  const { operationId } = app.snapshot.review!
  const [writer] = mocks.stage.mock.calls[0]
  const active = vi.spyOn(writer, 'hasActiveSessions', 'get').mockReturnValue(true)
  const result = await app.recalculate(operationId, [])
  expect(result).toMatchObject({
    status: 'failed',
    message: expect.stringContaining('候选源码仍在写入'),
    conflictReport: { retryable: true },
  })
  expect(result.review).toBeUndefined()
  expect(mocks.stage).toHaveBeenCalledOnce()
  expect((await stat(join(root, 'runtime', 'candidates', operationId))).isDirectory()).toBe(true)
  active.mockReturnValue(false)
  await app.start(version, settings)
  expect(app.snapshot.status).toBe('awaiting_confirmation')
  expect(app.snapshot.review!.operationId).not.toBe(operationId)
})

it.each(['超时', '成功'])(
  '取消同号重算时按本轮 Runtime 停写结果清理候选目录（%s）',
  async result => {
    await app.start(version, settings)
    const { operationId } = app.snapshot.review!
    const dir = join(root, 'runtime', 'candidates', operationId)
    const entered = Promise.withResolvers<void>()
    const stage = Promise.withResolvers<void>()
    mocks.solve.mockImplementationOnce((_input, client) => {
      const active = vi.spyOn(client, 'hasActiveSessions', 'get').mockReturnValue(true)
      vi.spyOn(client, 'stop').mockImplementation(async () => {
        if (result === '超时') throw new Error('停止超时')
        active.mockReturnValue(false)
        stage.resolve()
      })
      entered.resolve()
      return stage.promise
    })
    const pending = app.recalculate(operationId, [])
    await entered.promise
    if (result === '超时') {
      await expect(app.cancel()).rejects.toThrow('候选源码仍在写入')
      expect(app.snapshot).toMatchObject({
        status: 'failed',
        message: expect.stringContaining('已保留'),
      })
      expect((await stat(dir)).isDirectory()).toBe(true)
    } else {
      await app.cancel()
      expect(app.snapshot.status).toBe('cancelled')
      await expect(stat(dir)).rejects.toMatchObject({ code: 'ENOENT' })
    }
    await pending
    // 停机超时的命令到此才迟到返回，不能重新进入求解或确认。
    stage.resolve()
    await new Promise<void>(resolve => setImmediate(resolve))
    expect(app.snapshot.review).toBeUndefined()
    expect(mocks.stage).toHaveBeenCalledOnce()
    expect(mocks.solve).toHaveBeenCalledTimes(2)
  }
)

it.each(['首次预检', '重算'])('取消%s会中断求解输入读取，迟到结果不再打开确认', async stage => {
  if (stage === '重算') await app.start(version, settings)
  const { promise: ready, resolve: entered } = Promise.withResolvers<void>()
  mocks.input.mockImplementationOnce((_source, _input, signal) => {
    entered()
    return untilAbort(signal)
  })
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
  const release = { schemaVersion: 1, appVersion: version, sourceCommit: commit, ...target }
  zip.addFile('release.json', Buffer.from(JSON.stringify(release)))
  zip.addFile('AUTO-MAS-Setup.exe', Buffer.from('installer fixture'))
  return zip.toBuffer()
}
const archive = fixture()
const archiveHash = 'sha256:' + createHash('sha256').update(archive).digest('hex')
const candidateDigest = 'sha256:' + '1'.repeat(64)
function candidate({ operationId }: { operationId: string }) {
  const dir = `runtime/candidates/${operationId}`
  return receipt('01M1F936H536YEB3RQ199EYK09', {
    operationId,
    candidateDigest,
    ...nativeLock,
    venvDir: dir + '/venv',
    stagedSourceDir: dir + '/repo',
    verified: true,
    ...target,
    targetSourceCommit: commit,
    wheels: [newWheel, oldWheel],
  })
}

function childProcess(event?: 'spawn' | 'error') {
  const child = Object.assign(new EventEmitter(), { unref: vi.fn() })
  if (event)
    queueMicrotask(() =>
      child.emit(event, event === 'error' ? new Error('spawn failed') : undefined)
    )
  return child
}

async function yankNewWheel(
  _source: unknown,
  state: { excludedVersions: Record<string, string[]> }
) {
  state.excludedVersions[newWheel.package] = [newWheel.version]
}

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
  mocks.spawn.mockImplementation(() => childProcess('spawn'))
  mocks.control.mockImplementation(async (endpoint, body) => {
    if (endpoint === 'change-drain/begin') {
      if (body.instanceId !== gate.instanceId || gate.active)
        return Response.json({ detail: { reason: 'instance_changed' } }, { status: 409 })
      Object.assign(gate, { active: true, ownerId: body.ownerId, policy: body.policy })
    } else {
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
  mocks.prepare.mockImplementation(async input => {
    expect(gate.active).toBe(true)
    const dir = join(root, 'runtime', 'candidates', input.operationId)
    await mkdir(join(dir, 'venv'), { recursive: true })
    await mkdir(join(dir, 'repo'), { recursive: true })
    return candidate(input)
  })
  mocks.verify.mockImplementation(async input => candidate(input))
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

function waitForPreparation(expected: Partial<UpgradePreparationState>) {
  return vi.waitFor(() => expect(app.snapshot.preparation).toMatchObject(expected), {
    timeout: 3000,
  })
}

function waitForFailure() {
  return vi.waitFor(() => expect(app.snapshot.status).toBe('failed'), { timeout: 3500 })
}

async function beginDraining(policy: 'wait' | 'stop' = 'wait') {
  const gate = setupPreparation(false)
  const operationId = await begin(policy)
  expect(gate.active).toBe(true)
  return { gate, operationId }
}

it.each(['wait', 'stop'] as const)('确认到暂停接单之间新增任务，按 %s 处理', async policy => {
  const gate = setupPreparation(false)
  const control = mocks.control.getMockImplementation()!
  await app.start(version, settings)
  const { operationId, revision } = app.snapshot.review!
  expect(mocks.owner).toHaveBeenCalledExactlyOnceWith(process.pid)
  const previewReads = mocks.tasks.mock.calls.length
  mocks.control.mockImplementationOnce(async (action, body) => {
    expect(mocks.tasks).toHaveBeenCalledTimes(previewReads)
    expect(mocks.owner).toHaveBeenCalledTimes(1)
    expect((await activeRecord()).operationId).toBe(operationId)
    gate.runningCount++
    return control(action, body)
  })
  const result = await app.confirm({ operationId, revision, policy })
  expect(mocks.control).toHaveBeenCalledWith('change-drain/begin', {
    ownerId: 'operation:' + operationId,
    policy: 'wait',
    instanceId: 'backend-1',
  })
  if (policy === 'wait') {
    expect(result).toMatchObject({ status: 'confirmed', review: { tasks: { runningCount: 3 } } })
    expect(gate.active).toBe(true)
  } else {
    expect(result.status).toBe('failed')
    expect(gate.active).toBe(false)
    expect(mocks.control.mock.calls.map(([action]) => action)).toEqual([
      'change-drain/begin',
      'change-drain/abort',
    ])
    expect(mocks.download).not.toHaveBeenCalled()
    expect(mocks.prepare).not.toHaveBeenCalled()
  }
})

it('封口回执到达前取消会等到恢复接单，不执行停止或下载', async () => {
  const gate = setupPreparation(false)
  const release = Promise.withResolvers<void>()
  const control = mocks.control.getMockImplementation()!
  mocks.control.mockImplementationOnce(async (...args) => {
    const response = await control(...args)
    await release.promise
    return response
  })
  const pending = begin('stop')
  try {
    await vi.waitFor(() => expect(gate.active).toBe(true))
    expect(app.snapshot).toMatchObject({
      status: 'awaiting_confirmation',
      preparation: { phase: 'sealing' },
    })
    expect(mocks.download).not.toHaveBeenCalled()
    const cancelled = app.cancel()
    release.resolve()
    await Promise.all([pending, cancelled])
  } finally {
    release.resolve()
  }
  expect(gate.active).toBe(false)
  expect(gate.policy).toBe('wait')
  expect(app.snapshot.status).toBe('cancelled')
  expect(mocks.download).not.toHaveBeenCalled()
})

it.each(['已恢复接单', '未确认接单'])(
  '并行准备后由等待改为停止，关停中取消并恢复旧版（%s）',
  async resume => {
    const gate = setupPreparation(false)
    if (resume === '未确认接单') mocks.restart.mockResolvedValueOnce({ success: true })
    const { promise, resolve } = Promise.withResolvers<void>()
    mocks.stop.mockReturnValueOnce(promise)
    const operationId = await begin()
    try {
      await waitForPreparation({ download: 'verified', environmentReady: true, drained: false })
      expect(mocks.control).toHaveBeenCalledWith('change-drain/begin', {
        ownerId: 'operation:' + operationId,
        policy: 'wait',
        instanceId: 'backend-1',
      })
      expect(mocks.download.mock.calls[0][1].downloader).toBe('fluxdown')
      expect(mocks.verify).toHaveBeenCalledWith({ operationId, expectedDigest: candidateDigest })
      expect(mocks.solve).toHaveBeenCalledOnce()
      app.stopTasks(operationId)
      await vi.waitFor(() => expect(mocks.stop).toHaveBeenCalledOnce(), { timeout: 3800 })
      expect(app.snapshot.preparation?.phase).toBe('closing')
      expect(mocks.spawn).not.toHaveBeenCalled()
      const record = await activeRecord()
      expect(record).toMatchObject({
        operationId,
        stage: 'draining_and_preparing',
        status: 'in_progress',
        target: { originAppVersion: 'v5.9.0', targetSourceCommit: commit },
        lock: { sha256: hash },
        userDecisions: { inFlightTaskPolicy: 'stop' },
        candidate: {
          candidateDigest,
          installerSha256:
            'sha256:' + createHash('sha256').update('installer fixture').digest('hex'),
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
    if (resume === '已恢复接单') {
      expect(mocks.restart).toHaveBeenCalledBefore(mocks.settle)
      await expect(readFile(activePath())).rejects.toMatchObject({ code: 'ENOENT' })
      expect(await historyRecord(operationId)).toMatchObject({ operationId, status: 'cancelled' })
      expect(gate.active).toBe(false)
      expect(app.snapshot.status).toBe('cancelled')
    } else {
      expect(mocks.settle).not.toHaveBeenCalled()
      expect(await activeRecord()).toMatchObject({
        operationId,
        status: 'needs_repair',
        failureEvidence: { outcome: 'startup_failed', failedStage: 'draining_and_preparing' },
      })
      await expect(readFile(historyPath(operationId))).rejects.toMatchObject({ code: 'ENOENT' })
      expect(app.snapshot.status).toBe('failed')
      expect(app.snapshot.conflictReport).toMatchObject({
        retryable: false,
        message: expect.stringContaining('接单'),
      })
    }
  }
)

it.each(['下载', '包丢失', '摘要', '候选', '验证', '停止', '封口响应丢失'] as const)(
  '%s 失败只解除本轮封口',
  async kind => {
    const gate = setupPreparation()
    if (kind === '下载') mocks.download.mockRejectedValueOnce(new Error('failed'))
    if (kind === '包丢失') mocks.download.mockResolvedValueOnce(undefined)
    if (kind === '摘要')
      mocks.download.mockImplementationOnce(async (_url, _req, path) => writeFile(path, 'broken'))
    if (kind === '候选') mocks.prepare.mockRejectedValueOnce(new Error('failed'))
    if (kind === '验证') mocks.verify.mockResolvedValueOnce(receipt('other', {}))
    if (kind === '停止') Object.assign(gate, { stopError: 'failed' })
    if (kind === '封口响应丢失')
      mocks.control.mockImplementationOnce(async (_endpoint, body) => {
        Object.assign(gate, { active: true, ownerId: body.ownerId })
        throw new Error('timeout')
      })
    const operationId = await begin('stop')
    await waitForFailure()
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
  const path = activePath()
  await writeFile(path, 'another')
  await app.confirm({ operationId, revision, policy: 'wait' })
  await waitForFailure()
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
  expect((await activeRecord()).stage).toBe('draining_and_preparing')
})

it.each(['success', 'settings', 'unconfirmed', 'release-offline', 'cancel'] as const)(
  '换源等待原下载释放，保留本次求解和封口（%s）',
  async outcome => {
    const gate = setupPreparation(false)
    // 首次下载走真实的引用释放流程。切至 CNB 后复用正常的安装包夹具。
    const { downloadAndCopy } = await vi.importActual<typeof import('./backendDownloadService')>(
      './backendDownloadService'
    )
    mocks.download.mockImplementationOnce(downloadAndCopy)
    const entered = Promise.withResolvers<void>()
    const releasing = Promise.withResolvers<void>()
    const release = Promise.withResolvers<void>()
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
      if (url.pathname === '/api/download/request')
        return Response.json({ code: 200, accepted: true })
      if (url.pathname === '/api/download/query') {
        entered.resolve()
        return untilAbort(options.signal!)
      }
      if (url.pathname === '/api/download/release') {
        releasing.resolve()
        await release.promise
        if (outcome === 'unconfirmed')
          return Response.json({ code: 409, message: 'download_writer_unconfirmed' })
        if (outcome === 'release-offline') throw new TypeError('release disconnected')
        return Response.json({ code: 200 })
      }
      throw new Error(`Unexpected endpoint: ${url.pathname}`)
    })
    await begin()
    try {
      await entered.promise
      await app.switchToCnb()
      await releasing.promise
      expect(mocks.download).toHaveBeenCalledOnce()
      expect(saves).toBe(0)
      const cancel = outcome === 'cancel' ? app.cancel() : undefined
      release.resolve()
      await cancel
      if (outcome === 'success') {
        await waitForPreparation({ download: 'verified' })
        expect(mocks.download.mock.calls[1][1].url).toContain('cnb.cool')
        expect(app.snapshot.source).toBe('CNB')
        expect(mocks.prepare).toHaveBeenCalledOnce()
        expect(mocks.control).toHaveBeenCalledOnce()
      } else {
        await vi.waitFor(() =>
          expect(app.snapshot.status).toBe(outcome === 'cancel' ? 'cancelled' : 'failed')
        )
        expect(mocks.download).toHaveBeenCalledOnce()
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
    await waitForPreparation({
      download: 'verified',
      drained: true,
      phase: 'preparing',
      environmentReady: false,
    })
    expect(mocks.close).not.toHaveBeenCalled()
    release()
    await vi.waitFor(() => expect(mocks.quit).toHaveBeenCalledOnce(), { timeout: 3000 })
  } finally {
    release()
    await app.cancel()
  }
  expect(mocks.spawn).toHaveBeenCalledOnce()
})

it('确认后候选进程停机超时，即使命令永不返回也能结束取消并保留现场', async () => {
  const gate = setupPreparation()
  const stopped = vi.fn(async () => {
    throw new Error('Runtime 退出未确认')
  })
  mocks.prepare.mockImplementationOnce((_input, client) => {
    vi.spyOn(client, 'stop').mockImplementation(stopped)
    vi.spyOn(client, 'hasActiveSessions', 'get').mockReturnValue(true)
    return new Promise<never>(() => {})
  })
  const operationId = await begin()
  await waitForPreparation({ download: 'verified' })
  await app.cancel()
  expect(stopped).toHaveBeenCalledOnce()
  expect(gate.active).toBe(false)
  expect(app.snapshot).toMatchObject({
    status: 'failed',
    message: expect.stringContaining('无法确认候选进程已退出'),
    conflictReport: { retryable: false },
  })
  expect(await activeRecord()).toMatchObject({
    operationId,
    status: 'needs_repair',
    failureEvidence: { code: 'CANDIDATE_STOP_UNCONFIRMED' },
  })
  expect(await readFile(ops(operationId, 'native.uv.lock'), 'utf8')).toBe(lock)
  expect((await stat(join(root, 'runtime/candidates', operationId, 'repo'))).isDirectory()).toBe(
    true
  )
  for (const fn of [mocks.settle, mocks.close, mocks.spawn]) expect(fn).not.toHaveBeenCalled()
})

it('准备中丢失交接锁，停止安装并保留记录，不再替其他持有人归档', async () => {
  const { operationId } = await beginDraining()
  await waitForPreparation({ download: 'verified', environmentReady: true })
  const before = await activeRecord()
  mocks.lease.mock.calls[0][0]()
  await waitForFailure()
  expect(app.snapshot.conflictReport?.retryable).toBe(false)
  expect(await activeRecord()).toEqual(before)
  expect(mocks.control.mock.calls.map(([action]) => action)).toEqual(['change-drain/begin'])
  expect(await readFile(ops(operationId, 'native.uv.lock'), 'utf8')).toBe(lock)
  for (const fn of [mocks.settle, mocks.close, mocks.spawn]) expect(fn).not.toHaveBeenCalled()
})

it('下载过程中退出会中断本次写入并等待恢复接单，无迟到的完成事件', async () => {
  const gate = setupPreparation()
  mocks.download.mockImplementationOnce((_url, _req, _path, { signal }) => untilAbort(signal))
  await begin()
  await waitForPreparation({ environmentReady: true })
  expect(app.snapshot.preparation?.download).toBe('downloading')
  await app.shutdown(true)
  expect(app.snapshot.status).toBe('cancelled')
  expect(gate.active).toBe(false)
  expect(mocks.settle).toHaveBeenCalledOnce()
})

it('任务收尾后再次检查撤包，拒绝已撤回的候选版本', async () => {
  const gate = setupPreparation(false)
  await begin()
  await waitForPreparation({ environmentReady: true })
  mocks.metadata.mockImplementationOnce(yankNewWheel)
  Object.assign(gate, { isDrained: true, runningCount: 0 })
  await vi.waitFor(() => expect(app.snapshot.message).toContain('已撤包'), { timeout: 3000 })
  expect(gate.active).toBe(false)
})

it('取消已开始的停止操作时，解除变更封口后仍需等 stop_all 收尾', async () => {
  const { gate } = await beginDraining('stop')
  expect(mocks.control.mock.calls.map(([action]) => action)).toEqual([
    'change-drain/begin',
    'change-drain/stop',
  ])
  expect(gate.policy).toBe('stop')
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
  const { gate } = await beginDraining()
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
    const settle = mocks.settle.getMockImplementation()!
    mocks.settle.mockImplementationOnce(async (...args) => {
      const response = await settle(...args)
      if (reason === '清理未完成') response.result.details.cleanupPending = true
      if (reason === '进程异常退出') response.exitCode = 1
      if (reason === '能力不匹配') response.hello.capabilities = []
      return response
    })
    const { operationId } = await beginDraining()
    await app.cancel()
    expect(mocks.settle).toHaveBeenCalledExactlyOnceWith('settle', operationId, root)
    expect(app.snapshot).toMatchObject({ status: 'failed', conflictReport: { retryable: false } })
    expect((await activeRecord()).operationId).toBe(operationId)
    await expect(readFile(historyPath(operationId))).rejects.toMatchObject({
      code: 'ENOENT',
    })
  }
)

it('撤销过程中后端仍未恢复时保留操作现场，不报告取消成功', async () => {
  const { gate } = await beginDraining()
  mocks.control.mockRejectedValue(new Error('unavailable'))
  await app.cancel()
  expect(gate.active).toBe(true)
  expect(app.snapshot.status).toBe('failed')
  expect(app.snapshot.message).toContain('尚未确认后端已恢复接单')
  expect(mocks.settle).not.toHaveBeenCalled()
})

it.each(['正常退出', '租约收尾失败', '自动退出失败'])(
  '安装器只接收一次已关停的交接记录（%s）',
  async outcome => {
    const gate = setupPreparation()
    if (outcome === '租约收尾失败')
      mocks.leaseEnd.mockImplementationOnce(() => {
        throw new Error('lease lost')
      })
    if (outcome === '自动退出失败') mocks.quit.mockRejectedValueOnce(new Error('quit failed'))
    else mocks.quit.mockImplementationOnce(async () => app.shutdown(true))
    const operationId = await begin()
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
    if (outcome === '自动退出失败') {
      await waitForFailure()
      expect(app.snapshot.conflictReport).toMatchObject({
        retryable: false,
        message: expect.stringContaining('手动退出'),
      })
      await expect(app.start(version, settings)).rejects.toThrow()
    }
  }
)

it('整包记录交给新进程后，T10 对同一基线仅复核候选，不再求解或要求二次确认', async () => {
  setupPreparation()
  const excluded = { 'old-adapter': ['0.9'], 'new-adapter': ['1.1'] }
  mocks.metadata.mockImplementation(async (_source, state) => {
    state.catalog = {
      status: 'ok',
      targetVersion: version,
      originVersion: 'v5.9.0',
      presets: [newWheel],
      adapters: [],
      companions: [],
      migrations: {},
    }
    Object.assign(state.excludedVersions, excluded)
    state.yanksChecked = true
    state.yanksStatus = 'ok'
  })
  const operationId = await begin()
  await vi.waitFor(() => expect(mocks.quit).toHaveBeenCalledOnce(), { timeout: 3500 })
  const record = readOperation(await activeRecord())!
  expect(record.baseline).toMatchObject({
    installedPluginsDigest: digest([['old-adapter', '1.0']]),
    revocationSnapshotDigest: digest(excluded),
  })
  const staged = join(root, 'runtime/candidates', operationId, 'repo/res')
  await mkdir(staged)
  await writeFile(
    join(staged, 'runtime-capabilities.json'),
    JSON.stringify({
      solverInput: 1,
      businessReadinessStages: 1,
      deferredBusinessStart: 1,
    })
  )
  const config = { mode: 'managed' as const, appRoot: root, dataRoot: root, runtimePath: 'runtime' }
  const confirm = vi.fn()
  const reused = await prepareStartupCandidate(
    config,
    createRuntimeClient(config),
    record,
    { appVersion: version, sourceCommit: commit, ...target },
    undefined,
    new AbortController().signal,
    vi.fn(),
    confirm
  )
  expect(reused).toBe(true)
  expect(mocks.solve).toHaveBeenCalledOnce()
  expect(mocks.prepare).toHaveBeenCalledOnce()
  expect(mocks.verify).toHaveBeenCalledTimes(2)
  expect(confirm).not.toHaveBeenCalled()
})

it('创建请求发出后，取消、关窗和重复确认不会撤销安装或启动第二次', async () => {
  setupPreparation()
  const child = childProcess()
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
      await waitForFailure()
      expect(mocks.spawn).not.toHaveBeenCalled()
      expect(mocks.restart).toHaveBeenCalledOnce()
    }
  }
)

it('安装器启动失败且旧后端重启失败时保留交接记录和原生锁', async () => {
  setupPreparation()
  mocks.spawn.mockImplementationOnce(() => childProcess('error'))
  mocks.restart.mockResolvedValueOnce({ success: false, error: '重启失败' })
  const operationId = await begin()
  await waitForFailure()
  expect(app.snapshot.message).toContain('重启失败')
  expect(mocks.settle).not.toHaveBeenCalled()
  expect(await activeRecord()).toMatchObject({
    operationId,
    status: 'needs_repair',
    failureEvidence: { outcome: 'startup_failed', failedStage: 'handoff_pending' },
  })
  expect(await readFile(ops(operationId, 'native.uv.lock'), 'utf8')).toBe(lock)
})

it.each(['创建失败', '启动文件被替换', '锁被改写', '关闭请求丢失'] as const)(
  '%s 时确认未交付再恢复旧版',
  async kind => {
    setupPreparation()
    if (kind === '创建失败') mocks.spawn.mockImplementationOnce(() => childProcess('error'))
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
    await waitForFailure()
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
    expect((await historyRecord(operationId)).status).toBe('cancelled')
  }
)

it.each(['强停', '退出结果未知', '覆盖标记', '安装器仍运行', '操作已替换', '原版已变化'] as const)(
  '%s 时不并发拉起后端或清理现场',
  async kind => {
    setupPreparation()
    mocks.stop.mockImplementationOnce(async () => {
      if (kind === '强停' || kind === '退出结果未知') throw new Error(kind)
      if (kind === '覆盖标记') await writeFile(join(root, '.auto-mas-installing'), 'busy')
      if (kind === '操作已替换') await writeFile(activePath(), 'other')
      if (kind === '原版已变化') await writeFile(join(root, '.auto-mas-version'), 'v6.0.0\\nlegacy')
    })
    if (kind === '安装器仍运行') {
      mocks.spawn.mockImplementationOnce(() => {
        throw new Error('failed')
      })
      mocks.idle.mockRejectedValueOnce(new Error('busy'))
    }
    await begin()
    await waitForFailure()
    expect(app.snapshot.conflictReport?.retryable).toBe(false)
    expect(mocks.quit).not.toHaveBeenCalled()
    expect(mocks.restart).not.toHaveBeenCalled()
    expect(mocks.settle).not.toHaveBeenCalled()
    expect(mocks.control).toHaveBeenCalledOnce()
    if (kind !== '安装器仍运行') expect(mocks.spawn).not.toHaveBeenCalled()
    const repair = mocks.publish.mock.calls.filter(([event]) => event.type === 'backend-repair')
    if (kind === '强停' || kind === '退出结果未知') {
      expect((await activeRecord()).processHandoff.oldBackend).toBeNull()
      expect(repair).toEqual([
        [
          {
            type: 'backend-repair',
            snapshot: expect.objectContaining({
              status: 'failed',
              message: expect.stringContaining('无法确认后端正常退出'),
              conflictReport: expect.objectContaining({
                stage: 'handoff_pending',
                retryable: false,
              }),
            }),
          },
        ],
      ])
    } else expect(repair).toHaveLength(0)
  }
)

it('后端仍有同号封口但操作记录已被替换时不覆盖新记录', async () => {
  const gate = setupPreparation(false)
  await begin()
  await waitForPreparation({ environmentReady: true })
  const path = activePath()
  await writeFile(path, 'new owner')
  await app.cancel()
  expect(gate.active).toBe(false)
  expect(await readFile(path, 'utf8')).toBe('new owner')
  expect(mocks.settle).not.toHaveBeenCalled()
  expect(app.snapshot.status).toBe('failed')
})
