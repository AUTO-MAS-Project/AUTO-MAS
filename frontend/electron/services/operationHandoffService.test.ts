import { expect, it, vi } from 'vite-plus/test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { activeManifest, onlineBackup, OperationHandoff } from './operationHandoffService'
import type { RuntimeRunResult } from './runtime/client'
import { readStartupConflictReport } from './startupRecovery'

const fixture = JSON.parse(
  fs.readFileSync(
    new URL('../../../docs/fixtures/operation-handoff/online-batch-success.json', import.meta.url),
    'utf8'
  )
)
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

const id = fixture.operationId

it('keeps online backup scoped to the confirmed owner and instance', async () => {
  const request = { operationId: id, ownerId: 'operation:' + id, instanceId: 'drained' }
  const backup = { ...fixture.backup, verifiedAtStop: 'pending' }
  const control = vi.fn(async () => Response.json({ backup }))
  await expect(onlineBackup(request, control)).resolves.toEqual(backup)
  expect(control).toHaveBeenCalledWith('change-drain/backup', request)
  await expect(
    onlineBackup(request, async () =>
      Response.json(
        {
          detail: { code: 'BACKUP_PUBLICATION_FAILED', canSafelyResume: true },
        },
        { status: 500 }
      )
    )
  ).rejects.toMatchObject({ canSafelyResume: true })
})

it('uses actual data root and separates backup from swap until caller persists the receipt', async () => {
  const operation = vi
    .fn()
    .mockResolvedValueOnce(success({ oldBackendExited: true, backup: fixture.backup }))
    .mockResolvedValueOnce(success({ oldBackendExited: true, nextStage: 'verifying_boot' }))
  const handoff = new OperationHandoff({ operation }, '/app', '/user', id)
  await expect(handoff.quiescentBackup('online_plugin_batch')).resolves.toEqual(fixture.backup)
  expect(operation.mock.calls).toEqual([['backup-quiescent', id, '/user']])
  await expect(handoff.swap()).resolves.toMatchObject({ nextStage: 'verifying_boot' })
  expect(operation).toHaveBeenLastCalledWith('swap', id, '/user')
})

it('rejects an unrelated Runtime result and preserves retryable Runtime errors', async () => {
  const unrelated = success()
  unrelated.result.operationId = '01K9T1S000B2C3D4E5F6G7H8J9'
  const failure = success({ code: 'UV_EXEC_FAILED', retryable: true })
  const operation = vi
    .fn()
    .mockResolvedValueOnce(unrelated)
    .mockResolvedValueOnce({ ...failure, success: false })
  const handoff = new OperationHandoff({ operation }, '/app', '/user', id)
  await expect(handoff.swap()).rejects.toMatchObject({ code: 'HANDOFF_INVALID_RESULT' })
  await expect(handoff.swap()).rejects.toMatchObject({
    code: 'UV_EXEC_FAILED',
    retryable: true,
  })
})

it('reads a repair report with the frozen handoff fixtures and no backend', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'startup-report-'))
  const manifest = activeManifest(root)
  try {
    fs.mkdirSync(path.dirname(manifest), { recursive: true })
    const saveFixture = (name: string) =>
      fs.copyFileSync(
        new URL(`../../../docs/fixtures/operation-handoff/${name}.json`, import.meta.url),
        manifest
      )
    saveFixture('unsolvable')
    await expect(readStartupConflictReport(root)).resolves.toBeUndefined()
    const unsolvable = JSON.parse(fs.readFileSync(manifest, 'utf8'))
    fs.writeFileSync(
      manifest,
      JSON.stringify({ ...unsolvable, kind: 'existing_install_repair', status: 'needs_repair' })
    )
    const before = fs.readFileSync(manifest)
    await expect(readStartupConflictReport(root)).resolves.toMatchObject({
      outcome: 'unsolvable',
      stage: 'preparing',
      conflicts: [
        {
          packageName: 'auto-mas-plugin-mumu',
          installedVersion: '0.1.3',
          requirements: ['auto-mas-core==5.10.0b1'],
          reason: 'missing_version',
        },
      ],
    })
    expect(fs.readFileSync(manifest)).toEqual(before)
    const enriched = JSON.parse(before.toString('utf8'))
    Object.assign(enriched.failureEvidence.conflicts[0], {
      displayName: 'MuMu',
      requirements: ['auto-mas-core==5.10.0b1'],
      dependents: ['托管插件'],
      affectedData: { scripts: 2, plans: 1, games: 0 },
    })
    fs.writeFileSync(manifest, JSON.stringify(enriched))
    await expect(readStartupConflictReport(root)).resolves.toMatchObject({
      conflicts: [
        {
          displayName: 'MuMu',
          requirements: ['auto-mas-core==5.10.0b1'],
          dependents: ['托管插件'],
          affectedData: { scripts: 2, plans: 1, games: 0 },
        },
      ],
    })
    saveFixture('query-incomplete')
    await expect(readStartupConflictReport(root)).resolves.toMatchObject({
      outcome: 'query_incomplete',
      retryable: true,
      conflicts: [
        { packageName: 'auto-mas-plugin-mumu', revokedVersions: ['0.1.3'] },
        { packageName: 'auto-mas-plugin-maa', revokedVersions: ['0.1.9'] },
      ],
    })
    enriched.failureEvidence.outcome = 'startup_failed'
    enriched.failureEvidence.recoveryResult = 'retained_new_sdk_restored_data'
    fs.writeFileSync(manifest, JSON.stringify(enriched))
    await expect(readStartupConflictReport(root)).resolves.toMatchObject({
      outcome: 'failed',
      startupOutcome: 'startup_failed',
      recovery: 'retained_new_sdk_restored_data',
      conflicts: [expect.objectContaining({ reason: 'missing_version' })],
    })
    saveFixture('online-batch-success')
    await expect(readStartupConflictReport(root)).resolves.toBeUndefined()
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

it('checks the recovery manifest and leaves cleanup decisions to the caller', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-'))
  const manifest = activeManifest(root)
  try {
    fs.mkdirSync(path.dirname(manifest), { recursive: true })
    fs.writeFileSync(manifest, '{}')
    const operation = vi
      .fn()
      .mockResolvedValueOnce(
        success({ recoveryResult: 'restored_previous', restoreManifest: manifest })
      )
      .mockResolvedValueOnce(success({ cleanupPending: true }))
    const handoff = new OperationHandoff({ operation }, root, root, id)
    await expect(handoff.recover()).resolves.toMatchObject({ restoreManifest: manifest })
    await expect(handoff.settle()).resolves.toBe(true)
    expect(fs.readFileSync(manifest, 'utf8')).toBe('{}')
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

it('records only the verified failed hot-update commit and makes recovery retries idempotent', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-'))
  const manifest = activeManifest(root)
  const ledger = path.join(path.dirname(manifest), 'skipped-commits.json')
  const existing = 'a'.repeat(40)
  const failed = 'b'.repeat(40)
  try {
    fs.mkdirSync(path.dirname(manifest), { recursive: true })
    fs.writeFileSync(
      manifest,
      JSON.stringify({
        schemaVersion: 1,
        handoffProtocol: 1,
        operationId: id,
        kind: 'same_sdk_hot_update',
        stage: 'rolling_back',
        target: { targetSourceCommit: failed },
      })
    )
    fs.writeFileSync(ledger, JSON.stringify({ schemaVersion: 1, commits: [existing] }))
    const operation = vi
      .fn()
      .mockResolvedValue(
        success({
          recoveryResult: 'restored_previous',
          restoreManifest: manifest,
          skippedCommit: failed,
        })
      )
      .mockResolvedValueOnce(
        success({
          recoveryResult: 'restored_previous',
          restoreManifest: manifest,
          skippedCommit: existing,
        })
      )
    const handoff = new OperationHandoff({ operation }, root, root, id)
    await expect(handoff.recover()).rejects.toThrow('失败提交与热更记录不一致')
    expect(JSON.parse(fs.readFileSync(ledger, 'utf8')).commits).toEqual([existing])
    await handoff.recover()
    await handoff.recover()
    expect(JSON.parse(fs.readFileSync(ledger, 'utf8'))).toEqual({
      schemaVersion: 1,
      commits: [existing, failed],
    })
    const atLimit = JSON.stringify({ schemaVersion: 1, commits: [existing] }).padEnd(256 * 1024)
    fs.writeFileSync(ledger, atLimit)
    await expect(handoff.recover()).rejects.toThrow('热更跳过记录无效')
    expect(fs.readFileSync(ledger, 'utf8')).toBe(atLimit)
    fs.writeFileSync(ledger, 'broken')
    await expect(handoff.recover()).rejects.toThrow()
    expect(fs.readFileSync(ledger, 'utf8')).toBe('broken')
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})
