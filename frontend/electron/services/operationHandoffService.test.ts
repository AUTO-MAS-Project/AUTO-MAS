import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import {
  firstRunBackupReceipt,
  handoffFixture,
  preservedPair,
  startupFixture,
  withOperationLease,
  success,
  successFor,
  writeBackupArchive,
  writeReleasePreset,
  nativeLock,
  pendingEarlierUpgrade,
  id,
  installedVersion,
  originVersion,
  installedCommit,
  installedSdk,
  installedPython,
  sha256,
} from '../../tests/startupHandoff'
import { onlineBackup, OperationHandoff } from './operationHandoffService'
import {
  cancelUnappliedFullUpgrade,
  CheckpointSession,
  retainedUpgradeSdk,
} from './startupCheckpoint'
import {
  applyInstalledStartup,
  checkInstalledEnvironment,
  checkStartupHandoff,
  confirmStartupRepair,
  resumePluginChange,
  readStartupConflictReport,
  resumeInterruptedCandidateSwap,
} from './startupRecovery'
import {
  readInstalledStartupSdk,
  readStartupInstalledPreset,
  readStartupInstallReceipt,
} from './startupInstalledPreset'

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
describe('安装与换入', () => {
  it.each([
    ['first_run', 'occupied'],
    ['full_upgrade', 'occupied'],
    ['full_upgrade', 'rename-failed'],
    ['first_run', 'moved'],
    ['first_run', 'unknown'],
    ['full_upgrade', 'partially-moved'],
    ['full_upgrade', 'yanked'],
    ['full_upgrade', 'retained-yanked'],
    ['same_sdk_hot_update', 'moved'],
    ['same_sdk_hot_update', 'partially-moved'],
    ['same_sdk_hot_update', 'unverified'],
  ] as const)('重启会按实际磁盘状态和当前撤包结果继续换入（%s / %s）', async (kind, scenario) => {
    const { root, active, config, read, backend } = startupFixture()
    writeReleasePreset(root)
    const initialized =
      kind === 'full_upgrade'
        ? originVersion
        : kind === 'same_sdk_hot_update'
          ? installedVersion
          : undefined
    const preset =
      kind === 'same_sdk_hot_update'
        ? undefined
        : (await readStartupInstalledPreset(root, installedVersion, initialized))!
    const retrySwap = scenario === 'occupied' || scenario === 'rename-failed'
    const retainedYanked = scenario === 'retained-yanked'
    const yanked = scenario === 'yanked' || retainedYanked
    const candidateDigest = 'sha256:' + sha256('interrupted swap')
    const lockSha256 = sha256('lock')
    const backup =
      scenario === 'unverified'
        ? { ...fixture.backup, ...writeBackupArchive(root, id, 'old-registry-unverified') }
        : fixture.backup
    const manifest = {
      ...fixture,
      backup,
      kind,
      stage: 'swapping',
      status: 'in_progress',
      installationReceiptSha256: preset?.receiptSha256,
      target: {
        appVersion: installedVersion,
        originAppVersion: initialized,
        sdkVersion: installedSdk,
        targetSourceCommit: installedCommit,
      },
      baseline: { appVersion: initialized, sdkVersion: installedSdk, sourceCommit: '2'.repeat(40) },
      candidate: { candidateDigest, pluginPackages: ['example_plugin'] },
      lock: { sha256: lockSha256 },
      failureEvidence: {
        excludedVersions: { 'old-package': ['1'] },
        ...(retainedYanked && { recoveryResult: 'retained_new_sdk_restored_data' }),
        ...(retrySwap
          ? {
              outcome: 'swap_failed',
              code: scenario === 'occupied' ? 'DIRECTORY_OCCUPIED' : 'RENAME_FAILED',
              failedStage: 'swap',
              retryable: true,
            }
          : {}),
      },
      ...(retrySwap ? { status: 'needs_repair' } : {}),
    }
    fs.writeFileSync(active, JSON.stringify(manifest))
    const routed = await checkStartupHandoff(root, installedVersion, initialized, true)
    expect(routed?.checkpoint).toBeDefined()
    revocation.read.mockImplementationOnce(async (source, metadata, options) => {
      if (scenario === 'unverified') {
        expect(options.checkYanks).toBe(true)
        expect(typeof options.registryPath).toBe('string')
        expect(fs.readFileSync(options.registryPath!, 'utf8')).toBe('old-registry-unverified')
        expect(source.repoRoot).toBe(path.join(root, 'repo'))
        metadata.yanksStatus = 'ok'
        return
      }
      expect(source.repoRoot).toBe(path.join(root, 'repo'))
      expect(options.candidateOnly).toBe(true)
      expect(options.requestedInstalls).toMatchObject([
        { packageName: 'example-plugin', version: '1' },
      ])
      if (scenario === 'unknown') return { code: 'YANK_QUERY_INCOMPLETE', retryable: true }
      metadata.yanksStatus = yanked ? 'yanked' : 'ok'
      if (metadata.yanksStatus === 'yanked') metadata.excludedVersions['example-plugin'] = ['1']
    })
    const runtime = {
      withOperationLease,
      operation: vi.fn(async (command: string) => {
        if (command === 'settle') return success({ cleanupPending: false })
        if (command === 'recover')
          return success({
            recoveryResult: 'restored_previous',
            skippedCommit: installedCommit,
            restoreManifest: active,
          })
        if (scenario === 'unverified' && read().stage === 'rolling_back')
          return success({ oldBackendExited: true, ...preservedPair(id) })
        return success({
          oldBackendExited: true,
          swapUnstarted: retainedYanked,
          nextStage: command === 'swap' || scenario === 'moved' ? 'verifying_boot' : undefined,
          preservedPrevious: preservedPair(id),
          candidateVerification:
            scenario === 'unverified'
              ? undefined
              : {
                  sourceDir: 'repo',
                  venvDir:
                    scenario === 'moved'
                      ? 'runtime/environment/venv'
                      : `runtime/candidates/${id}/venv`,
                  candidateDigest,
                  lockSha256,
                  releases: [
                    { package: 'example-plugin', version: '1' },
                    { package: 'requests', version: '2' },
                  ],
                },
        })
      }),
    }
    const save = vi.fn(() => expect(read().status).toBe('ready'))
    backend.startForHandoff.mockImplementation(async () => {
      expect(read().stage).toBe(scenario === 'unverified' ? 'rolling_back' : 'verifying_boot')
      expect(save).not.toHaveBeenCalled()
      return { success: true }
    })
    const result = await resumeInterruptedCandidateSwap(
      runtime,
      config,
      preset,
      routed!.checkpoint!,
      new AbortController().signal,
      backend,
      kind === 'same_sdk_hot_update' ? undefined : save
    )
    if (retainedYanked) {
      expect(result).toMatchObject({
        outcome: 'unsolvable',
        recovery: 'retained_new_sdk_restored_data',
        retryable: true,
      })
      expect(read()).toMatchObject({
        stage: 'preparing',
        candidate: null,
        lock: null,
        failureEvidence: { recoveryResult: 'retained_new_sdk_restored_data' },
      })
      const repair = await checkStartupHandoff(root, installedVersion, initialized, true)
      await confirmStartupRepair(runtime, config, repair!.checkpoint, [], {
        'example-plugin': ['1'],
      })
      expect(retainedUpgradeSdk(read())).toBe(true)
      expect(runtime.operation.mock.calls.flat()).not.toContain('swap')
      return
    }
    if (scenario === 'unknown' || scenario === 'yanked') {
      expect(result).toMatchObject({
        outcome: scenario === 'unknown' ? 'query_incomplete' : 'unsolvable',
      })
      expect(read()).toMatchObject({ stage: 'swapping', status: 'needs_repair' })
      expect(backend.startForHandoff).not.toHaveBeenCalled()
      expect(runtime.operation.mock.calls.flat()).not.toContain('swap')
      expect(save).not.toHaveBeenCalled()
      if (scenario === 'unknown')
        await expect(
          checkStartupHandoff(root, installedVersion, initialized, true)
        ).resolves.toMatchObject({ action: 'install', checkpoint: { operationId: id } })
      return
    }
    expect(result).toBeUndefined()
    expect(save).toHaveBeenCalledTimes(kind === 'same_sdk_hot_update' ? 0 : 1)
    expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    expect(runtime.operation.mock.calls.flat().includes('swap')).toBe(
      scenario === 'partially-moved' || retrySwap
    )
    if (scenario === 'unverified') expect(runtime.operation.mock.calls.flat()).toContain('recover')
  })

  it.each(['ready', 'yanked', 'unknown'] as const)(
    '已有安装只有预检通过才复用（%s）',
    async scenario => {
      const { root, active, config, read } = startupFixture()
      writeReleasePreset(root)
      fs.writeFileSync(path.join(root, 'resources/auto-mas-runtime.exe'), 'independently updated')
      const sdk = await readInstalledStartupSdk(root, installedVersion)
      expect(sdk).toBe(installedSdk)
      const runtime = {
        withOperationLease,
        operation: vi.fn(),
        run: vi.fn(async () =>
          success({ healthy: true, version: installedVersion, commit: installedCommit })
        ),
        baselineDigest: vi.fn(async () =>
          success({ environmentDigest: 'sha256:' + sha256('installed') })
        ),
      }
      revocation.baseline.mockResolvedValue({
        sdkVersion: installedSdk,
        installedPluginsDigest: 'plugins',
      })
      revocation.read.mockReset()
      revocation.read.mockImplementation(async (_source, metadata) => {
        if (scenario === 'unknown')
          return { code: 'YANK_QUERY_INCOMPLETE', queryIncomplete: true, retryable: true }
        metadata.yanksStatus = scenario === 'yanked' ? 'yanked' : 'ok'
        if (scenario === 'yanked') metadata.excludedVersions['auto-mas-example'] = ['1.0.0']
      })
      const result = await checkInstalledEnvironment(
        runtime,
        config,
        installedVersion,
        sdk!,
        new AbortController().signal
      )
      if (scenario === 'ready') {
        expect(result).toBeUndefined()
        expect(fs.existsSync(active)).toBe(false)
      } else {
        expect(result).toMatchObject({
          outcome: scenario === 'unknown' ? 'query_incomplete' : 'unsolvable',
        })
        expect(read()).toMatchObject({
          kind: 'existing_install_repair',
          status: 'needs_repair',
          baseline: { sdkVersion: installedSdk },
        })
        expect(fs.existsSync(path.join(path.dirname(active), read().operationId as string))).toBe(
          false
        )
        // 若在预检落盘后、求解前退出，显式重试要重新检查现役环境。
        expect(
          await checkStartupHandoff(root, installedVersion, installedVersion, true)
        ).toMatchObject({
          action: 'checkInstalled',
        })
      }
    }
  )

  it('核对安装器收据及每个预置文件，已就绪同版允许 Runtime 独立升级', async () => {
    const { root } = startupFixture()
    await expect(readStartupInstalledPreset(root, installedVersion)).resolves.toBeUndefined()
    writeReleasePreset(root)
    await expect(
      readStartupInstalledPreset(root, installedVersion, originVersion)
    ).resolves.toMatchObject({
      operationId: id,
      originAppVersion: originVersion,
      requestedInstalls: [{ packageName: 'auto-mas-maa-adapter', version: '0.1.4' }],
    })
    fs.writeFileSync(path.join(root, 'resources/auto-mas-runtime.exe'), 'updated runtime')
    await expect(
      readStartupInstalledPreset(root, installedVersion, originVersion)
    ).resolves.toMatchObject({ operationId: id })
    fs.writeFileSync(path.join(root, 'resources/preset/native.uv.lock'), 'different lock')
    // 锁外识别不打开待核验的原生锁。完整检查必须在租约内拦下损坏的预置。
    await expect(readStartupInstallReceipt(root, installedVersion)).resolves.toMatchObject({
      appVersion: installedVersion,
    })
    await expect(readStartupInstalledPreset(root, installedVersion)).rejects.toMatchObject({
      code: 'STARTUP_INSTALLER_PRESET_INVALID',
    })
    await expect(
      readStartupInstalledPreset(root, installedVersion, installedVersion)
    ).resolves.toBeUndefined()
    fs.unlinkSync(path.join(root, '.auto-mas-version'))
    await expect(readStartupInstalledPreset(root, installedVersion)).rejects.toMatchObject({
      code: 'STARTUP_INSTALLER_PRESET_INVALID',
    })
  })

  it.each([
    'ready',
    'replacement',
    'retry-replacement',
    'still-yanked',
    'query-incomplete',
    'wrong-source',
    'boot-failed',
  ] as const)('首装只换入安装包对应的已核验候选（%s）', async scenario => {
    const { root, active, config, read, backend } = startupFixture()
    const { lockSha256, platform } = writeReleasePreset(root)
    const preset = (await readStartupInstalledPreset(root, installedVersion))!
    const candidate = {
      operationId: id,
      venvDir: `runtime/candidates/${id}/venv`,
      candidateDigest: 'sha256:' + sha256('candidate'),
    }
    const name = 'auto-mas-maa-adapter'
    const replan = scenario === 'replacement' || scenario === 'retry-replacement'
    const lock = path.join(root, 'runtime-state', 'operations', id, 'native.uv.lock')
    let version = '0.1.4'
    const commit = scenario === 'wrong-source' ? '2'.repeat(40) : installedCommit
    const runtime = {
      solveCandidate: vi.fn(async ({ solverInput }) => {
        expect(solverInput).toMatchObject({
          requirements: [name],
          excludedVersions: { [name]: ['0.1.4'] },
        })
        version = '0.1.5'
        fs.writeFileSync(lock, version)
        return success({ lockSha256: sha256(version), wheels: [{ package: name, version }] })
      }),
      withOperationLease,
      run: vi.fn(async (argv: string[]) =>
        argv[1] === 'check'
          ? success({
              healthy: true,
              version: installedVersion,
              commit,
            })
          : argv[1] === 'stage'
            ? success({
                stagedSourceDir: `runtime/candidates/${id}/repo`,
                commit: installedCommit,
                version: installedVersion,
              })
            : success()
      ),
      prepareCandidate: vi.fn(async () => {
        expect(read().stage).toBe('preparing')
        expect(fs.readFileSync(lock, 'utf8')).toBe(version === '0.1.4' ? nativeLock : version)
        return success(candidate)
      }),
      verifyCandidate: vi.fn(async () =>
        success({
          ...candidate,
          verified: true,
          lockSha256: version === '0.1.4' ? lockSha256 : sha256(version),
          platform,
          stagedSourceDir: '',
          wheels: [{ package: name, version }],
          targetSourceCommit: installedCommit,
          sdkVersion: installedSdk,
          pythonVersion: installedPython,
        })
      ),
      operation: vi.fn(async (command: string) => {
        if (command === 'seed-source')
          return success({ oldBackendExited: true, sourceCommit: installedCommit })
        if (command === 'backup-quiescent') {
          expect(read().stage).toBe('backing_up')
          return success({ oldBackendExited: true, backup: firstRunBackupReceipt() })
        }
        if (command === 'swap') {
          expect(read().stage).toBe('swapping')
          return success({ oldBackendExited: true, nextStage: 'verifying_boot' })
        }
        if (command === 'settle') {
          expect(read().status).toBe('ready')
          return success({ cleanupPending: false })
        }
        return success({ oldBackendExited: true })
      }),
    }
    revocation.read.mockReset()
    revocation.read.mockImplementation(async (_source, metadata, options) => {
      expect(options.requestedInstalls).toMatchObject([{ packageName: name, version }])
      if ((replan && version === '0.1.4') || scenario === 'still-yanked') {
        metadata.excludedVersions[name] = [...(metadata.excludedVersions[name] ?? []), version]
        metadata.yanksStatus = 'yanked'
        return
      }
      if (scenario === 'query-incomplete')
        return { code: 'YANK_QUERY_INCOMPLETE', queryIncomplete: true, retryable: true }
      metadata.yanksStatus = 'ok'
    })
    const saveVersion = vi.fn()
    backend.startForHandoff.mockImplementation(async () => {
      expect(read().stage).toBe('verifying_boot')
      expect(saveVersion).not.toHaveBeenCalled()
      return { success: scenario !== 'boot-failed' }
    })
    backend.activateAfterHandoff.mockImplementation(async () => {
      expect(saveVersion).toHaveBeenCalledOnce()
      expect(fs.existsSync(active)).toBe(false)
    })
    const confirm = vi.fn(async () => true)
    const apply = (checkpoint?: { operationId: string; revision: string }) =>
      applyInstalledStartup(
        { ...runtime, baselineDigest: vi.fn() },
        config,
        preset,
        checkpoint,
        new AbortController().signal,
        backend,
        saveVersion,
        confirm
      )
    if (scenario === 'retry-replacement') {
      confirm.mockResolvedValueOnce(false)
      expect(await apply()).toMatchObject({ retryable: true })
      expect(backend.startForHandoff).not.toHaveBeenCalled()
    }
    const route = await checkStartupHandoff(root, installedVersion, undefined, true)
    const report = await apply(route?.checkpoint)
    if (scenario === 'still-yanked') {
      expect(report).toMatchObject({ code: 'STARTUP_PRESET_YANKED', retryable: true })
      expect(read().failureEvidence.excludedVersions[name]).toEqual(['0.1.4', '0.1.5'])
      expect(runtime.solveCandidate).toHaveBeenCalledOnce()
      expect(backend.startForHandoff).not.toHaveBeenCalled()
    } else if (scenario === 'ready' || replan) {
      if (replan) {
        expect(confirm).toHaveBeenCalledWith(installedVersion, [expect.stringContaining('0.1.5')])
        expect(revocation.read.mock.calls.length).toBeGreaterThan(1)
      }
      expect(report).toBeUndefined()
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    } else {
      expect(read().status).toBe('needs_repair')
      expect(saveVersion).not.toHaveBeenCalled()
      expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
      if (scenario === 'boot-failed') {
        expect(report?.startupOutcome).toBe('startup_failed')
        expect(backend.stopBackend).toHaveBeenCalledOnce()
      } else {
        expect(backend.startForHandoff).not.toHaveBeenCalled()
        expect(runtime.operation).not.toHaveBeenCalledWith('swap', id, root)
        expect(report?.code).toBe(
          scenario === 'wrong-source' ? 'STARTUP_PRESET_SOURCE_MISMATCH' : 'YANK_QUERY_INCOMPLETE'
        )
        if (scenario === 'query-incomplete') {
          await expect(checkStartupHandoff(root, installedVersion)).resolves.toMatchObject({
            report: { code: 'YANK_QUERY_INCOMPLETE' },
          })
          await expect(
            checkStartupHandoff(root, installedVersion, undefined, true)
          ).resolves.toMatchObject({ action: 'install', checkpoint: { operationId: id } })
        }
      }
    }
  })

  it.each(['partial', 'unknown', 'origin', 'owner', 'backend', 'receipt'] as const)(
    '更高版本不能绕过交接守卫，原记录保持不变（%s）',
    async scenario => {
      const { root, active, config, backend } = startupFixture()
      const previous = pendingEarlierUpgrade()
      if (scenario === 'partial')
        Object.assign(previous, { stage: 'swapping', status: 'in_progress' })
      if (scenario === 'unknown') previous.handoffProtocol = 2
      if (scenario === 'origin') previous.baseline.appVersion = 'v5.4.0'
      const original = JSON.stringify(previous)
      fs.writeFileSync(active, original)
      writeReleasePreset(root)
      const route = checkStartupHandoff(root, installedVersion, originVersion)
      if (scenario === 'partial' || scenario === 'unknown' || scenario === 'origin') {
        await expect(route).rejects.toMatchObject({
          code:
            scenario === 'unknown'
              ? 'STARTUP_HANDOFF_PROTOCOL_UNSUPPORTED'
              : 'STARTUP_HANDOFF_TARGET_MISMATCH',
        })
      } else {
        const receipt = (await readStartupInstallReceipt(root, installedVersion, originVersion))!
        if (scenario === 'receipt') fs.writeFileSync(path.join(root, 'AUTO-MAS.exe'), 'changed')
        if (scenario === 'owner') previousOwner.alive.mockResolvedValueOnce(true)
        const operation = vi.fn(async () => {
          const response = success({ oldBackendExited: false })
          response.hello.operationId = response.result.operationId = previous.operationId
          return response
        })
        const runtime = {
          withOperationLease,
          operation,
          run: vi.fn(),
          solveCandidate: vi.fn(),
          prepareCandidate: vi.fn(),
          verifyCandidate: vi.fn(),
          baselineDigest: vi.fn(),
        }
        await expect(
          applyInstalledStartup(
            runtime,
            config,
            receipt,
            (await route)!.checkpoint,
            new AbortController().signal,
            backend,
            vi.fn()
          )
        ).rejects.toThrow()
        expect(runtime.solveCandidate).not.toHaveBeenCalled()
        expect(operation).toHaveBeenCalledTimes(scenario === 'backend' ? 1 : 0)
      }
      expect(fs.readFileSync(active, 'utf8')).toBe(original)
      expect(fs.existsSync(path.join(path.dirname(active), 'history'))).toBe(false)
    }
  )

  it.each([
    'ready',
    'drift',
    'prepared',
    'replan',
    'still-revoked',
    'superseded',
    'cancel',
    'unsolvable',
    'boot-failed',
    'boot-threw',
  ] as const)('直接覆盖安装以原升级区间准备并接管新版（%s）', async scenario => {
    const { root, active, config, read, backend } = startupFixture()
    const { lockSha256, platform } = writeReleasePreset(root)
    const preset = (await readStartupInstalledPreset(root, installedVersion, originVersion))!
    const stagedSourceDir = `runtime/candidates/${id}/repo`
    const candidate = {
      operationId: id,
      stagedSourceDir,
      venvDir: `runtime/candidates/${id}/venv`,
      candidateDigest: 'sha256:' + sha256('new candidate'),
    }
    const conflicts = [
      { packageName: 'auto-mas-example', requirements: ['host-sdk==5.9.0'], dependents: [] },
    ]
    const replan = scenario === 'replan' || scenario === 'still-revoked'
    let revoked = false
    let activeOpId = id
    const candidateFor = (opId: string) => ({
      operationId: opId,
      stagedSourceDir: `runtime/candidates/${opId}/repo`,
      venvDir: `runtime/candidates/${opId}/venv`,
      candidateDigest: 'sha256:' + sha256('new candidate'),
    })
    const runtime = {
      solveCandidate: vi.fn(async (input: { operationId: string }) =>
        scenario === 'unsolvable'
          ? {
              ...successFor(input.operationId),
              success: false,
              conflictReport: {
                code: 'DEPENDENCY_UNSOLVABLE',
                outcome: 'unsolvable' as const,
                message: '',
                stage: 'candidate.solve',
                conflicts,
                retryable: false,
              },
            }
          : successFor(input.operationId, {
              lockSha256,
              wheels: [
                {
                  package: 'auto-mas-example',
                  version: revoked && scenario === 'replan' ? '1.1.0' : '1.0.0',
                },
              ],
            })
      ),
      withOperationLease,
      run: vi.fn(async (argv: string[]) => {
        if (argv[1] === 'check')
          return success({ healthy: true, version: originVersion, commit: '2'.repeat(40) })
        if (argv[1] === 'stage') {
          const opIndex = argv.indexOf('--operation-id')
          const opId = opIndex >= 0 ? argv[opIndex + 1] : id
          activeOpId = opId
          return successFor(opId, {
            stagedSourceDir: `runtime/candidates/${opId}/repo`,
            commit: installedCommit,
            version: installedVersion,
          })
        }
        return success()
      }),
      baselineDigest: vi.fn(async () =>
        success({ environmentDigest: 'sha256:' + sha256('active') })
      ),
      prepareCandidate: vi.fn(async (input: { operationId: string }) =>
        successFor(input.operationId, candidateFor(input.operationId))
      ),
      verifyCandidate: vi.fn(async (input: { operationId: string }) =>
        successFor(input.operationId, {
          ...candidateFor(input.operationId),
          verified: true,
          lockSha256,
          platform,
          targetSourceCommit: installedCommit,
          sdkVersion: installedSdk,
          pythonVersion: installedPython,
          wheels: [
            {
              package: 'auto-mas-example',
              version: revoked && scenario === 'replan' ? '1.1.0' : '1.0.0',
            },
          ],
        })
      ),
      operation: vi.fn(async (command: string, operationId: string) => {
        if (operationId !== activeOpId) return successFor(operationId, { oldBackendExited: true })
        if (command === 'backup-quiescent') {
          expect(read().stage).toBe('backing_up')
          return successFor(operationId, {
            oldBackendExited: true,
            backup: {
              ...fixture.backup,
              backupId: operationId,
              archivePath: `backup/AUTO-MAS-op-${operationId}.zip`,
              executor: 'runtime_startup',
              verifiedAtStop: 'created_quiescent',
              restoreRequiredBeforeConfigLoad: true,
            },
          })
        }
        if (command === 'swap') {
          expect(read().stage).toBe('swapping')
          return successFor(operationId, {
            oldBackendExited: true,
            nextStage: 'verifying_boot',
            preservedPrevious: preservedPair(operationId),
          })
        }
        if (command === 'recover') {
          expect(read().stage).toBe('rolling_back')
          return successFor(operationId, {
            oldBackendExited: true,
            recoveryResult: 'retained_new_sdk_restored_data',
          })
        }
        if (command === 'settle') return successFor(operationId, { cleanupPending: false })
        return successFor(operationId, { oldBackendExited: true })
      }),
    }
    revocation.baseline.mockResolvedValue({
      sdkVersion: '5.9.0',
      installedPluginsDigest: 'plugins',
    })
    revocation.read.mockReset()
    revocation.read.mockImplementation(async (_source, metadata, options) => {
      metadata.yanksStatus = 'ok'
      metadata.catalog = { originVersion, targetVersion: installedVersion }
      if (replan && options.candidateOnly && options.requestedInstalls[0].version === '1.0.0') {
        metadata.yanksStatus = 'yanked'
        metadata.excludedVersions['auto-mas-example'] = ['1.0.0']
        revoked = true
      }
    })
    revocation.input.mockResolvedValue({
      status: 'ok',
      readyToSolve: true,
      solverInput: { operationId: id },
      uninstallConflicts: [],
      plugins: [{ packageName: 'auto-mas-example', pluginName: 'example' }],
    })
    const saveVersion = vi.fn()
    backend.startForHandoff.mockImplementation(async () => {
      expect(read().stage).toBe('verifying_boot')
      expect(saveVersion).not.toHaveBeenCalled()
      if (scenario === 'boot-threw') throw new Error('supervisor connection dropped')
      return { success: scenario !== 'boot-failed' }
    })
    backend.activateAfterHandoff.mockImplementation(async () => {
      expect(saveVersion).toHaveBeenCalledOnce()
      expect(fs.existsSync(active)).toBe(false)
    })
    const confirm = vi.fn(async () => scenario !== 'cancel')
    const superseded = pendingEarlierUpgrade()
    if (scenario === 'superseded') {
      fs.writeFileSync(active, JSON.stringify(superseded))
    }
    if (scenario === 'prepared' || scenario === 'drift' || replan) {
      const previous = {
        ...fixture,
        kind: 'full_upgrade',
        stage: 'handoff_pending',
        status: 'waiting_handoff',
        target: {
          appVersion: installedVersion,
          originAppVersion: originVersion,
          targetSourceCommit: installedCommit,
          sdkVersion: installedSdk,
        },
        baseline: {
          sourceCommit: '2'.repeat(40),
          sdkVersion: '5.9.0',
          environmentDigest: 'sha256:' + sha256('active'),
          installedPluginsDigest: scenario === 'drift' ? 'old' : 'plugins',
        },
        userDecisions: { confirmedAt: new Date().toISOString(), confirmedUninstalls: ['old'] },
        candidate,
        lock: { ...fixture.lock, sha256: lockSha256 },
      }
      fs.writeFileSync(active, JSON.stringify(previous))
    }
    const route = await checkStartupHandoff(root, installedVersion, originVersion)
    const report = await applyInstalledStartup(
      runtime,
      config,
      preset,
      route?.checkpoint,
      new AbortController().signal,
      backend,
      saveVersion,
      confirm
    )
    expect(revocation.read).toHaveBeenCalledWith(
      expect.anything(),
      expect.anything(),
      expect.objectContaining({
        catalogTarget: expect.objectContaining({
          appVersion: installedVersion,
          originAppVersion: originVersion,
        }),
      }),
      expect.anything()
    )
    expect(revocation.input).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        operationKind: 'full_upgrade',
        catalog: { originVersion, targetVersion: installedVersion },
      }),
      expect.anything(),
      path.join(root, `runtime/candidates/${activeOpId}/repo`)
    )
    if (replan) {
      expect(revocation.read.mock.calls.filter(([, , opts]) => !opts.candidateOnly)).toHaveLength(1)
      expect(revocation.input).toHaveBeenCalledTimes(2)
      expect(revocation.input.mock.calls[1][1]).toMatchObject({
        operationId: id,
        confirmedUninstalls: ['old'],
        excludedVersions: { 'auto-mas-example': ['1.0.0'] },
        target: { originAppVersion: originVersion, appVersion: installedVersion },
      })
      expect(runtime.solveCandidate).toHaveBeenCalledOnce()
      if (scenario === 'still-revoked') {
        expect(report).toMatchObject({ retryable: true, startupOutcome: 'prepare_failed' })
        expect(read()).toMatchObject({ stage: 'preparing', status: 'needs_repair', lock: null })
        expect(runtime.operation.mock.calls.flat()).not.toContain('backup-quiescent')
        expect(confirm).not.toHaveBeenCalled()
      } else {
        expect(report).toBeUndefined()
        expect(confirm).toHaveBeenCalledWith(
          installedVersion,
          expect.arrayContaining([expect.stringContaining('1.1.0')])
        )
        expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      }
      return
    }
    if (scenario === 'superseded') {
      const history = path.join(path.dirname(active), 'history', superseded.operationId + '.json')
      expect(JSON.parse(fs.readFileSync(history, 'utf8'))).toEqual(superseded)
      expect(runtime.operation).toHaveBeenCalledWith(
        'verify-takeover',
        superseded.operationId,
        root
      )
      expect(revocation.input.mock.calls[0][1]).toMatchObject({
        operationId: activeOpId,
        confirmedUninstalls: [],
      })
      expect(activeOpId).not.toBe(id)
      expect(runtime.solveCandidate).toHaveBeenCalledOnce()
      expect(confirm).toHaveBeenCalledOnce()
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      return
    }
    if (scenario === 'drift') {
      expect(report).toBeUndefined()
      expect(revocation.input.mock.calls[0][1].confirmedUninstalls).toEqual(['old'])
      expect(runtime.solveCandidate).toHaveBeenCalledOnce()
      expect(confirm).toHaveBeenCalledOnce()
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      return
    }
    if (scenario === 'prepared') {
      expect(report).toBeUndefined()
      expect(backend.startForHandoff).toHaveBeenCalledWith(
        expect.objectContaining({
          AUTO_MAS_TIMED_RESUME_FROM: new Date(
            fixture.processHandoff.oldBackend.timedResumeFrom
          ).toISOString(),
        }),
        true,
        expect.anything()
      )
      expect(revocation.input.mock.calls[0][1].confirmedUninstalls).toEqual(['old'])
      expect(runtime.solveCandidate).not.toHaveBeenCalled()
      expect(runtime.prepareCandidate).not.toHaveBeenCalled()
      expect(confirm).not.toHaveBeenCalled()
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      return
    }
    if (scenario === 'cancel') {
      expect(report?.retryable).toBe(true)
      expect(runtime.prepareCandidate).not.toHaveBeenCalled()
      expect(runtime.verifyCandidate).not.toHaveBeenCalled()
      expect(runtime.operation.mock.calls.flat()).not.toContain('backup-quiescent')
      return
    }
    expect(activeOpId).not.toBe(id)
    expect(runtime.run).toHaveBeenCalledWith([
      'workspace',
      'stage',
      '--version',
      installedVersion,
      '--release-commit',
      installedCommit,
      '--operation-id',
      activeOpId,
    ])
    if (scenario === 'ready') {
      expect(report).toBeUndefined()
      expect(backend.startForHandoff).toHaveBeenCalledWith(
        {
          AUTO_MAS_OPERATION_ID: activeOpId,
          AUTO_MAS_START_REASON: 'update_restart',
        },
        true,
        expect.anything()
      )
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      return
    }
    expect(saveVersion).not.toHaveBeenCalled()
    expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
    expect(read()).toMatchObject({
      kind: 'full_upgrade',
      status: 'needs_repair',
      target: {
        appVersion: installedVersion,
        originAppVersion: originVersion,
        targetSourceCommit: installedCommit,
      },
      baseline: {
        appVersion: originVersion,
        sdkVersion: '5.9.0',
        sourceCommit: '2'.repeat(40),
      },
    })
    if (scenario === 'unsolvable') {
      expect(report?.conflicts).toEqual(conflicts)
      expect(backend.startForHandoff).not.toHaveBeenCalled()
      expect(runtime.operation).not.toHaveBeenCalledWith('swap', id, root)
    } else {
      expect(report?.recovery).toBe('retained_new_sdk_restored_data')
      expect(backend.stopBackend).toHaveBeenCalledOnce()
    }
  })
})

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

describe('故障报告与插件恢复', () => {
  it('reads a repair report with the frozen handoff fixtures and no backend', async () => {
    const { root, active, read } = startupFixture()
    const saveFixture = (name: Parameters<typeof handoffFixture>[0]) =>
      fs.writeFileSync(active, JSON.stringify(handoffFixture(name)))
    saveFixture('unsolvable')
    await expect(readStartupConflictReport(root)).resolves.toBeUndefined()
    const unsolvable = read()
    fs.writeFileSync(
      active,
      JSON.stringify({ ...unsolvable, kind: 'existing_install_repair', status: 'needs_repair' })
    )
    const before = fs.readFileSync(active)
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
    expect(fs.readFileSync(active)).toEqual(before)
    const enriched = JSON.parse(before.toString('utf8'))
    Object.assign(enriched.failureEvidence.conflicts[0], {
      displayName: 'MuMu',
      requirements: ['auto-mas-core==5.10.0b1'],
      dependents: ['托管插件'],
      affectedData: { scripts: 2, plans: 1, games: 0 },
    })
    fs.writeFileSync(active, JSON.stringify(enriched))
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
    fs.writeFileSync(active, JSON.stringify(enriched))
    await expect(readStartupConflictReport(root)).resolves.toMatchObject({
      outcome: 'failed',
      startupOutcome: 'startup_failed',
      recovery: 'retained_new_sdk_restored_data',
      conflicts: [expect.objectContaining({ reason: 'missing_version' })],
    })
    saveFixture('online-batch-success')
    await expect(readStartupConflictReport(root)).resolves.toBeUndefined()
  })

  it('checks the recovery manifest and leaves cleanup decisions to the caller', async () => {
    const { root, active } = startupFixture()
    fs.writeFileSync(active, '{}')
    const operation = vi
      .fn()
      .mockResolvedValueOnce(
        success({ recoveryResult: 'restored_previous', restoreManifest: active })
      )
      .mockResolvedValueOnce(success({ cleanupPending: true }))
    const handoff = new OperationHandoff({ operation }, root, root, id)
    await expect(handoff.recover()).resolves.toMatchObject({ restoreManifest: active })
    await expect(handoff.settle()).resolves.toBe(true)
    expect(fs.readFileSync(active, 'utf8')).toBe('{}')
  })

  it.each([
    'preparing',
    'draining_and_preparing',
    'backing_up',
    'swapping',
    'verifying_boot',
    'rolling_back',
  ] as const)('插件环境交接中断后按检查点续接或回退（%s）', async stage => {
    const { root, active, config, backend } = startupFixture()
    const repair = stage === 'preparing'
    const revert = stage === 'verifying_boot' || stage === 'rolling_back'
    const { target, baseline, lock } = fixture
    const candidate = { ...fixture.candidate, pluginPackages: ['old-plugin'] }
    const backup = revert
      ? { ...fixture.backup, ...writeBackupArchive(root, id, 'old-plugin-registry') }
      : fixture.backup
    const manifest = {
      ...fixture,
      backup,
      stage,
      status: 'in_progress',
      kind: repair ? 'existing_install_repair' : 'online_plugin_batch',
      candidate: repair ? null : candidate,
      failureEvidence: { excludedVersions: { 'old-plugin': ['1'] } },
    }
    fs.writeFileSync(active, JSON.stringify(manifest))
    const route = await checkStartupHandoff(root, target.appVersion, target.appVersion, true)
    expect(route?.action).toBe('plugins')
    revocation.baseline.mockResolvedValue({
      ...baseline,
      packages: new Map([['old-plugin', 'old']]),
    })
    revocation.input.mockResolvedValue({
      status: 'ok',
      readyToSolve: true,
      solverInput: { operationId: id, target },
      uninstallConflicts: [],
      plugins: [{ pluginName: 'old', packageName: 'old-plugin', installedVersion: '1' }],
    })
    revocation.read.mockImplementation(async (_, state, options) => {
      if (revert) {
        expect(typeof options.registryPath).toBe('string')
        expect(fs.readFileSync(options.registryPath!, 'utf8')).toBe('old-plugin-registry')
      } else
        expect(options.requestedInstalls).toMatchObject([
          { packageName: 'old-plugin', version: '2' },
        ])
      state.yanksStatus = 'ok'
    })
    const wheels = [
      { package: 'old-plugin', version: '2' },
      { package: 'requests', version: '1' },
    ]
    const runtime = {
      withOperationLease,
      run: vi.fn(async () =>
        success({ healthy: true, version: target.appVersion, commit: baseline.sourceCommit })
      ),
      baselineDigest: vi.fn(async () => success(baseline)),
      solveCandidate: vi.fn(async () => success({ lockSha256: lock.sha256, wheels })),
      prepareCandidate: vi.fn(async () => success({ ...candidate, operationId: id })),
      verifyCandidate: vi.fn(async () =>
        success({
          ...target,
          ...candidate,
          stagedSourceDir: '',
          operationId: id,
          verified: true,
          lockSha256: lock.sha256,
          wheels,
        })
      ),
      operation: vi.fn(async (command: string) => {
        switch (command) {
          case 'verify-takeover':
            return success({
              oldBackendExited: true,
              candidateVerification: {
                ...candidate,
                sourceDir: 'repo',
                lockSha256: lock.sha256,
                releases: wheels,
              },
            })
          case 'backup-quiescent':
            return success({
              oldBackendExited: true,
              backup: { ...fixture.backup, restoreRequiredBeforeConfigLoad: true },
            })
          case 'swap':
            return success({
              oldBackendExited: true,
              nextStage: 'verifying_boot',
              preservedPrevious: fixture.preservedPrevious,
            })
          case 'recover':
            return success({ recoveryResult: 'restored_previous', restoreManifest: active })
          case 'settle':
            return success({ cleanupPending: false })
          default:
            throw new Error(command)
        }
      }),
    }
    const confirm = vi.fn(async () => true)
    const result = await resumePluginChange(
      runtime,
      config,
      route!.checkpoint,
      new AbortController().signal,
      backend,
      confirm
    )
    expect(result).toBeUndefined()
    expect(confirm).toHaveBeenCalledTimes(repair ? 1 : 0)
    expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    expect(backend.startForHandoff).toHaveBeenCalledWith(
      expect.objectContaining({
        AUTO_MAS_OPERATION_ID: id,
        ...(revert ? { AUTO_MAS_RESTORE_MANIFEST: active } : {}),
      }),
      true,
      { requireBusinessReady: true }
    )
    const archived = JSON.parse(
      fs.readFileSync(path.join(path.dirname(active), 'history', id + '.json'), 'utf8')
    )
    expect(archived.status).toBe(revert ? 'rolled_back' : 'ready')
    if (!revert)
      expect(backend.startForHandoff).not.toHaveBeenCalledWith(
        expect.objectContaining({ AUTO_MAS_RESTORE_MANIFEST: expect.anything() }),
        true,
        expect.anything()
      )
  })

  it.each(['retained_new_sdk_restored_data', 'restored_previous'])(
    '换入前刷新撤包证据后，按原恢复结果识别新版基线（%s）',
    recoveryResult => {
      const { active, read } = startupFixture()
      const manifest = {
        ...fixture,
        kind: 'full_upgrade',
        restoredFromOperationId: id,
        failureEvidence: { recoveryResult },
      }
      const revision = JSON.stringify(manifest)
      fs.writeFileSync(active, revision)
      const session = new CheckpointSession(active, manifest, revision, () => {})
      session.update({ stage: 'backing_up', failureEvidence: { excludedVersions: {} } })
      expect(retainedUpgradeSdk(read())).toBe(recoveryResult === 'retained_new_sdk_restored_data')
    }
  )

  it('整包升级还原同批数据后允许确认卸载并回到新 SDK 准备阶段重算', async () => {
    const { root, active, config, read } = startupFixture()
    const manifest = {
      ...fixture,
      kind: 'full_upgrade',
      stage: 'rolling_back',
      status: 'needs_repair',
      target: {
        ...fixture.target,
        appVersion: installedVersion,
        originAppVersion: originVersion,
        sdkVersion: installedSdk,
        targetSourceCommit: installedCommit,
      },
      failureEvidence: {
        outcome: 'startup_failed',
        code: 'STARTUP_UPGRADE_INTERRUPTED',
        failedStage: 'verifying_boot',
        retryable: false,
        recoveryResult: 'retained_new_sdk_restored_data',
        excludedVersions: {},
      },
    }
    const revision = JSON.stringify(manifest)
    fs.writeFileSync(active, revision)
    const runtime = { withOperationLease, operation: vi.fn(async () => success()) }
    await confirmStartupRepair(runtime, config, { operationId: id, revision }, ['bad-plugin'], {
      'bad-plugin': ['1.0.0'],
    })
    const next = read()
    expect(next.operationId).not.toBe(id)
    expect(fs.existsSync(path.join(path.dirname(active), 'history', id + '.json'))).toBe(true)
    expect(next).toMatchObject({
      kind: 'full_upgrade',
      restoredFromOperationId: id,
      stage: 'preparing',
      status: 'needs_repair',
      baseline: { appVersion: originVersion },
      target: { originAppVersion: originVersion, appVersion: installedVersion },
      candidate: null,
      lock: null,
      backup: null,
      preservedPrevious: null,
      userDecisions: { confirmedUninstalls: ['bad-plugin'] },
      failureEvidence: {
        retryable: true,
        recoveryResult: 'retained_new_sdk_restored_data',
      },
    })
    await expect(
      checkStartupHandoff(root, installedVersion, originVersion, true)
    ).resolves.toMatchObject({
      action: 'install',
      checkpoint: { operationId: next.operationId },
    })
  })

  it('未落位 venv 的失败首装允许更高版本接管（即使 repo 已落位），已落位 venv 时拒绝覆盖', async () => {
    const { root, active } = startupFixture()
    const pending = pendingEarlierUpgrade()
    Object.assign(pending, {
      kind: 'first_run',
      stage: 'preparing',
      status: 'needs_repair',
      backup: null,
      preservedPrevious: null,
    })
    fs.writeFileSync(active, JSON.stringify(pending))
    await expect(
      checkStartupHandoff(root, installedVersion, undefined, true)
    ).resolves.toMatchObject({
      action: 'install',
    })
    fs.mkdirSync(path.join(root, 'repo'))
    await expect(
      checkStartupHandoff(root, installedVersion, undefined, true)
    ).resolves.toMatchObject({
      action: 'install',
    })
    fs.mkdirSync(path.join(root, 'runtime', 'environment', 'venv'), { recursive: true })
    await expect(
      checkStartupHandoff(root, installedVersion, undefined, true)
    ).rejects.toMatchObject({
      code: 'STARTUP_HANDOFF_TARGET_MISMATCH',
    })
  })

  it('下载中断后用旧版结算 T13 未应用的升级，不要求换入回执', async () => {
    const { root, active, config } = startupFixture()
    // T13 在安装器启动前由 fullUpgrade.test.ts 的等待接单场景写下此记录。
    const revision = fs.readFileSync(
      new URL('../../tests/fixtures/t13-unapplied-full-upgrade.json', import.meta.url),
      'utf8'
    )
    const pending = JSON.parse(revision)
    fs.writeFileSync(active, revision)
    const route = await checkStartupHandoff(root, originVersion, originVersion)
    expect(route?.action).toBe('cancelUpgrade')
    const runtime = {
      withOperationLease,
      operation: vi.fn(async (command: string) => {
        if (command !== 'settle') throw new Error('不应要求换入回执')
        return successFor(pending.operationId, { cleanupPending: false })
      }),
    }
    await cancelUnappliedFullUpgrade(
      runtime,
      root,
      config.dataRoot,
      route!.checkpoint,
      originVersion,
      originVersion
    )
    expect(runtime.operation.mock.calls.flat()).not.toContain('verify-takeover')
    expect(fs.existsSync(active)).toBe(false)
    const archived = path.join(path.dirname(active), 'history', pending.operationId + '.json')
    expect(JSON.parse(fs.readFileSync(archived, 'utf8')).status).toBe('cancelled')
  })

  it('未落盘的整包升级被用户取消后，重启旧版本自动路由至取消而不是永久锁死', async () => {
    const { root, active } = startupFixture()
    const pending = {
      ...fixture,
      kind: 'full_upgrade',
      stage: 'handoff_pending',
      status: 'waiting_handoff',
      target: {
        appVersion: installedVersion,
        originAppVersion: originVersion,
        targetSourceCommit: installedCommit,
        sdkVersion: installedSdk,
      },
      baseline: {
        ...fixture.baseline,
        appVersion: originVersion,
      },
      backup: null,
      preservedPrevious: null,
    }
    fs.writeFileSync(active, JSON.stringify(pending))
    await expect(checkStartupHandoff(root, originVersion, originVersion)).resolves.toMatchObject({
      action: 'cancelUpgrade',
      checkpoint: { operationId: pending.operationId },
    })
  })
})
