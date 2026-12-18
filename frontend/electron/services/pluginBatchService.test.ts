import { mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { registerAppUpdateHandlers } from '../ipc/appUpdateHandlers'
import { activeManifest, OperationFailure } from './operationHandoffService'
import type { PluginBatchSelection, PluginBatchSnapshot } from './runtime/pluginConflictReport'
import { PluginBatchService } from './pluginBatchService'
import { readJson, writeJson, type StartupOperation } from './startupOperation'

const io = vi.hoisted(() => ({
  commands: new Map<string, (...args: unknown[]) => unknown>(),
  runtime: vi.fn(),
  launch: vi.fn(),
  plan: vi.fn(),
  query: vi.fn(),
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
const backup = (id: string, verifiedAtStop = 'pending') => ({
  executor: 'python_online',
  directories: ['config', 'data', 'history'],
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
let failAbort: boolean
let drained: boolean
let trace: string[]
let states: PluginBatchSnapshot[]
let backend: ReturnType<typeof makeBackend>
let work: (() => Promise<void>) | undefined
let recoverBoot: boolean
const validate = vi.fn()
const prepare = vi.fn()
const environmentOperation = vi.fn((action: () => Promise<void>) => action())
const invoke = (channel: string, ...args: unknown[]) =>
  io.commands.get('plugin-batch:' + channel)!({}, ...args)
const current = () => (invoke('status') as { snapshot: PluginBatchSnapshot }).snapshot
const opfile = () => readJson<StartupOperation>(activeManifest(root))
const receipt = () => ({
  instanceId: 'same-backend',
  active: gateOwner !== null,
  leaseId: gateOwner ? 'same-lease' : null,
  ownerId: gateOwner,
  policy: gateOwner ? 'wait' : null,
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
      async (action: string, body?: { operationId: string; ownerId: string }) => {
        trace.push(action)
        if (action === 'change-drain/begin') gateOwner = body!.ownerId
        if (action === 'change-drain/abort') {
          if (failAbort) throw new Error('recovery receipt missing')
          gateOwner = null
          return Response.json({ instanceId: 'same-backend', releasedOwnerId: body!.ownerId })
        }
        if (action === 'change-drain/backup')
          return Response.json({ backup: backup(body!.operationId) })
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
          businessFailure: { code: 'CONFIG_MIGRATION', stage: 'config_migration' },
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
  vi.clearAllMocks()
  io.commands.clear()
  io.sender.mockReturnValue(true)
  supervisorRunning = true
  gateOwner = null
  failAbort = false
  drained = true
  recoverBoot = false
  work = undefined
  trace = []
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
      hello: { capabilities: ['candidate.solve.v1', 'operation.handoff.v1'] },
    }),
    acquireOperationLock: async () => async () => {
      trace.push('unlock')
    },
    hasActiveSessions: false,
    stop: async () => {},
    operation: async (command: string, id: string) => {
      trace.push(command)
      if (command === 'discard-candidate') {
        expect(opfile()?.status).toBe('needs_repair')
        expect(gateOwner).toBeNull()
        rmSync(join(root, 'runtime/candidates', id), { recursive: true, force: true })
      }
      const details =
        command === 'backup-quiescent'
          ? { oldBackendExited: true, backup: backup(id, 'rebacked_up') }
          : command === 'verify-takeover'
            ? { oldBackendExited: true }
            : command === 'swap'
              ? {
                  oldBackendExited: true,
                  nextStage: 'verifying_boot',
                  environmentDigest: sha,
                  preservedPrevious: { venv: 'previous' },
                }
              : command === 'recover'
                ? { recoveryResult: 'restored_previous', dataRestored: true }
                : { cleanupPending: false }
      return {
        success: true,
        exitCode: 0,
        protocolErrors: [],
        hello: { operationId: id, capabilities: ['operation.handoff.v1'] },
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
  vi.stubGlobal('fetch', async (url: URL, options: RequestInit) => {
    expect(url.href).toBe(local + '/api/plugin/batch-result')
    expect(JSON.parse(String(options.body)).operationId).toBe(opfile()!.operationId)
    trace.push('item-result')
    return Response.json([
      { pluginName: 'alpha', status: 'failed' },
      { pluginName: 'beta', status: 'disabled' },
      { pluginName: 'gamma', status: 'removed' },
    ])
  })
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
    ownsBackend: () => true,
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

it('从 IPC 应用混合批次，先封口、并行，再在线备份、停稳、换入与业务放行', async () => {
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(current()).toMatchObject({
    phase: 'done',
    operationId: id,
    items: [{ status: 'failed' }, { status: 'disabled' }, { status: 'removed' }],
  })
  expect(trace.filter(stage => stage !== 'change-drain')).toEqual([
    'change-drain/begin',
    'prepare',
    'revalidate',
    'change-drain/backup',
    'stop:old',
    'verify-takeover',
    'backup-quiescent',
    'swap',
    'boot:new',
    'item-result',
    'settle',
    'activate',
    'unlock',
  ])
  expect(opfile()).toBeUndefined()
  expect(
    readJson<StartupOperation>(join(root, 'runtime-state/operations/history', id + '.json'))
  ).toMatchObject({
    operationId: id,
    status: 'ready',
    backup: { verifiedAtStop: 'rebacked_up' },
    pluginBatch: { selection },
  })
  const afterRestart = new PluginBatchService(
    io.launch,
    () => backend as never,
    () => version,
    () => {}
  )
  expect(afterRestart.status()).toEqual(current())
})

it('业务启动失败时先停新实例，成套恢复后才启动旧实例', async () => {
  recoverBoot = true
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(current()).toMatchObject({ phase: 'rolled_back', operationId: id })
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
    expect(trace.includes('discard-candidate')).toBe(!fail)
    expect(current().phase).toBe(fail ? 'repair' : 'cancelled')
    expect(opfile()?.status).toBe(fail ? 'needs_repair' : undefined)
  }
)

it('核验发现基线变化时解封且要求同号重新确认，不取已失效的锁继续换入', async () => {
  validate.mockRejectedValueOnce(
    new OperationFailure('BASELINE_CHANGED', 'candidate.confirm', true, '配置已变化')
  )
  const id = await preview()
  await invoke('confirm', id, hash, 'wait')
  expect(current()).toMatchObject({
    phase: 'failed',
    operationId: id,
    report: { code: 'BASELINE_CHANGED' },
  })
  expect(trace).toContain('change-drain/abort')
  expect(trace).not.toContain('swap')
  const next = await invoke('preview', selection, id)
  expect(next).toMatchObject({ phase: 'confirm', operationId: id })
  await invoke('cancel', id)
})
