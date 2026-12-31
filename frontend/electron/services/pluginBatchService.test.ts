import { existsSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { registerAppUpdateHandlers, reportPluginBatchRepair } from '../ipc/appUpdateHandlers'
import { saveWindowState } from '../utils/configFile'
import { activeManifest, OperationFailure, OperationHandoff } from './operationHandoffService'
import type { PluginBatchSelection, PluginBatchSnapshot } from './runtime/pluginConflictReport'
import { PluginBatchService } from './pluginBatchService'
import {
  archive,
  newOperation,
  readJson,
  writeJson,
  type StartupOperation,
} from './startupOperation'

const io = vi.hoisted(() => ({
  commands: new Map<string, (...args: unknown[]) => unknown>(),
  runtime: vi.fn(),
  launch: vi.fn(),
  plan: vi.fn(),
  query: vi.fn(),
  repairChoices: vi.fn(),
  sender: vi.fn(),
}))
vi.mock('electron', () => ({
  app: { getVersion: () => '5.10.0-beta.1' },
  ipcMain: {
    handle: (name: string, handler: (...args: unknown[]) => unknown) =>
      io.commands.set(name, handler),
  },
}))
vi.mock('../ipc/analyticsHandlers', () => ({ isApplicationWindowSender: io.sender }))
vi.mock('./logger', () => ({ getLogger: () => ({ warn: vi.fn() }) }))
vi.mock('./updateStaging', async original => ({
  ...(await original<typeof import('./updateStaging')>()),
  processStart: async () => '2026-12-18T05:00:00.000Z',
}))
vi.mock('./runtime', async original => ({
  ...(await original<typeof import('./runtime')>()),
  createRuntimeClient: io.runtime,
  resolveRuntimeLaunchConfig: io.launch,
}))
vi.mock('./startupCandidate', async original => ({
  ...(await original<typeof import('./startupCandidate')>()),
  planCandidate: io.plan,
  queryOnlineBatchYanks: io.query,
  readRepairChoices: io.repairChoices,
  queryStartupRelease: io.query,
}))

const selection: PluginBatchSelection = {
  installs: [
    { uid: 'market-alpha', pluginName: 'alpha', packageName: 'alpha-pkg', version: '1.0' },
    { uid: 'market-beta', pluginName: 'beta', packageName: 'beta-pkg', version: '2.0' },
  ],
  uninstalls: ['gamma'],
}
const hash = 'a'.repeat(64)
const sha = 'sha256:' + hash
const version = 'v5.10.0-beta.1'
const local = 'http://127.0.0.1:8361'
let twoDir = false
const backup = (id: string, verifiedAtStop = 'pending') => ({
  executor: 'python_online',
  directories: twoDir ? ['config', 'data'] : ['config', 'data', 'history'],
  backupId: id,
  archivePath: 'backup/AUTO-MAS-op-' + id + '.zip',
  archiveSha256: sha,
  completedAt: '2026-12-18T08:00:00.000Z',
  verifiedAtStop,
  restoreRequiredBeforeConfigLoad: false,
})
let root: string
let supervisorRunning: boolean
let gateOwner: string | null
let gatePolicy: 'wait' | 'stop' | null
let parked: boolean
let cleanupBlocked: boolean
let failAbort: boolean
let drained: boolean
let trace: string[]
let settleIds: string[]
let states: PluginBatchSnapshot[]
let backend: ReturnType<typeof makeBackend>
let work: (() => Promise<void>) | undefined
let recoverBoot: boolean
let failLifecycle = false
let failCommand: 'swap' | 'recover' | 'settle' | undefined
const validate = vi.fn()
const prepare = vi.fn()
const environmentOperation = vi.fn((action: () => Promise<void>) => action())
const ownsBackend = vi.fn(() => true)
const useHttp = vi.fn()
const invoke = (channel: string, ...args: unknown[]) =>
  io.commands.get('plugin-batch:' + channel)!(
    {},
    ...args,
    ...(channel === 'confirm' && args.length === 3 ? [sha] : [])
  )
const current = async () => ((await invoke('status')) as { snapshot: PluginBatchSnapshot }).snapshot
const opfile = () => readJson<StartupOperation>(activeManifest(root))
const receipt = () => ({
  instanceId: 'same-backend',
  active: gateOwner !== null,
  leaseId: gateOwner ? 'same-lease' : null,
  ownerId: gateOwner,
  policy: gatePolicy,
  isDrained: drained,
  exitReason: null,
  timedResumeFrom: null,
  stopError: null,
  activeTriggerCount: 1,
  activeCommunitySignCount: 0,
  creatingCount: 0,
  runningCount: 1,
  finishingCount: 0,
})
function makeBackend() {
  return {
    upgradeBackendPid: 1234,
    getRuntimeApiEndpoints: () => ({ local }),
    getStatus: () => ({ isRunning: supervisorRunning }),
    requestHandoffControl: vi.fn(
      async (
        action: string,
        body?: {
          action?: string
          operationId: string
          ownerId: string
          policy: 'wait' | 'stop'
          leaseId?: string
          deferSessionClose?: boolean
        },
        _signal?: AbortSignal
      ) => {
        trace.push(action)
        if (action === 'change-drain/lifecycle') {
          const result = {
            operationId: body!.operationId,
            instanceId: 'same-backend',
            digest: sha,
            items: [],
            enabled: {},
            targets: {},
            lock: hash,
          }
          if (body!.action === 'execute') {
            const dir = join(root, 'runtime-state', 'operations', body!.operationId)
            mkdirSync(dir, { recursive: true })
            writeJson(join(dir, 'lifecycle.json'), {
              ...result,
              success: !failLifecycle,
              postDigest: sha,
            })
          }
          return Response.json({
            ...result,
            success: !failLifecycle,
            error: failLifecycle ? '卸载失败' : undefined,
          })
        }
        if (action === 'change-drain/begin') {
          if (body!.policy === 'stop') {
            expect(body!.ownerId).toBe(gateOwner)
            expect(body!.leaseId).toBe('same-lease')
            trace.push('stop:tasks')
          } else expect(body!.deferSessionClose).toBe(true)
          gateOwner = body!.ownerId
          gatePolicy = body!.policy
        }
        if (action === 'change-drain/abort') {
          if (failAbort) throw new Error('recovery receipt missing')
          gateOwner = null
          gatePolicy = null
          return Response.json({
            instanceId: 'same-backend',
            releasedOwnerId: body!.ownerId,
            accepting: true,
          })
        }
        if (action === 'change-drain/backup')
          return Response.json({ backup: backup(body!.operationId), sourceDigest: sha })
        return Response.json(receipt())
      }
    ),
    stopForUpgrade: vi.fn(async () => {
      trace.push('stop:old')
      supervisorRunning = false
    }),
    stopForHandoff: vi.fn(async () => {
      trace.push('stop:failed-new')
      supervisorRunning = false
    }),
    startForHandoff: vi.fn(async (_env, _managed, options?: { expectedCommit: string }) => {
      trace.push('boot:' + (options?.expectedCommit === 'b'.repeat(40) ? 'old' : 'new'))
      supervisorRunning = true
      if (recoverBoot) {
        recoverBoot = false
        return {
          success: false,
          businessFailure: {
            code: 'CONFIG_MIGRATION',
            stage: 'config_migration',
            message: 'private file C:/someone/secret.yaml',
            missingPackages: [
              { packageName: 'valid-plugin' },
              { packageName: 'C:/someone/secret.yaml' },
            ],
          },
        }
      }
      return { success: true }
    }),
    activateAfterHandoff: vi.fn(async () => {
      trace.push('activate')
    }),
  }
}
beforeEach(() => {
  twoDir = false
  vi.clearAllMocks()
  io.commands.clear()
  io.sender.mockReturnValue(true)
  supervisorRunning = true
  gateOwner = null
  gatePolicy = null
  parked = false
  cleanupBlocked = false
  failAbort = false
  failLifecycle = false
  drained = true
  recoverBoot = false
  failCommand = undefined
  ownsBackend.mockReturnValue(true)
  work = undefined
  trace = []
  settleIds = []
  states = []
  root = mkdtempSync(join(tmpdir(), 'auto-mas-t15-test-'))
  writeJson(join(root, 'config/frontend_config.json'), { initializedVersion: version })
  writeJson(join(root, 'runtime/environment/venv/auto-mas-managed-plugins.marker'), {})
  io.launch.mockReturnValue({
    appRoot: root,
    dataRoot: root,
    runtimePath: 'runtime.exe',
    mode: 'managed',
  })
  io.query.mockResolvedValue({ yanksStatus: 'ok' })
  io.runtime.mockImplementation(() => ({
    run: async () => ({
      success: true,
      hello: {
        capabilities: [
          'candidate.solve.v1',
          'operation.handoff.v1',
          'operation.lifecycle.v1',
          'operation.rotation.v1',
          ...(twoDir ? ['operation.two_dir_backup.v1'] : []),
        ],
      },
    }),
    acquireOperationLock: async () => async () => {
      trace.push('unlock')
    },
    hasActiveSessions: false,
    stop: async () => {},
    operation: async (command: string, id: string) => {
      trace.push(command)
      if (command === 'settle') settleIds.push(id)
      if (command === failCommand)
        throw new OperationFailure('RUNTIME_TEST_FAILURE', command, true, 'fixture runtime failure')
      if (command === 'settle' && opfile()?.status === 'cancelled') {
        expect(opfile()?.stage).toBe('completed')
        expect(supervisorRunning).toBe(true)
        expect(gateOwner).toBeNull()
        if (!cleanupBlocked)
          rmSync(join(root, 'runtime/candidates', id), { recursive: true, force: true })
      }
      const details =
        command === 'backup-quiescent'
          ? {
              oldBackendExited: true,
              backup: { ...backup(id, 'reused'), lifecycle: true, postDigest: sha },
            }
          : command === 'verify-takeover'
            ? {
                oldBackendExited: true,
                venvState: 'previous_saved',
                sourceState: 'pending',
                nextStep: 'resume',
              }
            : command === 'swap'
              ? {
                  oldBackendExited: true,
                  nextStage: parked ? 'preparing' : 'verifying_boot',
                  previousParked: parked,
                  environmentDigest: sha,
                  preservedPrevious: { venv: 'previous' },
                }
              : command === 'recover'
                ? { recoveryResult: 'restored_previous', dataRestored: true }
                : { cleanupPending: cleanupBlocked }
      return {
        success: true,
        exitCode: 0,
        protocolErrors: [],
        hello: {
          operationId: id,
          capabilities: [
            'operation.handoff.v1',
            ...(twoDir ? ['operation.two_dir_backup.v1'] : []),
          ],
        },
        result: { operationId: id, details },
      }
    },
  }))
  backend = makeBackend()
  validate.mockImplementation(async () => {
    trace.push('revalidate')
  })
  prepare.mockImplementation(async () => {
    trace.push('prepare')
    await work?.()
  })
  io.plan.mockImplementation(
    async (
      _config,
      _client,
      op: StartupOperation,
      _release,
      _saved,
      _signal,
      _progress,
      confirm,
      online
    ) => {
      const installed = {
        installedVersion: '1.0',
        effectiveSpecifier: null,
        requiresDist: [],
        dependents: [],
        affectedData: { scripts: 0, plans: 0, games: 0 },
      }
      const choices = [
        {
          ...installed,
          installedVersion: null,
          enabled: false,
          pluginName: 'alpha',
          packageName: 'alpha-pkg',
          displayName: 'alpha',
        },
        {
          ...installed,
          enabled: false,
          pluginName: 'beta',
          packageName: 'beta-pkg',
          displayName: 'beta',
        },
        {
          ...installed,
          action: 'uninstall',
          pluginName: 'gamma',
          packageName: 'gamma-pkg',
          displayName: 'gamma',
        },
      ]
      op.target.targetSourceCommit = 'c'.repeat(40)
      op.baseline.sourceCommit = 'b'.repeat(40)
      op.lock = {
        path: 'native.uv.lock',
        sha256: hash,
        sizeBytes: 100,
        uvVersion: '0.11',
        preservedVerbatim: true,
        generatedAt: 'now',
      }
      online.revalidate(validate)
      await confirm({
        operationId: op.operationId,
        choices,
        changes: {
          uninstalls: op.userDecisions.confirmedUninstalls,
          lockSha256: hash,
          resolved: [],
        },
      })
      op.userDecisions.confirmedAt = 'now'
      return async () => {
        await prepare()
        op.candidate = { venvDir: 'candidate', verifiedAt: 'now', candidateDigest: sha }
        return true
      }
    }
  )
  vi.stubGlobal('fetch', useHttp)
  registerAppUpdateHandlers({
    installRoot: root,
    updatesEnabled: true,
    updateTarget: 'installed',
    window: () =>
      ({
        isDestroyed: () => false,
        webContents: {
          send: (event: string, state: PluginBatchSnapshot) => {
            if (event === 'plugin-batch:event') states.push(state)
          },
        },
      }) as never,
    backendUrl: () => local,
    backend: () => backend as never,
    ownsBackend,
    quit: async () => {
      throw new Error('插件批次不能退出桌面')
    },
    runEnvironmentOperation: environmentOperation,
  })
})
afterEach(() => {
  vi.unstubAllGlobals()
  rmSync(root, { recursive: true, force: true })
})

async function preview() {
  const result = (await invoke('preview', selection)) as PluginBatchSnapshot
  expect(result).toMatchObject({ phase: 'confirm', taskCount: 1, hasBackgroundWork: true })
  expect(opfile()).toBeUndefined()
  expect(trace).not.toContain('change-drain/begin')
  return result.operationId!
}

it.each([false, true])('确认前返回重新预览，只有改选才分新号（改选=%s）', async changed => {
  const originalId = await preview()
  await invoke('cancel', originalId)
  expect(await current()).toMatchObject({ phase: 'cancelled', operationId: originalId })
  const choice: PluginBatchSelection = changed
    ? {
        ...selection,
        installs: [
          { ...selection.installs[0], uid: 'market-alpha-v2', version: '2.0' },
          selection.installs[1],
        ],
      }
    : { installs: [...selection.installs].reverse(), uninstalls: ['gamma', 'gamma'] }
  const next = (await invoke('preview', choice, originalId)) as PluginBatchSnapshot
  expect(next.phase).toBe('confirm')
  expect(next.operationId === originalId).toBe(!changed)
  const [, , op, , , , , , online] = io.plan.mock.calls.at(-1)!
  expect(op).toMatchObject({
    operationId: next.operationId,
    userDecisions: { confirmedUninstalls: ['gamma'] },
  })
  expect(online.requestedInstalls).toEqual(choice.installs)
  if (changed)
    await expect(invoke('confirm', originalId, hash, 'wait')).rejects.toThrow('插件预览已变化')
  expect(opfile()).toBeUndefined()
  expect(prepare).not.toHaveBeenCalled()
  expect(trace).not.toContain('change-drain/begin')
  await invoke('confirm', next.operationId, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'done', operationId: next.operationId })
})

it('改选的预览在取锁前取消，重试仍不能占用旧清单的编号', async () => {
  const originalId = await preview()
  await invoke('cancel', originalId)
  const changed = { ...selection, uninstalls: ['delta'] }
  const runtime = io.runtime.getMockImplementation()!
  const waiting = vi.fn()
  let grant!: () => void
  io.runtime.mockImplementationOnce(() => ({
    ...runtime(),
    acquireOperationLock: async () => {
      waiting()
      await new Promise<void>(resolve => {
        grant = resolve
      })
      return async () => {}
    },
  }))
  const planning = invoke('preview', changed, originalId)
  await vi.waitFor(() => expect(waiting).toHaveBeenCalledOnce())
  const cancelled = invoke('cancel', originalId)
  grant()
  await Promise.all([planning, cancelled])
  expect(await current()).toMatchObject({ phase: 'cancelled', operationId: originalId })
  const next = (await invoke('preview', changed, originalId)) as PluginBatchSnapshot
  expect(next).toMatchObject({ phase: 'confirm', selection: changed })
  expect(next.operationId).not.toBe(originalId)
  expect(trace).not.toContain('change-drain/begin')
  expect(opfile()).toBeUndefined()
  await invoke('cancel', next.operationId)
})

it('无解报告中调整选择会重新编排新批次', async () => {
  io.plan.mockImplementationOnce(async (_config, _client, op: StartupOperation) => {
    op.failureEvidence.outcome = 'unsolvable'
    throw new OperationFailure('UNSOLVABLE', 'candidate.solve', true, '该清单没有可用解')
  })
  const first = (await invoke('preview', selection)) as PluginBatchSnapshot
  expect(first).toMatchObject({ phase: 'failed', report: { outcome: 'unsolvable' } })
  const changed = { ...selection, uninstalls: ['gamma', 'delta'] }
  const next = (await invoke('preview', changed, first.operationId)) as PluginBatchSnapshot
  expect(next).toMatchObject({ phase: 'confirm', selection: changed })
  expect(next.operationId).not.toBe(first.operationId)
  expect(opfile()).toBeUndefined()
  expect(trace).not.toContain('change-drain/begin')
  await invoke('cancel', next.operationId)
})

it.each(['done', 'rolled_back', 'repair'] as const)(
  '在线备份到换入或回滚结束前不写窗口位置，结果为 %s',
  async phase => {
    const file = join(root, 'config/frontend_config.json')
    const read = () => readJson<{ UI: { location: string } }>(file)?.UI?.location
    const move = (location: string) => saveWindowState(file, { location, maximized: false })
    failLifecycle = phase === 'rolled_back'
    if (phase === 'repair') failCommand = 'swap'
    const observed: (string | undefined)[] = []
    const control = backend.requestHandoffControl.getMockImplementation()!
    backend.requestHandoffControl.mockImplementation(async (action, body, signal) => {
      if (action === 'change-drain/backup') {
        move('20,20')
        observed.push(read())
      }
      return control(action, body, signal)
    })
    const runtime = io.runtime.getMockImplementation()!
    io.runtime.mockImplementation(options => {
      const client = runtime(options)
      return {
        ...client,
        operation: async (command: string, id: string) => {
          if (['backup-quiescent', 'swap', 'recover'].includes(command)) {
            move(command === 'backup-quiescent' ? '30,30' : '40,40')
            observed.push(read())
          }
          return client.operation(command, id)
        },
      }
    })
    const id = await preview()
    move('10,10')
    expect(read()).toBe('10,10')
    await invoke('confirm', id, hash, 'wait')
    expect(await current()).toMatchObject({ phase })
    expect(observed).toEqual(['10,10', '10,10', '10,10'])
    expect(read()).toBe('10,10')
    move('50,50')
    expect(read()).toBe('50,50')
  }
)

it('Runtime 支持两目录备份时，在线批次在刷盘前确定范围并按同一范围完成交接', async () => {
  twoDir = true
  const control = backend.requestHandoffControl.getMockImplementation()!
  const id = await preview()
  let roots: string[] | undefined
  backend.requestHandoffControl.mockImplementation(async (action, body, signal) => {
    if (action === 'change-drain/backup') roots = opfile()?.backup.directories
    return control(action, body, signal)
  })
  await invoke('confirm', id, hash, 'wait')
  expect(roots).toEqual(['config', 'data'])
  expect(await current()).toEqual({ phase: 'done', operationId: id })
})

it('从 IPC 应用混合批次，先封口、并行，再在线备份、停稳、换入与业务放行', async () => {
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toEqual({ phase: 'done', operationId: id })
  expect(environmentOperation).toHaveBeenCalledOnce()
  expect(trace.filter(stage => stage !== 'change-drain')).toEqual([
    'change-drain/lifecycle',
    'change-drain/begin',
    'revalidate',
    'change-drain/lifecycle',
    'prepare',
    'revalidate',
    'prune-backups',
    'change-drain/backup',
    'change-drain/lifecycle',
    'stop:old',
    'verify-takeover',
    'backup-quiescent',
    'swap',
    'boot:new',
    'settle',
    'activate',
    'unlock',
  ])
  expect(useHttp).not.toHaveBeenCalled()
  expect(opfile()).toBeUndefined()
  expect(
    readJson<StartupOperation>(join(root, 'runtime-state/operations/history', id + '.json'))
  ).toMatchObject({
    operationId: id,
    status: 'ready',
    backup: { verifiedAtStop: 'reused', lifecycle: true, postDigest: sha },
    pluginBatch: { selection },
  })
  const afterRestart = new PluginBatchService(
    io.launch,
    () => backend as never,
    () => version,
    () => {}
  )
  expect(afterRestart.status()).toEqual(await current())
  const history = join(root, 'runtime-state/operations/history', id + '.json')
  const saved = readJson<StartupOperation>(history)!
  expect(saved.pluginBatch).toMatchObject({ selection, lifecycle: { digest: sha }, results: [] })
  const legacy = {
    ...saved,
    pluginBatch: { selection, targets: [{ pluginName: 'alpha' }], items: [{ status: 'failed' }] },
  }
  writeJson(history, legacy)
  expect(afterRestart.status()).toEqual({ phase: 'done', operationId: id })
  expect(readJson(history)).toEqual(legacy)
})

it('每次读取只求一次批次能力；非托管确认不进入协调锁', async () => {
  expect(await invoke('status')).toEqual({ available: true, snapshot: { phase: 'idle' } })
  expect(ownsBackend).toHaveBeenCalledOnce()
  ownsBackend.mockClear()
  ownsBackend.mockReturnValue(false)
  expect(await invoke('status')).toEqual({ available: false, snapshot: { phase: 'idle' } })
  expect(ownsBackend).toHaveBeenCalledOnce()
  await expect(invoke('confirm', 'unknown', hash, 'wait')).rejects.toThrow(
    '当前应用不支持受管的插件批次'
  )
  expect(environmentOperation).not.toHaveBeenCalled()
})

it('协调器没拿到锁时，确认不会直接触发排空或候选准备', async () => {
  const id = await preview()
  environmentOperation.mockRejectedValueOnce(new Error('另有环境变更进行中'))
  await expect(invoke('confirm', id, hash, 'stop')).rejects.toThrow('另有环境变更进行中')
  expect(trace).not.toContain('change-drain/begin')
  expect(prepare).not.toHaveBeenCalled()
  expect(await current()).toMatchObject({ phase: 'confirm', operationId: id })
  await invoke('cancel', id)
})

it('业务启动失败时先停新实例，成套恢复后才启动旧实例', async () => {
  recoverBoot = true
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toMatchObject({
    phase: 'rolled_back',
    operationId: id,
    message:
      '配置迁移未完成（CONFIG_MIGRATION）；相关包：valid-plugin；配置、数据和历史记录已还原。',
  })
  expect(trace.slice(trace.indexOf('swap'))).toEqual([
    'swap',
    'boot:new',
    'stop:failed-new',
    'recover',
    'boot:old',
    'settle',
    'activate',
    'unlock',
  ])
  expect(
    readJson<StartupOperation>(join(root, 'runtime-state/operations/history', id + '.json'))
  ).toMatchObject({ failureEvidence: { dataRestored: true, recoveryResult: 'restored_previous' } })
  const reopened = new PluginBatchService(
    io.launch,
    () => backend as never,
    () => version,
    () => {}
  )
  expect(reopened.status()).toEqual(await current())
})

it.each([false, true])(
  '取消不读取会推进收尾的快照；没有回执则不称恢复（abort 失败=%s）',
  async fail => {
    failAbort = fail
    drained = false
    let release!: () => void
    work = () =>
      new Promise<void>(resolve => {
        release = resolve
      })
    const id = await preview()
    const applied = invoke('confirm', id, hash, 'wait')
    await vi.waitFor(() => expect(prepare).toHaveBeenCalled())
    mkdirSync(join(root, 'runtime/candidates', id), { recursive: true })
    const beforeCancel = trace.length
    const cancelled = invoke('cancel', id)
    release()
    await Promise.all([applied, cancelled])
    expect(trace.slice(beforeCancel).filter(stage => stage.startsWith('change-drain'))).toEqual([
      'change-drain/abort',
    ])
    expect(trace).not.toContain('swap')
    expect(trace.includes('settle')).toBe(!fail)
    expect(existsSync(join(root, 'runtime/candidates', id))).toBe(fail)
    expect((await current()).phase).toBe(fail ? 'repair' : 'cancelled')
    expect(opfile()?.status).toBe(fail ? 'needs_repair' : undefined)
  }
)

it('取消清理遇占用时保留终态，下次预览先结清原批且不重启旧后端', async () => {
  cleanupBlocked = true
  const id = await preview()
  const candidate = join(root, 'runtime/candidates', id)
  prepare.mockImplementationOnce(async () => {
    mkdirSync(candidate, { recursive: true })
    throw new Error('模拟准备失败')
  })
  await invoke('confirm', id, hash, 'wait')
  expect(opfile()).toMatchObject({ operationId: id, stage: 'completed', status: 'cancelled' })
  expect(existsSync(candidate)).toBe(true)
  expect((await current()).phase).toBe('failed')

  failCommand = 'settle'
  expect(await invoke('preview', selection, id)).toMatchObject({
    phase: 'failed',
    operationId: id,
    report: { operationId: id, code: 'RUNTIME_TEST_FAILURE' },
  })
  expect(opfile()?.operationId).toBe(id)
  failCommand = undefined
  cleanupBlocked = false
  expect(await invoke('preview', selection, id)).toMatchObject({ phase: 'confirm' })
  expect(opfile()).toBeUndefined()
  expect(existsSync(candidate)).toBe(false)
  expect(readJson(join(root, 'runtime-state/operations/history', id + '.json'))).toMatchObject({
    status: 'cancelled',
  })
  expect(trace).not.toContain('stop:old')
  expect(trace).not.toContain('boot:new')
  await invoke('cancel', id)
})

it.each([false, true])(
  '已确认批次结案后改选沿用页面，但不覆盖旧历史（清理延迟=%s）',
  async blocked => {
    const id = await preview()
    cleanupBlocked = blocked
    prepare.mockRejectedValueOnce(new Error('候选准备失败'))
    await invoke('confirm', id, hash, 'wait')
    const history = join(root, 'runtime-state/operations/history', id + '.json')
    const original = blocked ? opfile() : readJson(history)
    expect(original).toMatchObject({
      operationId: id,
      status: 'cancelled',
      pluginBatch: { selection },
    })
    const edited = { ...selection, uninstalls: ['delta'] }
    if (blocked) {
      expect(await invoke('preview', edited, id)).toMatchObject({
        phase: 'failed',
        operationId: id,
      })
      expect(opfile()).toEqual(original)
      cleanupBlocked = false
    }
    const next = (await invoke('preview', edited, id)) as PluginBatchSnapshot
    expect(next.phase).toBe('confirm')
    expect(next.operationId).not.toBe(id)
    await invoke('confirm', next.operationId, hash, 'wait')
    expect(await current()).toMatchObject({ phase: 'done', operationId: next.operationId })
    expect(readJson(history)).toEqual(original)
    expect(
      readJson(join(root, 'runtime-state/operations/history', next.operationId + '.json'))
    ).toMatchObject({
      status: 'ready',
      pluginBatch: { selection: edited },
    })
  }
)

it.each(['ready', 'rolled_back'] as const)(
  '上批 %s 后清理未完，下次预览仅结清原号',
  async status => {
    cleanupBlocked = true
    recoverBoot = status === 'rolled_back'
    const id = await preview()
    await invoke('confirm', id, hash, 'wait')
    const original = opfile()!
    expect(original).toMatchObject({ operationId: id, stage: 'completed', status })
    expect(await current()).toMatchObject({ phase: status === 'ready' ? 'done' : 'rolled_back' })
    // 新启动的后端拥有新的准入状态。
    gateOwner = null
    gatePolicy = null
    const before = trace.length
    const history = join(root, 'runtime-state/operations/history', id + '.json')
    const blocked = (await invoke('preview', selection)) as PluginBatchSnapshot
    expect(blocked).toMatchObject({
      phase: 'failed',
      message: expect.stringContaining('尚未清理完'),
    })
    expect(settleIds).toEqual([id, id])
    expect(opfile()).toEqual(original)
    expect(readJson(history)).toBeUndefined()
    cleanupBlocked = false
    const next = (await invoke('preview', selection, blocked.operationId)) as PluginBatchSnapshot
    expect(next.phase).toBe('confirm')
    expect(next.operationId).not.toBe(id)
    expect(settleIds).toEqual([id, id, id])
    expect(opfile()).toBeUndefined()
    expect(original.pluginBatch?.cleanupPending).toBe(true)
    delete original.pluginBatch!.cleanupPending
    expect(readJson(history)).toEqual({ ...original, updatedAt: expect.any(String) })
    expect(
      trace
        .slice(before)
        .filter(action => /^(change-drain\/begin|stop:|boot:|prepare|swap)/.test(action))
    ).toEqual([])
    expect(backend.stopForUpgrade).toHaveBeenCalledOnce()
    expect(backend.stopForUpgrade).toHaveBeenCalledWith(expect.any(Number), expect.any(String), {
      shutdownTimeoutSeconds: 120,
    })
    expect(backend.startForHandoff).toHaveBeenCalledTimes(status === 'ready' ? 1 : 2)
    await invoke('cancel', next.operationId)
  }
)

it.each([
  ['existing_install_repair', 'completed', 'ready', true],
  ['full_upgrade', 'completed', 'ready', true],
  ['same_sdk_hot_update', 'completed', 'rolled_back', true],
  ['online_plugin_batch', 'completed', 'ready', false],
  ['online_plugin_batch', 'backing_up', 'needs_repair', true],
] as const)(
  '预览不清理其他流程或未结案的记录（%s/%s/%s/T15=%s）',
  async (kind, stage, status, batch) => {
    const op = newOperation(version, version, undefined, false, {})
    Object.assign(op, { kind, stage, status, ...(batch ? { pluginBatch: { selection } } : {}) })
    writeJson(activeManifest(root), op)
    expect(await invoke('preview', selection)).toMatchObject({
      phase: 'failed',
      message: expect.stringContaining('已有未结案的操作'),
    })
    expect(settleIds).toEqual([])
    expect(opfile()).toEqual(op)
  }
)

it('旧预览选择立即停止也不停止任务：只封口、验出基线变化、按原租约解封', async () => {
  validate.mockImplementationOnce(async () => {
    trace.push('revalidate')
    throw new OperationFailure('BASELINE_CHANGED', 'candidate.confirm', true, '配置已变化')
  })
  const id = await preview()
  await invoke('confirm', id, hash, 'stop')
  expect(await current()).toMatchObject({
    phase: 'failed',
    operationId: id,
    report: { code: 'BASELINE_CHANGED' },
  })
  expect(trace.filter(stage => stage !== 'change-drain')).toEqual([
    'change-drain/lifecycle',
    'change-drain/begin',
    'revalidate',
    'change-drain/abort',
    'settle',
    'unlock',
  ])
  expect(backend.requestHandoffControl).toHaveBeenCalledWith('change-drain/abort', {
    ownerId: 'operation:' + id,
    leaseId: 'same-lease',
    instanceId: 'same-backend',
  })
  const next = await invoke('preview', selection, id)
  expect(next).toMatchObject({ phase: 'confirm', operationId: id })
  await invoke('cancel', id)
})

it('验过才沿用原租约停任务，候选和排空结束后再次核验才备份', async () => {
  const id = await preview()
  await invoke('confirm', id, hash, 'stop')
  expect(trace.filter(stage => stage !== 'change-drain').slice(0, 10)).toEqual([
    'change-drain/lifecycle',
    'change-drain/begin',
    'revalidate',
    'change-drain/lifecycle',
    'change-drain/begin',
    'stop:tasks',
    'prepare',
    'revalidate',
    'prune-backups',
    'change-drain/backup',
  ])
})

it.each(['confirmation', 'prepared', 'stopped'] as const)(
  '撤包查询在 %s 阶段未完成仍不换入，并保留已确认的撤包证据',
  async stage => {
    const fail = () => {
      trace.push('query-incomplete')
      throw new OperationFailure('YANK_QUERY_INCOMPLETE', 'yanks', true, '查询暂未完成')
    }
    if (stage === 'confirmation') validate.mockImplementationOnce(fail)
    if (stage === 'prepared') {
      validate.mockImplementationOnce(async () => {})
      validate.mockImplementationOnce(fail)
    }
    if (stage === 'stopped')
      io.query.mockImplementationOnce(async (_source, op: StartupOperation) => {
        op.failureEvidence.excludedVersions = { installed: ['1.0'] }
        op.failureEvidence.outcome = 'query_incomplete'
        fail()
      })
    const id = await preview()
    await invoke('confirm', id, hash, 'wait')
    expect(trace).not.toContain('swap')
    expect(await current()).toMatchObject({
      phase: stage === 'stopped' ? 'repair' : 'failed',
      report: { code: 'YANK_QUERY_INCOMPLETE' },
    })
    expect(trace.includes('prepare')).toBe(stage !== 'confirmation')
    expect(trace.includes('stop:old')).toBe(stage === 'stopped')
    if (stage === 'stopped')
      expect(opfile()?.failureEvidence.excludedVersions).toEqual({ installed: ['1.0'] })
  }
)

it('运行时回退失败仍记录需修复，随后同号启动修复只发布终态，不再重启后端', async () => {
  const id = await preview()
  recoverBoot = true
  failCommand = 'recover'
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'repair', operationId: id, canEnterRepair: true })
  expect(opfile()).toMatchObject({
    stage: 'rolling_back',
    status: 'needs_repair',
    failureEvidence: { recoveryResult: 'repair_required' },
  })
  await reportPluginBatchRepair(async () => ({ success: false }))
  expect((await current()).phase).toBe('repair')
  const count = states.length
  await reportPluginBatchRepair(async () => {
    supervisorRunning = true
    const op = opfile()!
    op.stage = 'completed'
    op.status = 'rolled_back'
    writeJson(activeManifest(root), op)
    archive(root, op)
    writeJson(join(root, 'config/frontend_config.json'), {
      initializedVersion: version,
      lastOnlinePluginBatch: { operationId: id },
    })
    return { success: true }
  })
  expect(states.slice(count)).toEqual([
    expect.objectContaining({ phase: 'rolled_back', operationId: id }),
  ])
  expect(await current()).toEqual(states.at(-1))
  expect(backend.startForHandoff).toHaveBeenCalledOnce()
})

it('在线新旧均撤回时用已隔离目录刷新修复选项，不读无关历史备份', async () => {
  parked = true
  io.repairChoices.mockResolvedValue([
    {
      pluginName: 'only-live',
      packageName: 'only-live-pkg',
      displayName: 'live',
      installedVersion: '1',
      affectedData: { scripts: 0, plans: 0, games: 0 },
    },
  ])
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(io.repairChoices).toHaveBeenCalledExactlyOnceWith(
    expect.anything(),
    expect.objectContaining({ operationId: id, previousParked: true }),
    expect.anything()
  )
  expect(await current()).toMatchObject({
    phase: 'repair',
    report: { operationId: id, choices: [{ pluginName: 'only-live' }] },
  })
  expect(trace).not.toContain('latest-backup')
  expect(trace).not.toContain('boot:old')
})

it('在线换入未完成时写出 T10 目录证据，不能当成无状态修复', async () => {
  const id = await preview()
  failCommand = 'swap'
  await invoke('confirm', id, hash, 'wait')
  expect(opfile()).toMatchObject({
    stage: 'swapping',
    status: 'needs_repair',
    failureEvidence: { swapState: expect.stringContaining('旧目录已移出') },
  })
  expect(trace.slice(trace.indexOf('swap'))).toEqual(['swap', 'verify-takeover', 'unlock'])
  expect(await current()).toMatchObject({ phase: 'repair', report: { retryOnly: true } })
})

it('旧批次已归档、第一次修复失败，同窗口下一轮只发布原号的重预览', async () => {
  const id = await preview()
  failCommand = 'swap'
  await invoke('confirm', id, hash, 'wait')
  const original = opfile()!
  const repair = newOperation(version, version, undefined, false, {})
  repair.status = 'needs_repair'
  const before = states.length
  await reportPluginBatchRepair(async () => {
    writeJson(join(root, 'config/frontend_config.json'), {
      initializedVersion: version,
      lastOnlinePluginBatch: { operationId: id, repreview: true },
    })
    archive(root, original)
    writeJson(activeManifest(root), repair)
    return { success: false }
  })
  expect(states).toHaveLength(before)
  expect(await current()).toMatchObject({ phase: 'repair', operationId: id })

  await reportPluginBatchRepair(async () => {
    repair.stage = 'completed'
    repair.status = 'ready'
    writeJson(activeManifest(root), repair)
    supervisorRunning = true
    return { success: true }
  })
  expect(states.slice(before)).toEqual([
    expect.objectContaining({ phase: 'failed', operationId: id, selection }),
  ])
  expect(readJson(join(root, 'runtime-state/operations/history', id + '.json'))).toEqual(original)
  expect(backend.startForHandoff).not.toHaveBeenCalled()
})

it.each([false, true])('修复后重预览合并已确认撤包版本（改选=%s）', async changed => {
  io.query.mockImplementationOnce(async (_source, op: StartupOperation) => {
    op.failureEvidence.excludedVersions = { pkg: ['1', '2'], cached: ['1'] }
    throw new OperationFailure('VERSION_REVOKED', 'yanks', true, '重新核验')
  })
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'repair', operationId: id })
  await reportPluginBatchRepair(async () => {
    const original = opfile()!
    original.failureEvidence.excludedVersions.pkg.push('4')
    writeJson(activeManifest(root), original)
    archive(root, original)
    writeJson(join(root, 'config/frontend_config.json'), {
      initializedVersion: version,
      initializedEnvironment: { excludedVersions: { pkg: ['2', '3'], disk: ['1'] } },
      lastOnlinePluginBatch: { operationId: id, repreview: true },
    })
    gateOwner = null
    gatePolicy = null
    supervisorRunning = true
    return { success: true }
  })
  const choice = changed ? { ...selection, uninstalls: ['delta'] } : selection
  const next = (await invoke('preview', choice, id)) as PluginBatchSnapshot
  expect(next.phase).toBe('confirm')
  expect(next.operationId === id).toBe(!changed)
  const retry = io.plan.mock.calls.at(-1)![2] as StartupOperation
  expect(retry.failureEvidence.excludedVersions).toEqual({
    pkg: ['2', '3', '1', '4'],
    disk: ['1'],
    cached: ['1'],
  })
  await invoke('confirm', next.operationId, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'done', operationId: next.operationId })
})

it.each([false, true])('修复结案后只在重新确认时撤掉旧预览标记（改选=%s）', async changed => {
  const op = newOperation(version, version, undefined, false, {})
  op.kind = 'online_plugin_batch'
  op.status = 'needs_repair'
  op.pluginBatch = { selection }
  const file = join(root, 'config/frontend_config.json')
  writeJson(join(root, 'runtime-state/operations/history', op.operationId + '.json'), op)
  writeJson(file, {
    initializedVersion: version,
    lastOnlinePluginBatch: { operationId: op.operationId, repreview: true },
  })
  expect(await current()).toMatchObject({ phase: 'failed', operationId: op.operationId, selection })
  expect(trace).toEqual([])
  const choice = changed ? { ...selection, uninstalls: ['delta'] } : selection
  const next = (await invoke('preview', choice, op.operationId)) as PluginBatchSnapshot
  expect(next.phase).toBe('confirm')
  expect(next.operationId === op.operationId).toBe(!changed)
  if (changed) {
    await invoke('cancel', next.operationId)
    expect(await invoke('preview', choice, next.operationId)).toMatchObject({
      phase: 'confirm',
      operationId: next.operationId,
    })
  }
  expect(readJson(file)).toHaveProperty('lastOnlinePluginBatch.repreview', true)
  work = async () => {
    expect(readJson(file)).not.toHaveProperty('lastOnlinePluginBatch')
  }
  await invoke('confirm', next.operationId, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'done', operationId: next.operationId })
  if (changed)
    expect(
      readJson(join(root, 'runtime-state/operations/history', op.operationId + '.json'))
    ).toEqual(op)
})

it('在线结算写配置失败，受管后端拒绝退出仍保留本批写盘错误', async () => {
  const id = await preview()
  const storage = await import('./startupOperation')
  const save = storage.writeJson
  const config = join(root, 'config/frontend_config.json')
  const write = vi.spyOn(storage, 'writeJson').mockImplementation((file, value) => {
    if (file === config) throw Object.assign(new Error('test write failed'), { code: 'ENOSPC' })
    return save(file, value)
  })
  backend.stopForHandoff.mockRejectedValueOnce(new Error('quit_not_prepared'))
  try {
    await invoke('confirm', id, hash, 'wait')
    expect(await current()).toMatchObject({ phase: 'repair', operationId: id })
    expect(opfile()).toMatchObject({
      operationId: id,
      status: 'needs_repair',
      failureEvidence: { code: 'ENOSPC', failedStage: 'verifying_boot' },
    })
    expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
    expect(backend.stopForHandoff).toHaveBeenCalledOnce()
  } finally {
    write.mockRestore()
  }
})

it('结案后放行失败保留待确认状态，重启放行后才从同号记录发终态', async () => {
  const id = await preview()
  backend.activateAfterHandoff.mockRejectedValueOnce(new Error('fixture activation failed'))
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'repair', operationId: id })
  expect(opfile()).toMatchObject({ operationId: id, stage: 'completed', activationPending: true })
  await reportPluginBatchRepair(async () => ({ success: false }))
  expect(await current()).toMatchObject({ phase: 'repair', operationId: id })
  await reportPluginBatchRepair(async () => {
    const settled = opfile()!
    delete settled.activationPending
    writeJson(activeManifest(root), settled)
    archive(root, settled)
    supervisorRunning = true
    return { success: true }
  })
  expect(states.at(-1)).toMatchObject({ phase: 'done', operationId: id })
  expect(backend.startForHandoff).toHaveBeenCalledOnce()
})

it('相同操作号与锁不能替换已预览的清理清单', async () => {
  const id = await preview()
  await expect(invoke('confirm', id, hash, 'stop', 'sha256:' + '0'.repeat(64))).rejects.toThrow(
    '插件预览已变化'
  )
  expect(trace).not.toContain('change-drain/begin')
  await invoke('cancel', id)
})
it.each(['preview', 'check'] as const)(
  '取消挂起的只读 %s 请求，释放操作锁且不再推进',
  async blocked => {
    const control = backend.requestHandoffControl.getMockImplementation()!
    const waiting = vi.fn()
    backend.requestHandoffControl.mockImplementation(async (endpoint, body, signal) => {
      if (endpoint !== 'change-drain/lifecycle' || body?.action !== blocked)
        return control(endpoint, body, signal)
      waiting()
      if (!signal) throw new Error('缺少取消信号')
      return new Promise<Response>((_, reject) => {
        signal.throwIfAborted()
        signal.addEventListener('abort', () => reject(signal.reason), { once: true })
      })
    })
    const id = blocked === 'check' ? await preview() : undefined
    const running = id ? invoke('confirm', id, hash, 'wait') : invoke('preview', selection)
    await vi.waitFor(() => expect(waiting).toHaveBeenCalledOnce())
    await Promise.all([running, invoke('cancel', id)])
    expect((await current()).phase).toBe('cancelled')
    expect(states.filter(s => s.phase === 'confirm')).toHaveLength(id ? 1 : 0)
    expect(trace.includes('change-drain/abort')).toBe(!!id)
    expect(gateOwner).toBeNull()
    expect(trace).toContain('unlock')
    expect(prepare).not.toHaveBeenCalled()
    expect(trace).not.toContain('change-drain/backup')
    expect(backend.stopForUpgrade).not.toHaveBeenCalled()
  }
)

it('旧实例清理失败时整批回滚，绝不换入候选', async () => {
  const id = await preview()
  failLifecycle = true
  await invoke('confirm', id, hash, 'wait')
  expect(trace).not.toContain('swap')
  expect(trace).toContain('recover')
  expect(trace).toContain('boot:old')
  expect(await current()).toMatchObject({ phase: 'rolled_back', operationId: id })
})

it('确认重送共用环境操作，退出预留拒绝后仍不能解封或按取消结案', async () => {
  const id = await preview()
  backend.stopForUpgrade.mockRejectedValueOnce(
    new OperationFailure('CLOSE_REFUSED', 'close', true, 'change_not_drained', true)
  )
  environmentOperation.mockClear()
  const first = invoke('confirm', id, hash, 'wait')
  await Promise.all([first, invoke('confirm', id, hash, 'wait')])
  await invoke('confirm', id, hash, 'wait')
  await expect(invoke('confirm', id, hash, 'stop')).rejects.toThrow('插件预览已变化')
  expect(environmentOperation).toHaveBeenCalledOnce()
  expect(backend.stopForUpgrade).toHaveBeenCalledOnce()
  expect((await current()).phase).toBe('repair')
  expect(trace).not.toContain('change-drain/abort')
  expect(opfile()).toMatchObject({ status: 'needs_repair', stage: 'handoff_pending' })
})

it('归档期间登记取消，等确认备份结束才解封，绝不执行拆卸', async () => {
  const id = await preview()
  const control = backend.requestHandoffControl.getMockImplementation()!
  let finish!: () => void
  const response = new Promise<void>(resolve => {
    finish = resolve
  })
  backend.requestHandoffControl.mockImplementation(async (action, body) => {
    const result = await control(action, body)
    if (action === 'change-drain/backup') await response
    return result
  })
  const first = invoke('confirm', id, hash, 'wait')
  await vi.waitFor(() => expect(trace).toContain('change-drain/backup'))
  expect((await current()).phase).toBe('applying')
  const cancelled = invoke('cancel', id)
  expect(trace).not.toContain('change-drain/abort')
  const file = join(root, 'config/frontend_config.json')
  saveWindowState(file, { maximized: true })
  const duringBackup = readJson(file)
  finish()
  await Promise.all([first, cancelled])
  expect(duringBackup).not.toHaveProperty('UI')
  expect(readJson(file)).not.toHaveProperty('UI')
  saveWindowState(file, { maximized: false })
  expect(readJson(file)).toMatchObject({ UI: { maximized: false } })
  expect((await current()).phase).toBe('cancelled')
  expect(trace).toContain('change-drain/abort')
  expect(
    backend.requestHandoffControl.mock.calls.some(([, body]) => body?.action === 'execute')
  ).toBe(false)
  expect(backend.stopForUpgrade).not.toHaveBeenCalled()
})

it('旧 Runtime 不支持轮换时仍处理空间预检失败并恢复接单', async () => {
  const runtime = io.runtime.getMockImplementation()!
  io.runtime.mockImplementation(options => ({
    ...runtime(options),
    run: async () => ({
      success: true,
      hello: {
        capabilities: ['candidate.solve.v1', 'operation.handoff.v1', 'operation.lifecycle.v1'],
      },
    }),
  }))
  const id = await preview()
  const control = backend.requestHandoffControl.getMockImplementation()!
  backend.requestHandoffControl.mockImplementation(async (action, body) =>
    action === 'change-drain/backup'
      ? Response.json(
          {
            detail: {
              code: 'INSUFFICIENT_DISK_SPACE',
              message: '磁盘空间不足',
              canSafelyResume: true,
            },
          },
          { status: 507 }
        )
      : control(action, body)
  )
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toMatchObject({ phase: 'failed', message: '磁盘空间不足' })
  expect(trace).not.toContain('prune-backups')
  expect(trace).toContain('change-drain/abort')
  expect(backend.stopForUpgrade).not.toHaveBeenCalled()
  expect(opfile()).toBeUndefined()
})

it('备份回执超时保留原批次，既不解封也不执行插件变更', async () => {
  const id = await preview()
  const control = backend.requestHandoffControl.getMockImplementation()!
  backend.requestHandoffControl.mockImplementation(async (action, body) => {
    if (action === 'change-drain/backup') throw new DOMException('timeout', 'TimeoutError')
    return control(action, body)
  })
  await invoke('confirm', id, hash, 'wait')
  expect(await current()).toMatchObject({
    phase: 'repair',
    report: { code: 'BACKUP_TIMEOUT', stage: 'backing_up' },
  })
  expect(opfile()).toMatchObject({ status: 'needs_repair', stage: 'backing_up' })
  expect(trace).not.toContain('change-drain/abort')
  expect(
    backend.requestHandoffControl.mock.calls.some(([, body]) => body?.action === 'execute')
  ).toBe(false)
  expect(backend.stopForUpgrade).not.toHaveBeenCalled()
})

it('聚合刷盘失败需要修复，不能以准备失败解封', async () => {
  const id = await preview()
  const control = backend.requestHandoffControl.getMockImplementation()!
  backend.requestHandoffControl.mockImplementation(async (action, body) =>
    action === 'change-drain/backup'
      ? Response.json(
          { detail: { code: 'CONFIG_FLUSH_FAILED', canSafelyResume: false } },
          { status: 409 }
        )
      : control(action, body)
  )
  await invoke('confirm', id, hash, 'wait')
  expect((await current()).phase).toBe('repair')
  expect(opfile()).toMatchObject({
    status: 'needs_repair',
    failureEvidence: { code: 'CONFIG_FLUSH_FAILED' },
  })
  expect(trace).not.toContain('change-drain/abort')
})

it('整批回退后按回执区分已回退、失败和未执行，重开结果一致', async () => {
  const control = backend.requestHandoffControl.getMockImplementation()!
  const items = [
    { name: 'first', action: 'cascade', mounted: true, cleanup: [], uid: 'f' },
    { name: 'beta', action: 'reload', mounted: true, cleanup: [], uid: 'b' },
    { name: 'gamma', action: 'unload', mounted: false, cleanup: [], uid: 'g' },
    { name: 'alpha', action: 'install', mounted: false, cleanup: [], uid: null },
  ]
  backend.requestHandoffControl.mockImplementation(async (endpoint, body, signal) => {
    const response = await control(endpoint, body, signal)
    if (endpoint !== 'change-drain/lifecycle') return response
    const data = await response.json()
    if (body?.action !== 'execute') return Response.json({ ...data, items })
    data.items = [
      { name: 'first', action: 'cascade', status: 'done' },
      { name: 'beta', action: 'reload', status: 'failed' },
      { name: 'gamma', action: 'unload', status: 'pending', unloadHook: 'not_mounted' },
    ]
    writeJson(join(root, 'runtime-state', 'operations', body.operationId, 'lifecycle.json'), {
      ...data,
      postDigest: sha,
    })
    return Response.json(data)
  })
  const id = await preview()
  failLifecycle = true
  await invoke('confirm', id, hash, 'wait')
  const settled = await current()
  expect(settled).toMatchObject({
    phase: 'rolled_back',
    results: [
      { name: 'first', status: 'rolled_back' },
      { name: 'beta', status: 'failed' },
      { name: 'gamma', status: 'pending' },
      { name: 'alpha', status: 'pending' },
    ],
  })
  expect(settled.results?.[2]?.unloadHook).toBeUndefined()
  expect(
    backend.requestHandoffControl.mock.calls.find(([, body]) => body?.action === 'execute')?.[2]
  ).toBeUndefined()
  const reopen = () =>
    new PluginBatchService(
      io.launch,
      () => backend,
      () => version,
      vi.fn()
    ).status()
  expect(reopen()).toEqual(settled)
  // 中断或旧归档缺少执行回执时不能把未知状态当成已执行、未执行或已回退。
  const file = join(root, 'runtime-state', 'operations/history', id + '.json')
  const archived = readJson<StartupOperation>(file)!
  archived.pluginBatch!.results = [{ name: 'first', action: 'cascade', status: 'started' }]
  writeJson(file, archived)
  expect(reopen().results?.map(row => row.status)).toEqual([
    'unconfirmed',
    'unconfirmed',
    'unconfirmed',
    'pending',
  ])
})

it('混合批次合并卸载回执和验证后的实际版本，重新打开仍能看到同一结果', async () => {
  const control = backend.requestHandoffControl.getMockImplementation()!
  const items = [
    { name: 'alpha', action: 'install', mounted: false, cleanup: [], uid: null },
    { name: 'beta', action: 'reload', mounted: true, cleanup: [], uid: 'b', version: '1.0' },
    { name: 'gamma', action: 'unload', mounted: false, cleanup: [], uid: 'g', version: '1.0' },
  ]
  backend.requestHandoffControl.mockImplementation(async (action, body) => {
    const response = await control(action, body)
    if (action !== 'change-drain/lifecycle') return response
    const data = await response.json()
    if (body?.action === 'execute') {
      data.items = [
        { name: 'beta', action: 'reload', status: 'done' },
        { name: 'gamma', action: 'unload', status: 'done', unloadHook: 'not_mounted' },
      ]
      writeJson(join(root, 'runtime-state', 'operations', body.operationId, 'lifecycle.json'), {
        ...data,
        postDigest: sha,
      })
    } else data.items = items
    return Response.json(data)
  })
  const plan = io.plan.getMockImplementation()!
  io.plan.mockImplementationOnce(async (...args) => {
    const prepareCandidate = await plan(...args)
    return async () => {
      await prepareCandidate()
      args[2].candidate.pluginPins = [
        { packageName: 'alpha-pkg', version: '1.0' },
        { packageName: 'beta-pkg', version: '1.9' },
      ]
      return true
    }
  })
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  const expected = {
    phase: 'done',
    operationId: id,
    results: [
      { name: 'alpha', action: 'install', version: '1.0', status: 'done' },
      { name: 'beta', action: 'reload', version: '1.9', status: 'done' },
      { name: 'gamma', action: 'unload', version: null, status: 'done', unloadHook: 'not_mounted' },
    ],
  }
  expect(await current()).toMatchObject(expected)
  const reopened = new PluginBatchService(
    io.launch,
    () => backend,
    () => version,
    vi.fn()
  )
  expect(reopened.status()).toMatchObject(expected)
})

it('旧后端退出后备份空间不足，修复报告保留容量提示并停止换入', async () => {
  const id = await preview()
  const message = '预计需要 8.00 GiB，当前可用 2.00 GiB，请释放空间后重试'
  const backup = vi
    .spyOn(OperationHandoff.prototype, 'quiescentBackup')
    .mockRejectedValueOnce(
      new OperationFailure('INSUFFICIENT_DISK_SPACE', 'backup-quiescent', true, message)
    )
  try {
    await invoke('confirm', id, hash, 'wait')
    expect(await current()).toMatchObject({
      phase: 'repair',
      report: { code: 'INSUFFICIENT_DISK_SPACE', message },
    })
    expect(trace).not.toContain('swap')
  } finally {
    backup.mockRestore()
  }
})

it('replans after changing the preferred source, rather than reusing the old confirmation', async () => {
  const selectionWithSource = { ...selection, preferredPackageSource: 'aliyun' as const }
  const first = (await invoke('preview', selectionWithSource)) as PluginBatchSnapshot
  expect(first).toMatchObject({ phase: 'confirm', selection: selectionWithSource })
  const firstOp = io.plan.mock.calls.at(-1)![2] as StartupOperation
  expect(firstOp.pluginBatch?.selection).toEqual(selectionWithSource)
  await invoke('cancel', first.operationId)
  const next = (await invoke('preview', selection, first.operationId)) as PluginBatchSnapshot
  expect(next).toMatchObject({ phase: 'confirm', selection })
  expect(next.operationId).not.toBe(first.operationId)
  await invoke('cancel', next.operationId)
})
it('rejects an unknown package source before planning', async () => {
  await expect(
    invoke('preview', { ...selection, preferredPackageSource: 'https://example.invalid' })
  ).rejects.toThrow()
  expect(io.plan).not.toHaveBeenCalled()
})
