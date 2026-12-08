import { beforeEach, afterEach, expect, it, vi } from 'vite-plus/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { tmpdir } from 'node:os'
import {
  activeManifest,
  beginOperation,
  OperationFailure,
  runOperation,
  type HandoffHost,
} from './operationHandoffService'
import { patchConfigFile } from '../utils/configFile'
import type { RuntimeRunResult } from './runtime/client'

const fixture = JSON.parse(
  fs.readFileSync(
    new URL('../../../docs/fixtures/operation-handoff/online-batch-success.json', import.meta.url),
    'utf8'
  )
)
let root: string
beforeEach(() => {
  root = fs.mkdtempSync(path.join(tmpdir(), 'operation-test-'))
})
afterEach(() => fs.rmSync(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 }))

function success(details: Record<string, unknown> = {}): RuntimeRunResult {
  const common = {
    operationId: fixture.operationId,
    sequence: 1,
    timestamp: new Date().toISOString(),
    protocol: 1,
  }
  return {
    success: true,
    exitCode: 0,
    code: 'OK',
    protocolErrors: [],
    signal: null,
    argv: [],
    durationMs: 1,
    stderr: '',
    events: [],
    warnings: [],
    errors: [],
    recentLogs: [],
    logs: {},
    hello: {
      ...common,
      type: 'hello',
      command: 'operation',
      runtimeVersion: 'test',
      capabilities: ['operation.handoff.v1'],
    },
    result: {
      ...common,
      type: 'result',
      success: true,
      code: 'OK',
      stage: 'operation',
      status: 'succeeded',
      message: '',
      retryable: false,
      remediation: [],
      details,
    },
  }
}

function setup(stage = 'backing_up', extra = {}) {
  const appRoot = path.join(root, 'app')
  const dataRoot = path.join(root, 'user')
  const file = activeManifest(appRoot)
  const a = { ...structuredClone(fixture), stage, status: 'in_progress', ...extra }
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, JSON.stringify(a))
  const runtime = {
    run: vi.fn(async () => success()),
    operation: vi.fn(async (cmd: string) => {
      switch (cmd) {
        case 'verify-takeover':
          return success({ oldBackendExited: true })
        case 'backup-quiescent':
          return success({ backup: fixture.backup })
        case 'swap':
          return success({
            oldBackendExited: true,
            nextStage: 'verifying_boot',
            preservedPrevious: fixture.preservedPrevious,
          })
        case 'settle':
          return success({ cleanupPending: false })
        default:
          return success({
            recoveryResult: 'restored_previous',
            restoreManifest: file,
            skippedCommit: fixture.target.targetSourceCommit,
          })
      }
    }),
  }
  const host = {
    appRoot,
    dataRoot,
    version: fixture.target.appVersion,
    runtime,
    online: false,
    backendPid: fixture.processHandoff.oldBackend.pid,
    control: vi.fn(async (endpoint: string) => {
      let result = {}
      if (endpoint === 'health') result = { capabilities: { operationOnlineBackup: 1 } }
      if (endpoint === 'change-drain/abort') result = { active: false, ownerId: null }
      if (endpoint === 'change-drain/begin')
        result = {
          active: true,
          isDrained: true,
          stopError: null,
          ownerId: 'operation:' + a.operationId,
          instanceId: 'instance',
        }
      if (endpoint === 'change-drain/backup') {
        expect(() =>
          patchConfigFile(path.join(dataRoot, 'config', 'frontend_config.json'), { theme: 'dark' })
        ).toThrow()
        result = { backup: { ...fixture.backup, verifiedAtStop: 'pending' } }
      }
      return Response.json(result)
    }),
    shutdown: vi.fn(async () => {}),
    start: vi.fn(async (_env: NodeJS.ProcessEnv) => ({ success: true })),
    progress: vi.fn(),
  } satisfies HandoffHost
  const history = path.join(path.dirname(file), 'history', fixture.operationId + '.json')
  return { host, file, history, a }
}

it('drains, blocks frontend saves, closes, verifies, swaps and archives after readiness', async () => {
  const { host, file, history } = setup()
  host.online = true
  expect((await runOperation(host)).success).toBe(true)
  expect(host.control.mock.calls.map(x => x[0])).toEqual([
    'health',
    'change-drain/begin',
    'change-drain/backup',
    'close',
  ])
  expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual([
    'verify-takeover',
    'backup-quiescent',
    'swap',
    'settle',
  ])
  expect(host.shutdown).toHaveBeenCalledOnce()
  expect(fs.existsSync(file)).toBe(false)
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('ready')
})

it('allows frontend config writes during drain and blocks them during backup', async () => {
  const { host } = setup()
  host.online = true
  const config = path.join(host.dataRoot, 'config', 'frontend_config.json')
  const base = host.control.getMockImplementation()!
  host.control.mockImplementation(async endpoint => {
    if (endpoint === 'change-drain/begin') {
      patchConfigFile(config, { duringDrain: true })
      expect(JSON.parse(fs.readFileSync(config, 'utf8')).duringDrain).toBe(true)
    }
    if (endpoint === 'change-drain/backup') {
      const before = fs.readFileSync(config, 'utf8')
      expect(() => patchConfigFile(config, { duringBackup: true })).toThrow('环境备份进行中')
      expect(fs.readFileSync(config, 'utf8')).toBe(before)
    }
    return base(endpoint)
  })
  expect((await runOperation(host)).success).toBe(true)
})

it('records a forced shutdown and never proceeds to backup verification', async () => {
  const { host, file } = setup()
  host.online = true
  host.shutdown.mockRejectedValueOnce(
    new OperationFailure('BACKEND_FORCE_TERMINATED', 'backend.shutdown', false, '强制终止')
  )
  expect(await runOperation(host)).toMatchObject({
    success: false,
    code: 'BACKEND_FORCE_TERMINATED',
    failedStage: 'backend.shutdown',
  })
  expect(JSON.parse(fs.readFileSync(file, 'utf8')).stage).toBe('handoff_pending')
  expect(host.runtime.operation).not.toHaveBeenCalled()
  expect(host.start).not.toHaveBeenCalled()
})

it.each([true, false])(
  'rebacks an invalid archive only with an untouched baseline, safe=%s',
  async safe => {
    const { host } = setup('swapping')
    const code = safe ? 'BACKUP_INVALID_BEFORE_SWAP' : 'BACKUP_INVALID'
    const failure = success({ code, failedStage: 'verify-takeover', retryable: safe })
    host.runtime.operation.mockResolvedValueOnce({ ...failure, success: false })
    expect((await runOperation(host)).success).toBe(safe)
    expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual(
      safe ? ['verify-takeover', 'backup-quiescent', 'swap', 'settle'] : ['verify-takeover']
    )
  }
)

it.each([true, false])('routes online failure with canSafelyResume=%s', async safe => {
  const { host, file, history } = setup()
  host.online = true
  const base = host.control.getMockImplementation()!
  host.control.mockImplementation(endpoint =>
    endpoint === 'change-drain/backup'
      ? Promise.resolve(
          Response.json(
            { detail: { code: 'FLUSH_FAILED', canSafelyResume: safe } },
            { status: 500 }
          )
        )
      : base(endpoint)
  )
  expect((await runOperation(host)).success).toBe(false)
  expect(host.shutdown).not.toHaveBeenCalled()
  expect(fs.existsSync(history)).toBe(safe)
  expect(JSON.parse(fs.readFileSync(safe ? history : file, 'utf8')).status).toBe(
    safe ? 'cancelled' : 'needs_repair'
  )
})

it('retries settle without reverting ready business', async () => {
  const { host, file, history } = setup('completed', { status: 'ready' })
  host.runtime.operation.mockResolvedValueOnce(success({ cleanupPending: true }))
  expect((await runOperation(host)).success).toBe(true)
  expect(fs.existsSync(file)).toBe(true)
  expect((await runOperation(host)).success).toBe(true)
  expect(fs.existsSync(history)).toBe(true)
  expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual(['settle', 'settle'])
})

it('rejects a new operation for a previously rolled back hot update', () => {
  const { host, file, a } = setup('preparing', { kind: 'same_sdk_hot_update' })
  fs.unlinkSync(file)
  fs.writeFileSync(
    path.join(path.dirname(file), 'skipped-commits.json'),
    JSON.stringify([a.target.targetSourceCommit])
  )
  expect(() => beginOperation(host.appRoot, a)).toThrow('该热更提交已回退')
  expect(fs.existsSync(file)).toBe(false)
})

it('recovers interrupted verification with one skipped SHA and the active manifest', async () => {
  const { host, file } = setup('verifying_boot', { kind: 'same_sdk_hot_update' })
  const skipped = path.join(path.dirname(file), 'skipped-commits.json')
  fs.writeFileSync(skipped, JSON.stringify([fixture.target.targetSourceCommit]))
  expect((await runOperation(host)).success).toBe(true)
  expect(host.start).toHaveBeenCalledWith(
    expect.objectContaining({
      AUTO_MAS_START_REASON: 'update_restart',
      AUTO_MAS_RESTORE_MANIFEST: file,
    }),
    true
  )
  expect(JSON.parse(fs.readFileSync(skipped, 'utf8'))).toEqual([fixture.target.targetSourceCommit])
})

it('requires installer completion before full-upgrade swap and reuses the preserved record', async () => {
  const { host, file } = setup('swapping', { kind: 'full_upgrade' })
  const original = fs.readFileSync(file)
  expect(await runOperation(host)).toMatchObject({ success: false, code: 'INSTALLER_INCOMPLETE' })
  expect(fs.readFileSync(file)).toEqual(original)
  expect(host.runtime.operation).not.toHaveBeenCalled()
  expect(
    (
      await runOperation({
        ...host,
        verifyInstalledTarget: async version => version === host.version,
      })
    ).success
  ).toBe(true)
})

it('routes full-package failure to offline repair after Runtime restores data', async () => {
  const { host, file } = setup('verifying_boot', { kind: 'full_upgrade' })
  host.runtime.operation.mockResolvedValueOnce(
    success({ recoveryResult: 'retained_new_sdk_restored_data' })
  )
  expect(await runOperation(host)).toMatchObject({
    success: false,
    recoveryResult: 'retained_new_sdk_restored_data',
    failedStage: 'verifying_boot',
  })
  expect(host.start).not.toHaveBeenCalled()
  expect(JSON.parse(fs.readFileSync(file, 'utf8')).status).toBe('needs_repair')
})

it('preserves first_run boot failure without rolling back to nonexistent backup', async () => {
  const { host, file } = setup('swapping', {
    kind: 'first_run',
    backup: {
      executor: 'none',
      backupId: null,
      archivePath: null,
      archiveSha256: null,
      directories: ['config', 'data', 'history'],
      completedAt: null,
      verifiedAtStop: 'not_needed',
      restoreRequiredBeforeConfigLoad: false,
    },
  })
  host.runtime.operation.mockResolvedValueOnce(
    success({ oldBackendExited: true, nextStage: 'verifying_boot' })
  )
  host.start.mockResolvedValueOnce({
    success: false,
    code: 'PLUGIN_BOOT_FAILED',
    error: 'boot failed',
  })
  expect(await runOperation(host)).toMatchObject({
    success: false,
    failedStage: 'verifying_boot',
    code: 'PLUGIN_BOOT_FAILED',
    recoveryResult: 'repair_required',
  })
  expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual(['verify-takeover'])
  expect(JSON.parse(fs.readFileSync(file, 'utf8')).status).toBe('needs_repair')
})

it('keeps swapping resumable after retryable DIRECTORY_OCCUPIED failure', async () => {
  const { host, file, history } = setup('swapping')
  const occupied = success({ code: 'DIRECTORY_OCCUPIED', failedStage: 'swap', retryable: true })
  occupied.success = false
  occupied.code = 'DIRECTORY_OCCUPIED'
  host.runtime.operation.mockResolvedValueOnce(occupied)
  expect(await runOperation(host)).toMatchObject({
    success: false,
    code: 'DIRECTORY_OCCUPIED',
    retryable: true,
  })
  expect(JSON.parse(fs.readFileSync(file, 'utf8')).status).toBe('in_progress')
  expect((await runOperation(host)).success).toBe(true)
  expect(fs.existsSync(history)).toBe(true)
})

it('keeps swapping checkpoint after result loss and starts only after replay returns verification', async () => {
  const { host, file, history } = setup('swapping')
  host.runtime.operation
    .mockResolvedValueOnce(success({ oldBackendExited: true }))
    .mockRejectedValueOnce(new Error('EOF'))
    .mockResolvedValueOnce(
      success({
        nextStage: 'verifying_boot',
        oldBackendExited: true,
        preservedPrevious: fixture.preservedPrevious,
      })
    )
  expect(await runOperation(host)).toMatchObject({ success: false, code: 'HANDOFF_RESULT_MISSING' })
  expect(JSON.parse(fs.readFileSync(file, 'utf8'))).toMatchObject({
    status: 'in_progress',
    stage: 'swapping',
  })
  expect(host.start).not.toHaveBeenCalled()
  expect((await runOperation(host)).success).toBe(true)
  expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual([
    'verify-takeover',
    'swap',
    'verify-takeover',
    'settle',
  ])
  expect(host.start).toHaveBeenCalledOnce()
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).failureEvidence.outcome).toBe('none')
})

it('checks the operation id and refuses to boot on a different result', async () => {
  const { host, file } = setup('swapping')
  const unrelated = success({
    oldBackendExited: true,
    nextStage: 'verifying_boot',
    preservedPrevious: fixture.preservedPrevious,
  })
  unrelated.result.operationId = '01K9T1S000B2C3D4E5F6G7H8J9'
  host.runtime.operation.mockResolvedValue(unrelated)
  expect(await runOperation(host)).toMatchObject({ success: false, code: 'HANDOFF_INVALID_RESULT' })
  expect(host.start).not.toHaveBeenCalled()
  expect(JSON.parse(fs.readFileSync(file, 'utf8')).status).toBe('needs_repair')
})

it.each([true, false])(
  'downgrades to quiescent backup when online backup is unsupported, gate=%s',
  async supportedGate => {
    const { host } = setup()
    host.online = true
    const control = host.control.getMockImplementation()!
    host.control.mockImplementation(endpoint => {
      if (endpoint === 'health')
        return Promise.resolve(Response.json({ capabilities: { operationPreConfigRestore: 1 } }))
      if (endpoint === 'change-drain/begin' && !supportedGate)
        return Promise.resolve(new Response(null, { status: 404 }))
      return control(endpoint)
    })
    expect((await runOperation(host)).success).toBe(true)
    expect(host.control.mock.calls.map(x => x[0])).not.toContain('change-drain/backup')
    expect(host.shutdown).toHaveBeenCalledWith(true)
    expect(host.progress).toHaveBeenCalledOnce()
    expect(host.start.mock.calls[0][0].AUTO_MAS_START_REASON).toBe(
      supportedGate ? 'update_restart' : 'normal'
    )
  }
)

it('preserves exact Runtime failure details for repair', async () => {
  const { host, file } = setup('swapping')
  const err = success({ code: 'REVOKED_VERSION', failedStage: 'swap', retryable: false })
  err.success = false
  err.code = 'UPDATE_STATE_AMBIGUOUS'
  err.result.retryable = true
  host.runtime.operation.mockResolvedValue(err)
  expect(await runOperation(host)).toMatchObject({
    success: false,
    code: 'REVOKED_VERSION',
    retryable: false,
  })
  expect(host.start).not.toHaveBeenCalled()
  expect(JSON.parse(fs.readFileSync(file, 'utf8')).failureEvidence).toMatchObject({
    outcome: 'swap_failed',
    failedStage: 'swap',
    recoveryResult: 'repair_required',
  })
})

it('checks downgrade before rewriting active or calling runtime', async () => {
  const { host, file } = setup('verifying_boot')
  const original = fs.readFileSync(file)
  patchConfigFile(path.join(host.dataRoot, 'config', 'frontend_config.json'), {
    initializedVersion: 'v10.0.0',
  })
  await expect(runOperation(host)).rejects.toThrow('上次成功版本')
  expect(host.runtime.run).not.toHaveBeenCalled()
  expect(fs.readFileSync(file)).toEqual(original)
})

it('fails closed without rewriting unknown protocol or colliding operations', async () => {
  const { host, file, a } = setup('backing_up', { handoffProtocol: 2 })
  const original = fs.readFileSync(file)
  await expect(runOperation(host)).rejects.toThrow()
  expect(() => beginOperation(host.appRoot, { ...a, handoffProtocol: 1 })).toThrow()
  expect(fs.readFileSync(file)).toEqual(original)
  expect(host.runtime.operation).not.toHaveBeenCalled()
})

it('aborts change gate and cancels operation when waiting for drain times out', async () => {
  const { host, file, history } = setup('draining_and_preparing')
  host.online = true
  const base = host.control.getMockImplementation()!
  host.control.mockImplementation(endpoint => {
    if (endpoint === 'change-drain/begin' || endpoint === 'change-drain') {
      return Promise.resolve(
        Response.json({
          active: true,
          ownerId: 'operation:' + fixture.operationId,
          instanceId: 'inst-1',
          isDrained: false,
          stopError: null,
        })
      )
    }
    return base(endpoint)
  })
  expect(await runOperation({ ...host, drainTimeoutMs: 0 })).toMatchObject({
    success: false,
    code: 'CHANGE_DRAIN_FAILED',
  })
  expect(host.control.mock.calls.map(x => x[0])).toContain('change-drain/abort')
  expect(host.shutdown).not.toHaveBeenCalled()
  expect(fs.existsSync(file)).toBe(false)
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('cancelled')
})

it('cancels drain polling immediately on abort signal and restores change gate', async () => {
  const { host, file, history } = setup('draining_and_preparing')
  host.online = true
  const controller = new AbortController()
  const base = host.control.getMockImplementation()!
  host.control.mockImplementation(endpoint => {
    if (endpoint === 'change-drain/begin' || endpoint === 'change-drain') {
      setTimeout(() => controller.abort(), 15)
      return Promise.resolve(
        Response.json({
          active: true,
          ownerId: 'operation:' + fixture.operationId,
          instanceId: 'inst-1',
          isDrained: false,
          stopError: null,
        })
      )
    }
    return base(endpoint)
  })
  const startedAt = Date.now()
  expect(
    await runOperation({ ...host, drainTimeoutMs: 60_000, signal: controller.signal })
  ).toMatchObject({
    success: false,
    code: 'OPERATION_CANCELLED',
  })
  expect(Date.now() - startedAt).toBeLessThan(2000)
  expect(host.control.mock.calls.map(x => x[0])).toContain('change-drain/abort')
  expect(host.shutdown).not.toHaveBeenCalled()
  expect(fs.existsSync(file)).toBe(false)
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('cancelled')
})

it('preserves completed rolled_back checkpoint when archival fails', async () => {
  const { host, file, history } = setup('verifying_boot')
  host.start.mockResolvedValueOnce({ success: true })
  const historyDir = path.dirname(history)
  fs.mkdirSync(path.dirname(historyDir), { recursive: true })
  // Create a regular file at history path so archive() fails with ENOTDIR/EEXIST
  fs.writeFileSync(historyDir, 'blocked')
  const res = await runOperation(host)
  expect(res).toMatchObject({ success: true, cleanupPending: true })
  expect(JSON.parse(fs.readFileSync(file, 'utf8'))).toMatchObject({
    stage: 'completed',
    status: 'rolled_back',
  })
  // Cold restart while archival is still obstructed must still request backend startup
  expect(await runOperation(host)).toMatchObject({
    success: true,
    cleanupPending: true,
    needsStart: true,
  })
  // Once obstruction clears, retrying runOperation archives cleanly without needs_repair
  fs.rmSync(historyDir, { force: true })
  expect(await runOperation(host)).toMatchObject({ success: true, needsStart: true })
  expect(fs.existsSync(file)).toBe(false)
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('rolled_back')
})

it('cancels rejected online operation before change-drain without blocking next startup', async () => {
  const { host, file, history } = setup('draining_and_preparing')
  host.online = true
  host.runtime.run.mockResolvedValueOnce({
    ...success(),
    hello: { capabilities: [] },
  })
  expect(await runOperation(host)).toMatchObject({
    success: false,
    code: 'HANDOFF_UNSUPPORTED',
  })
  expect(host.control).not.toHaveBeenCalled()
  expect(host.shutdown).not.toHaveBeenCalled()
  expect(fs.existsSync(file)).toBe(false)
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('cancelled')
})

it('reconciles in-flight change-drain/begin abort without entering needs_repair', async () => {
  for (const mode of ['opened', 'unopened', 'unreachable'] as const) {
    const { host, file, history } = setup('draining_and_preparing')
    host.online = true
    const controller = new AbortController()
    const base = host.control.getMockImplementation()!
    host.control.mockImplementation(endpoint => {
      if (endpoint === 'change-drain/begin') {
        controller.abort()
        return Promise.reject(new DOMException('aborted', 'AbortError'))
      }
      if (endpoint === 'change-drain') {
        if (mode === 'unreachable') return Promise.reject(new Error('conn refused'))
        return Promise.resolve(
          Response.json({
            active: mode === 'opened',
            ownerId: mode === 'opened' ? 'operation:' + fixture.operationId : null,
            instanceId: 'inst-1',
            isDrained: false,
            stopError: null,
          })
        )
      }
      return base(endpoint)
    })
    expect(await runOperation({ ...host, signal: controller.signal })).toMatchObject({
      success: false,
      code: 'OPERATION_CANCELLED',
    })
    const calls = host.control.mock.calls.map(x => x[0])
    expect(calls.filter(call => call === 'change-drain')).toHaveLength(1)
    if (mode === 'opened') {
      expect(calls).toContain('change-drain/abort')
      expect(fs.existsSync(file)).toBe(false)
      expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('cancelled')
    } else if (mode === 'unopened') {
      expect(calls).not.toContain('change-drain/abort')
      expect(fs.existsSync(file)).toBe(false)
      expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('cancelled')
    } else {
      expect(calls).not.toContain('change-drain/abort')
      expect(JSON.parse(fs.readFileSync(file, 'utf8'))).toMatchObject({
        stage: 'draining_and_preparing',
        status: 'in_progress',
      })
      expect(await runOperation({ ...host, online: false })).toMatchObject({
        success: true,
        needsStart: true,
      })
      expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual([
        'verify-takeover',
        'settle',
      ])
      expect(fs.existsSync(file)).toBe(false)
      expect(JSON.parse(fs.readFileSync(history, 'utf8'))).toMatchObject({
        stage: 'completed',
        status: 'cancelled',
      })
    }
  }
})

it('waits for old backend exit before cancelling a cold preparing operation', async () => {
  const { host, file, history } = setup('preparing', { candidate: null })
  host.runtime.operation.mockResolvedValueOnce(success({ oldBackendExited: false }))
  expect(await runOperation(host)).toMatchObject({
    success: false,
    code: 'BACKEND_EXIT_UNCONFIRMED',
    retryable: true,
  })
  expect(JSON.parse(fs.readFileSync(file, 'utf8'))).toMatchObject({
    stage: 'preparing',
    status: 'in_progress',
  })
  expect(fs.existsSync(history)).toBe(false)

  expect(await runOperation(host)).toMatchObject({ success: true, needsStart: true })
  expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual([
    'verify-takeover',
    'verify-takeover',
  ])
  expect(JSON.parse(fs.readFileSync(history, 'utf8')).status).toBe('cancelled')
})

it('resumes an interrupted online backup on the next cold start', async () => {
  const { host, file, history } = setup('draining_and_preparing')
  const controller = new AbortController()
  const base = host.control.getMockImplementation()!
  host.control.mockImplementation(endpoint => {
    if (endpoint === 'change-drain/backup') {
      controller.abort()
      return Promise.reject(new DOMException('aborted', 'AbortError'))
    }
    return base(endpoint)
  })
  expect(await runOperation({ ...host, online: true, signal: controller.signal })).toMatchObject({
    success: false,
    code: 'OPERATION_CANCELLED',
    failedStage: 'backing_up',
  })
  expect(JSON.parse(fs.readFileSync(file, 'utf8'))).toMatchObject({
    stage: 'backing_up',
    status: 'in_progress',
  })
  expect(fs.existsSync(history)).toBe(false)
  expect(host.shutdown).not.toHaveBeenCalled()
  expect(host.runtime.operation).not.toHaveBeenCalled()

  expect(await runOperation({ ...host, online: false })).toMatchObject({ success: true })
  expect(host.runtime.operation.mock.calls.map(x => x[0])).toEqual([
    'verify-takeover',
    'backup-quiescent',
    'swap',
    'settle',
  ])
  expect(host.start).toHaveBeenCalledOnce()
  expect(fs.existsSync(file)).toBe(false)
  expect(JSON.parse(fs.readFileSync(history, 'utf8'))).toMatchObject({
    stage: 'completed',
    status: 'ready',
  })
})
