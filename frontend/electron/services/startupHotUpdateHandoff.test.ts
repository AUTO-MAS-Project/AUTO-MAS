import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { createHash } from 'node:crypto'
import {
  createHandoffRuntime,
  handoffFixture,
  startupFixture,
  withOperationLease,
  writeBackupArchive,
  success,
  id,
} from '../../tests/startupHandoff'
import type { RuntimeRunResult } from './runtime/client'
import {
  applyPreparedHotUpdate,
  checkStartupHandoff,
  readStartupConflictReport,
  recoverInterruptedInstallation,
  recoverInterruptedChange,
  resumeInterruptedCandidateSwap,
  settleStartupHandoff,
} from './startupRecovery'

const previousOwner = vi.hoisted(() => ({ alive: vi.fn(async () => false) }))
const revocation = vi.hoisted(() => ({
  read: vi.fn(),
  baseline: vi.fn(),
  input: vi.fn(),
}))
vi.mock('./updateStaging', () => ({ isPreviousHandoffOwnerAlive: previousOwner.alive }))
vi.mock('./runtime/solverInputPreview', async original => ({
  ...(await original<typeof import('./runtime/solverInputPreview')>()),
  readReleaseMetadata: revocation.read,
  readHotUpdateBaseline: revocation.baseline,
  readSolverInputPreview: revocation.input,
}))

beforeEach(() => {
  revocation.read.mockReset()
  revocation.baseline.mockReset()
  revocation.input.mockReset()
})

const fixture = handoffFixture('online-batch-success')
describe('热更与中断恢复', () => {
  it.each([
    'ready',
    'boot-failed',
    'baseline-drift',
    'revoked',
    'bad-lock',
    'backup-race',
    'swap-unconfirmed',
    'swap-occupied',
  ] as const)('同 SDK 候选在真实检查点顺序下接管（%s）', async scenario => {
    const { root, active, config, read, backend } = startupFixture()
    const cases = handoffFixture('interrupted-handoff').cases
    const record = cases.baselineDrifted.record
    const op = record.operationId
    const appVersion = record.target.appVersion
    record.baseline.revocationSnapshotDigest =
      'sha256:' + createHash('sha256').update('[]').digest('hex')
    record.userDecisions = { confirmedAt: '2026-12-07T02:50:30Z', confirmedUninstalls: [] }
    record.processHandoff = fixture.processHandoff
    const revision = JSON.stringify(record)
    function receipt(details: Record<string, unknown>) {
      const run = success(details)
      run.hello.operationId = op
      run.result.operationId = op
      return run
    }
    fs.writeFileSync(active, revision)
    const selected = await checkStartupHandoff(root, appVersion, appVersion)
    expect(selected?.checkpoint).toEqual({ operationId: op, revision })
    const current = {
      sdkVersion: record.baseline.sdkVersion,
      installedPluginsDigest:
        scenario === 'baseline-drift' ? 'changed' : record.baseline.installedPluginsDigest,
      packages: new Map([['old-plugin', 'old']]),
    }
    revocation.baseline.mockResolvedValueOnce(current)
    if (
      ['ready', 'boot-failed', 'backup-race', 'swap-unconfirmed', 'swap-occupied'].includes(
        scenario
      )
    ) {
      revocation.baseline.mockResolvedValueOnce(
        scenario === 'backup-race' ? { ...current, installedPluginsDigest: 'changed' } : current
      )
    }
    if (!['baseline-drift', 'bad-lock'].includes(scenario)) {
      revocation.read.mockImplementationOnce(async (_, metadata, options) => {
        expect(options.requestedInstalls).toEqual([
          { pluginName: 'old', packageName: 'old-plugin', version: '2' },
        ])
        metadata.yanksStatus = scenario === 'revoked' ? 'yanked' : 'ok'
        if (scenario === 'revoked') metadata.excludedVersions['old-plugin'] = ['2']
      })
    }
    const backupZip = writeBackupArchive(root, op, 'old-hot-registry')
    if (scenario === 'boot-failed')
      revocation.read.mockImplementationOnce(async (_, metadata, options) => {
        expect(options.checkYanks).toBe(true)
        expect(typeof options.registryPath).toBe('string')
        expect(fs.readFileSync(options.registryPath!, 'utf8')).toBe('old-hot-registry')
        metadata.yanksStatus = 'ok'
      })
    const operation = vi.fn(async (command: string) => {
      const stage = read().stage
      switch (command) {
        case 'verify-takeover':
          return receipt({
            oldBackendExited: true,
            venvDir: `runtime/previous/${op}/venv`,
            sourceDir: `runtime/previous/${op}/repo`,
          })
        case 'backup-quiescent':
          expect(stage).toBe('backing_up')
          return receipt({
            oldBackendExited: true,
            backup: {
              ...fixture.backup,
              ...backupZip,
              verifiedAtStop: 'reused',
              restoreRequiredBeforeConfigLoad: true,
            },
          })
        case 'swap':
          expect(stage).toBe('swapping')
          if (scenario === 'swap-occupied')
            return {
              ...receipt({ code: 'DIRECTORY_OCCUPIED', retryable: true }),
              success: false,
              exitCode: 1,
            }
          return receipt({
            oldBackendExited: true,
            nextStage: 'verifying_boot',
            preservedPrevious:
              scenario === 'swap-unconfirmed'
                ? undefined
                : {
                    venvDir: `runtime/previous/${op}/venv`,
                    sourceDir: `runtime/previous/${op}/repo`,
                  },
          })
        case 'settle':
          expect(stage).toBe('completed')
          return receipt({ cleanupPending: false })
        case 'recover':
          expect(stage).toBe('rolling_back')
          return receipt({
            restoreManifest: active,
            skippedCommit: record.target.targetSourceCommit,
            recoveryResult: 'restored_previous',
          })
        default:
          throw new Error(command)
      }
    })
    const runtime = {
      operation,
      withOperationLease,
      run: vi.fn(async () =>
        receipt({ healthy: true, version: appVersion, commit: record.baseline.sourceCommit })
      ),
      baselineDigest: vi.fn(async () =>
        receipt({ environmentDigest: record.baseline.environmentDigest })
      ),
      verifyCandidate: vi.fn(async () =>
        receipt({
          operationId: op,
          verified: true,
          candidateDigest: record.candidate.candidateDigest,
          lockSha256: scenario === 'bad-lock' ? 'bad' : record.lock.sha256,
          targetSourceCommit: record.target.targetSourceCommit,
          stagedSourceDir: record.candidate.stagedSourceDir,
          sdkVersion: record.target.sdkVersion,
          platform: record.target.platform,
          pythonVersion: record.target.pythonVersion,
          wheels: [{ package: 'old-plugin', version: '2' }],
        })
      ),
    }
    backend.startForHandoff.mockImplementation(async () => {
      expect(read().stage).toBe('verifying_boot')
      return { success: scenario !== 'boot-failed' }
    })
    backend.activateAfterHandoff.mockImplementation(async () => {
      expect(fs.existsSync(active)).toBe(false)
    })
    if (scenario === 'boot-failed')
      backend.startForHandoff
        .mockImplementationOnce(async () => ({ success: false }))
        .mockImplementationOnce(async () => {
          expect(read().stage).toBe('rolling_back')
          return { success: true }
        })
    const result = applyPreparedHotUpdate(
      runtime,
      config,
      selected!.checkpoint!,
      new AbortController().signal,
      backend
    )
    if (scenario === 'ready' || scenario === 'boot-failed') {
      await expect(result).resolves.toBeUndefined()
      expect(operation.mock.calls.map(([command]) => command)).toEqual([
        'verify-takeover',
        'backup-quiescent',
        'swap',
        ...(scenario === 'boot-failed' ? ['verify-takeover', 'recover', 'recover'] : []),
        'settle',
      ])
      const history = path.join(path.dirname(active), 'history', op + '.json')
      expect(JSON.parse(fs.readFileSync(history, 'utf8'))).toMatchObject({
        status: scenario === 'boot-failed' ? 'rolled_back' : 'ready',
        target: record.target,
      })
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    } else {
      if (scenario === 'swap-occupied') {
        await expect(result).resolves.toMatchObject({
          code: 'DIRECTORY_OCCUPIED',
          retryable: true,
          startupOutcome: 'swap_failed',
        })
        expect((await checkStartupHandoff(root, appVersion, appVersion, true))?.action).toBe(
          'resumeHot'
        )
        expect(backend.startForHandoff).not.toHaveBeenCalled()
        return
      }
      if (scenario === 'swap-unconfirmed') {
        await expect(result).rejects.toMatchObject({ code: 'STARTUP_HOTUPDATE_SWAP_UNCONFIRMED' })
        expect(read().stage).toBe('swapping')
        expect(backend.startForHandoff).not.toHaveBeenCalled()
        return
      }
      await expect(result).resolves.toMatchObject({
        code: {
          'baseline-drift': 'STARTUP_HOTUPDATE_BASELINE_CHANGED',
          revoked: 'STARTUP_HOTUPDATE_YANKS_CHANGED',
          'bad-lock': 'STARTUP_HOTUPDATE_CANDIDATE_INVALID',
          'backup-race': 'STARTUP_HOTUPDATE_BASELINE_CHANGED',
        }[scenario],
      })
      expect(read()).toMatchObject({
        stage: 'backing_up',
        status: 'needs_repair',
      })
      expect(backend.startForHandoff).not.toHaveBeenCalled()
      expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
    }
  })

  it.each([
    'ok',
    'boot-failed',
    'cleanup-pending',
    'runtime-restored',
    'activation-failed',
    'yanked',
    'incomplete',
    'cancelled',
  ] as const)('同 SDK 热更回退复核撤包成功后才重启旧后端还原数据（%s）', async status => {
    const canRestart = [
      'ok',
      'runtime-restored',
      'boot-failed',
      'cleanup-pending',
      'activation-failed',
    ].includes(status)
    const { root, active, config, read, backend } = startupFixture()
    const ledger = path.join(path.dirname(active), 'skipped-commits.json')
    const archived = path.join(path.dirname(active), 'history', id + '.json')
    const originalCommits = ['b'.repeat(40)]
    const target = { ...fixture.target, targetSourceCommit: 'a'.repeat(40) }
    const backup = {
      ...fixture.backup,
      ...writeBackupArchive(root, id, 'old-hot-rollback-registry'),
    }
    const manifest = {
      ...fixture,
      backup,
      kind: 'same_sdk_hot_update',
      status: 'in_progress',
      stage: 'verifying_boot',
      target,
      baseline: {
        ...fixture.baseline,
        appVersion: target.appVersion,
        sdkVersion: target.sdkVersion,
      },
      processHandoff: {
        ...fixture.processHandoff,
        oldBackend: {
          ...fixture.processHandoff.oldBackend,
          timedResumeFrom: '2026-12-07T02:08:30Z',
        },
      },
      failureEvidence: { ...fixture.failureEvidence, excludedVersions: { 'known-old': ['1'] } },
    }
    const revision = JSON.stringify(manifest)
    const controller = new AbortController()
    fs.writeFileSync(active, revision)
    fs.writeFileSync(ledger, JSON.stringify({ schemaVersion: 1, commits: originalCommits }))
    const route = await checkStartupHandoff(root, target.appVersion, target.appVersion)
    expect(route?.checkpoint).toEqual({ operationId: id, revision })
    revocation.read.mockImplementationOnce(async (source, state, options) => {
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
      expect(source.repoRoot).toBe(path.join(root, 'repo'))
      expect(options.checkYanks).toBe(true)
      if (status === 'runtime-restored') expect(options.registryPath).toBeUndefined()
      else {
        expect(typeof options.registryPath).toBe('string')
        expect(fs.readFileSync(options.registryPath!, 'utf8')).toBe('old-hot-rollback-registry')
      }
      expect(state.excludedVersions).toEqual({ 'known-old': ['1'] })
      state.excludedVersions['ineligible'] = ['2']
      if (status === 'cancelled') controller.abort()
      if (status === 'incomplete')
        return { code: 'YANK_QUERY_INCOMPLETE', retryable: true, message: '撤包查询未完成' }
      state.yanksStatus = canRestart ? 'ok' : status
    })
    const operation = vi.fn(async command => {
      if (command === 'verify-takeover')
        return success({
          oldBackendExited: true,
          sourceDir: `runtime/previous/${id}/repo`,
          venvDir: `runtime/previous/${id}/venv`,
        })
      if (command === 'settle') {
        expect(read()).toMatchObject({
          stage: 'completed',
          status: 'rolled_back',
        })
        return success({ cleanupPending: status === 'cleanup-pending' })
      }
      expect(read()).toMatchObject({
        stage: 'rolling_back',
      })
      return success({
        recoveryResult: 'restored_previous',
        ...(status === 'runtime-restored' ? { dataRestored: true } : {}),
        skippedCommit: target.targetSourceCommit,
        restoreManifest: active,
      })
    })
    const runtime = {
      operation,
      withOperationLease,
    }
    backend.startForHandoff.mockImplementation(async () => {
      expect(read()).toMatchObject({
        stage: 'rolling_back',
        status: 'in_progress',
      })
      return { success: status !== 'boot-failed' }
    })
    backend.activateAfterHandoff.mockImplementation(async () => {
      if (status === 'cleanup-pending') {
        expect(fs.existsSync(active)).toBe(true)
        return
      }
      expect(fs.existsSync(active)).toBe(false)
      expect(JSON.parse(fs.readFileSync(archived, 'utf8'))).toMatchObject({
        operationId: id,
        status: 'rolled_back',
        failureEvidence: { recoveryResult: 'restored_previous' },
      })
      if (status === 'activation-failed') throw new Error('自动业务放行失败')
    })
    const result = recoverInterruptedChange(
      runtime,
      config,
      route!.checkpoint!,
      controller.signal,
      backend
    )
    if (status === 'ok' || status === 'cleanup-pending' || status === 'runtime-restored') {
      await expect(result).resolves.toBeUndefined()
      expect(operation.mock.calls.map(call => call[0])).toEqual([
        'verify-takeover',
        'recover',
        'recover',
        'settle',
      ])
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      expect(backend.startForHandoff).toHaveBeenCalledExactlyOnceWith(
        {
          AUTO_MAS_OPERATION_ID: id,
          AUTO_MAS_START_REASON: 'update_restart',
          AUTO_MAS_TIMED_RESUME_FROM: '2026-12-07T02:08:30.000Z',
          ...(status === 'runtime-restored' ? {} : { AUTO_MAS_RESTORE_MANIFEST: active }),
        },
        true,
        { requireBusinessReady: true }
      )
      expect(backend.stopBackend).not.toHaveBeenCalled()
    } else if (status === 'boot-failed') {
      await expect(result).resolves.toMatchObject({
        code: 'STARTUP_HOTUPDATE_RESTART_FAILED',
        recovery: 'restored_previous',
      })
      expect(operation.mock.calls.map(call => call[0])).toEqual([
        'verify-takeover',
        'recover',
        'recover',
      ])
      expect(read().status).toBe('needs_repair')
      expect(backend.startForHandoff).toHaveBeenCalledOnce()
      expect(backend.stopBackend).toHaveBeenCalledOnce()
    } else if (status === 'activation-failed') {
      await expect(result).rejects.toMatchObject({ code: 'STARTUP_HANDOFF_RECOVERY_FAILED' })
      expect(backend.stopBackend).toHaveBeenCalledOnce()
      expect(fs.existsSync(archived)).toBe(true)
    } else if (status === 'cancelled') {
      await expect(result).rejects.toMatchObject({ name: 'AbortError' })
      expect(read()).toMatchObject({
        stage: 'rolling_back',
        status: 'in_progress',
        failureEvidence: { ...manifest.failureEvidence, rollbackYanksStatus: 'pending' },
      })
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
    } else {
      await expect(result).resolves.toMatchObject({
        retryable: true,
        code:
          status === 'incomplete' ? 'YANK_QUERY_INCOMPLETE' : 'STARTUP_HOTUPDATE_ROLLBACK_REVOKED',
      })
      expect(read()).toMatchObject({
        stage: 'rolling_back',
        status: 'needs_repair',
        failureEvidence: {
          rollbackYanksStatus: status,
          excludedVersions: { 'known-old': ['1'], ineligible: ['2'] },
        },
      })
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
    }
    if (!canRestart || status === 'boot-failed')
      expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
    if (!canRestart) expect(backend.startForHandoff).not.toHaveBeenCalled()
    expect(JSON.parse(fs.readFileSync(ledger, 'utf8')).commits).toEqual([
      ...originalCommits,
      target.targetSourceCommit,
    ])

    if (status === 'incomplete' || status === 'cancelled') {
      const retry = await checkStartupHandoff(root, target.appVersion, target.appVersion, true)
      expect(retry?.action).toBe('restoreHot')
      revocation.read.mockReset().mockImplementationOnce(async (_, state) => {
        state.yanksStatus = 'ok'
      })
      await recoverInterruptedChange(
        runtime,
        config,
        retry!.checkpoint!,
        new AbortController().signal,
        backend
      )
      expect(backend.startForHandoff).toHaveBeenCalledOnce()
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    }
  })

  it('rejects an interrupted full_upgrade swap without a matching preset and preserves its checkpoint', async () => {
    const { root, active, config, backend } = startupFixture()
    const target = {
      ...fixture.target,
      appVersion: 'v5.6.0',
      originAppVersion: 'v5.5.0',
      targetSourceCommit: 'a'.repeat(40),
    }
    const revision = JSON.stringify({
      ...fixture,
      kind: 'full_upgrade',
      target,
      stage: 'swapping',
      status: 'in_progress',
    })
    fs.writeFileSync(active, revision)
    const route = await checkStartupHandoff(root, target.appVersion, '5.5.0')
    expect(route?.checkpoint).toEqual({ operationId: id, revision })
    const operation = vi.fn(async () => success({ oldBackendExited: true }))
    const runtime = createHandoffRuntime({ operation })
    await expect(
      resumeInterruptedCandidateSwap(
        runtime,
        config,
        undefined,
        route!.checkpoint!,
        new AbortController().signal,
        backend
      )
    ).rejects.toMatchObject({ code: 'STARTUP_HANDOFF_TARGET_MISMATCH' })
    expect(operation).not.toHaveBeenCalled()
    expect(fs.readFileSync(active, 'utf8')).toBe(revision)
  })

  it.each(['verifying_boot', 'rolling_back', 'restore fails', 'exit unconfirmed'] as const)(
    'restores interrupted full upgrades without admitting the business backend (%s)',
    async scenario => {
      const { root, active, read } = startupFixture()
      const manifest = handoffFixture('startup-handoff-success')
      manifest.stage = scenario === 'rolling_back' ? 'rolling_back' : 'verifying_boot'
      manifest.status = 'in_progress'
      const revision = JSON.stringify(manifest)
      fs.writeFileSync(active, revision)
      const route = await checkStartupHandoff(
        root,
        manifest.target.appVersion,
        manifest.target.originAppVersion
      )
      expect(route?.checkpoint).toEqual({ operationId: manifest.operationId, revision })
      const operation = vi.fn(async command => {
        const response = success(
          command === 'verify-takeover'
            ? { oldBackendExited: true }
            : { recoveryResult: 'retained_new_sdk_restored_data' }
        )
        response.hello.operationId = manifest.operationId
        response.result.operationId = manifest.operationId
        if (command === 'recover') {
          const checkpoint = read()
          expect(checkpoint.stage).toBe('rolling_back')
          expect(checkpoint.target).toEqual(manifest.target)
        }
        if (
          (scenario === 'restore fails' && command === 'recover') ||
          (scenario === 'exit unconfirmed' && command === 'verify-takeover')
        )
          return {
            ...response,
            success: false,
            exitCode: 1,
            code: 'HANDOFF_FAILED',
          } as RuntimeRunResult
        return response
      })
      const runtime = {
        operation,
        withOperationLease,
      }
      const result = recoverInterruptedInstallation(runtime, root, root, route!.checkpoint!)
      if (scenario === 'restore fails' || scenario === 'exit unconfirmed') {
        await expect(result).rejects.toMatchObject({ code: 'HANDOFF_FAILED' })
        const persisted = read()
        expect(persisted.status).toBe('in_progress')
        expect(persisted.stage).toBe(
          scenario === 'restore fails' ? 'rolling_back' : 'verifying_boot'
        )
        if (scenario === 'exit unconfirmed') expect(operation).toHaveBeenCalledTimes(1)
        return
      }
      await expect(result).resolves.toMatchObject({
        operationId: manifest.operationId,
        startupOutcome: 'startup_failed',
        recovery: 'retained_new_sdk_restored_data',
      })
      const persisted = read()
      expect(persisted.status).toBe('needs_repair')
      expect(persisted.target).toEqual(manifest.target)
      expect(persisted.backup).toEqual(manifest.backup)
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
      await expect(readStartupConflictReport(root)).resolves.toMatchObject({
        code: 'STARTUP_UPGRADE_INTERRUPTED',
        recovery: 'retained_new_sdk_restored_data',
      })
    }
  )

  it.each([
    'ready',
    'installer active',
    'owner active',
    'record replaced during owner check',
    'cleanup pending',
    'record replaced',
  ] as const)(
    'settles completed startup handoff under the coordinator lease (%s)',
    async scenario => {
      const { root, active } = startupFixture()
      const history = path.join(path.dirname(active), 'history', id + '.json')
      const previousVersion = fixture.target.appVersion
      const revision = JSON.stringify({ ...fixture, stage: 'completed', status: 'ready' })
      fs.writeFileSync(active, revision)
      const startup = await checkStartupHandoff(root, previousVersion, previousVersion)
      expect(startup?.checkpoint).toEqual({ operationId: id, revision })
      const operation = vi.fn(async () => {
        if (scenario === 'record replaced') fs.writeFileSync(active, '{}')
        return success({ cleanupPending: scenario === 'cleanup pending' })
      })
      const runtime = {
        operation,
        withOperationLease,
      }
      if (scenario === 'installer active')
        fs.writeFileSync(path.join(root, '.auto-mas-installing'), '{}')
      if (scenario === 'owner active') previousOwner.alive.mockResolvedValueOnce(true)
      if (scenario === 'record replaced during owner check')
        previousOwner.alive.mockImplementationOnce(async () => {
          fs.writeFileSync(active, '{}')
          return false
        })
      const settle = settleStartupHandoff(runtime, root, root, startup!.checkpoint!)
      if (scenario === 'ready') {
        await settle
        expect(operation).toHaveBeenCalledExactlyOnceWith('settle', id, root)
        expect(fs.existsSync(active)).toBe(false)
        expect(fs.readFileSync(history, 'utf8')).toBe(revision)
        await expect(
          checkStartupHandoff(root, previousVersion, previousVersion)
        ).resolves.toBeUndefined()
      } else {
        const code = {
          'installer active': 'STARTUP_INSTALLATION_UNFINISHED',
          'owner active': 'STARTUP_HANDOFF_OWNER_RUNNING',
          'record replaced during owner check': 'STARTUP_HANDOFF_CHANGED',
          'cleanup pending': 'STARTUP_HANDOFF_CLEANUP_PENDING',
          'record replaced': 'STARTUP_HANDOFF_CHANGED',
        }[scenario]
        await expect(settle).rejects.toMatchObject({ code })
        if (
          scenario === 'installer active' ||
          scenario === 'owner active' ||
          scenario === 'record replaced during owner check'
        )
          expect(operation).not.toHaveBeenCalled()
        expect(fs.existsSync(history)).toBe(false)
        expect(fs.readFileSync(active, 'utf8')).toBe(
          scenario.startsWith('record replaced') ? '{}' : revision
        )
      }
    }
  )
})
