import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { createHash } from 'node:crypto'
import {
  handoffFixture,
  startupFixture,
  withOperationLease,
  success,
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
import type { RuntimeRunResult } from './runtime/client'
import {
  applyInstalledStartup,
  applyPreparedHotUpdate,
  checkInstalledEnvironment,
  checkStartupHandoff,
  resumePluginChange,
  readStartupConflictReport,
  recoverInterruptedInstallation,
  recoverInterruptedChange,
  resumeInterruptedCandidateSwap,
  settleStartupHandoff,
} from './startupRecovery'
import {
  readInstalledStartupSdk,
  readStartupInstalledPreset,
  readStartupInstallReceipt,
} from './startupInstalledPreset'

const previousOwner = vi.hoisted(() => ({ alive: vi.fn(async () => false) }))
const revocation = vi.hoisted(() => ({
  restore: vi.fn(),
  read: vi.fn(),
  baseline: vi.fn(),
  input: vi.fn(),
}))
vi.mock('./operationHandoffService', async original => ({
  ...(await original<typeof import('./operationHandoffService')>()),
  restoreStartupData: revocation.restore,
}))
vi.mock('./updateStaging', () => ({ isPreviousHandoffOwnerAlive: previousOwner.alive }))
vi.mock('./runtime/solverInputPreview', async original => ({
  ...(await original<typeof import('./runtime/solverInputPreview')>()),
  readReleaseMetadata: revocation.read,
  readHotUpdateBaseline: revocation.baseline,
  readSolverInputPreview: revocation.input,
}))

beforeEach(() => {
  revocation.restore.mockReset()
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
    ['full_upgrade', 'revoked-before-swap'],
    ['first_run', 'revoked-before-swap'],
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
    const untouched = scenario === 'revoked-before-swap'
    const retrySwap = scenario === 'occupied' || scenario === 'rename-failed'
    const candidateDigest = 'sha256:' + sha256('interrupted swap')
    const lockSha256 = sha256('lock')
    const manifest = {
      ...fixture,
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
        expect(options).toEqual({ checkYanks: true })
        expect(revocation.restore).not.toHaveBeenCalled()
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
      metadata.yanksStatus = untouched || scenario === 'yanked' ? 'yanked' : 'ok'
      if (metadata.yanksStatus === 'yanked') metadata.excludedVersions['example-plugin'] = ['1']
    })
    const runtime = {
      withOperationLease,
      operation: vi.fn(async (command: string) => {
        if (command === 'settle') return success({ cleanupPending: false })
        if (command === 'recover')
          return success({
            recoveryResult: 'restored_previous',
            dataRestored: true,
            skippedCommit: installedCommit,
            restoreManifest: active,
          })
        if (scenario === 'unverified' && read().stage === 'rolling_back')
          return success({
            oldBackendExited: true,
            sourceDir: `runtime/previous/${id}/repo`,
            venvDir: `runtime/previous/${id}/venv`,
          })
        return success({
          oldBackendExited: true,
          swapUnstarted: untouched,
          nextStage: command === 'swap' || scenario === 'moved' ? 'verifying_boot' : undefined,
          preservedPrevious: {
            venvDir: `runtime/previous/${id}/venv`,
            sourceDir: `runtime/previous/${id}/repo`,
          },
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
    if (untouched) {
      expect(result).toMatchObject({ retryable: true, startupOutcome: 'prepare_failed' })
      expect(read()).toMatchObject({
        stage: 'preparing',
        lock: null,
        failureEvidence: { excludedVersions: { 'example-plugin': ['1'] } },
      })
      expect((await checkStartupHandoff(root, installedVersion, initialized, true))?.action).toBe(
        'install'
      )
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
        ).resolves.toMatchObject({ action: 'resumeInstall', checkpoint: { operationId: id } })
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
    'reseed',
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
    let commit =
      scenario === 'wrong-source' || scenario === 'reseed' ? '2'.repeat(40) : installedCommit
    if (scenario === 'reseed') {
      fs.mkdirSync(path.join(root, 'repo'))
      fs.writeFileSync(
        active,
        JSON.stringify({
          ...fixture,
          kind: 'first_run',
          stage: 'preparing',
          status: 'in_progress',
          target: { appVersion: installedVersion },
          baseline: { sourceCommit: commit },
          installationReceiptSha256: preset.receiptSha256,
          failureEvidence: { excludedVersions: {} },
        })
      )
    }
    const runtime = {
      solveCandidate: vi.fn(async ({ solverInput }) => {
        expect(solverInput).toMatchObject({
          requirements: [name],
          excludedVersions: { [name]: ['0.1.4'] },
        })
        version = '0.1.5'
        fs.writeFileSync(lock, version)
        return success({ lockSha256: sha256(version) })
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
        if (command === 'seed-source') {
          if (scenario === 'reseed') commit = installedCommit
          return success({ oldBackendExited: true, sourceCommit: installedCommit })
        }
        if (command === 'backup-quiescent') {
          expect(read().stage).toBe('backing_up')
          return success({
            oldBackendExited: true,
            backup: {
              executor: 'none',
              verifiedAtStop: 'not_needed',
              directories: ['config', 'data', 'history'],
              backupId: null,
              archivePath: null,
              archiveSha256: null,
              completedAt: null,
              restoreRequiredBeforeConfigLoad: false,
            },
          })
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
    } else if (scenario === 'ready' || scenario === 'reseed' || replan) {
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

  it('新安装包可以接管未换入且因撤包失败的旧首装，不接管已换入记录', async () => {
    const { root, active } = startupFixture()
    const pending = pendingEarlierUpgrade()
    Object.assign(pending, {
      kind: 'first_run',
      status: 'needs_repair',
      stage: 'preparing',
      backup: null,
      preservedPrevious: null,
      installationReceiptSha256: sha256('previous'),
      failureEvidence: {
        code: 'STARTUP_PRESET_YANKED',
        outcome: 'unsolvable',
        failedStage: 'candidate.verify',
        excludedVersions: { plugin: ['1'] },
      },
    })
    pending.target.targetSourceCommit = 'a'.repeat(40)
    fs.writeFileSync(active, JSON.stringify(pending))
    expect((await checkStartupHandoff(root, installedVersion, undefined, true))?.action).toBe(
      'install'
    )
    fs.writeFileSync(active, JSON.stringify({ ...pending, stage: 'swapping' }))
    await expect(checkStartupHandoff(root, installedVersion)).rejects.toMatchObject({
      code: 'STARTUP_HANDOFF_TARGET_MISMATCH',
    })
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
    const runtime = {
      solveCandidate: vi.fn(async () =>
        scenario === 'unsolvable'
          ? {
              ...success(),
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
          : success({ lockSha256 })
      ),
      withOperationLease,
      run: vi.fn(async (argv: string[]) => {
        if (argv[1] === 'check')
          return success({ healthy: true, version: originVersion, commit: '2'.repeat(40) })
        if (argv[1] === 'stage')
          return success({ stagedSourceDir, commit: installedCommit, version: installedVersion })
        return success()
      }),
      baselineDigest: vi.fn(async () =>
        success({ environmentDigest: 'sha256:' + sha256('active') })
      ),
      prepareCandidate: vi.fn(async () => success(candidate)),
      verifyCandidate: vi.fn(async () =>
        success({
          ...candidate,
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
        if (operationId !== id) {
          const response = success({ oldBackendExited: true })
          response.hello.operationId = response.result.operationId = operationId
          return response
        }
        if (command === 'backup-quiescent') {
          expect(read().stage).toBe('backing_up')
          return success({
            oldBackendExited: true,
            backup: {
              ...fixture.backup,
              executor: 'runtime_startup',
              verifiedAtStop: 'created_quiescent',
              restoreRequiredBeforeConfigLoad: true,
            },
          })
        }
        if (command === 'swap') {
          expect(read().stage).toBe('swapping')
          return success({
            oldBackendExited: true,
            nextStage: 'verifying_boot',
            preservedPrevious: {
              venvDir: `runtime/previous/${id}/venv`,
              sourceDir: `runtime/previous/${id}/repo`,
            },
          })
        }
        if (command === 'recover') {
          expect(read().stage).toBe('rolling_back')
          return success({
            oldBackendExited: true,
            recoveryResult: 'retained_new_sdk_restored_data',
          })
        }
        if (command === 'settle') return success({ cleanupPending: false })
        return success({ oldBackendExited: true })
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
      path.join(root, stagedSourceDir)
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
        operationId: id,
        confirmedUninstalls: [],
      })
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
      expect(runtime.operation.mock.calls.flat()).not.toContain('backup-quiescent')
      return
    }
    expect(runtime.run).toHaveBeenCalledWith([
      'workspace',
      'stage',
      '--version',
      installedVersion,
      '--release-commit',
      installedCommit,
      '--operation-id',
      id,
    ])
    if (scenario === 'ready') {
      expect(report).toBeUndefined()
      expect(backend.startForHandoff).toHaveBeenCalledWith(
        {
          AUTO_MAS_OPERATION_ID: id,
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
    if (scenario === 'boot-failed')
      revocation.read.mockImplementationOnce(async (_, metadata, options) => {
        expect(options).toEqual({ checkYanks: true })
        expect(revocation.restore).not.toHaveBeenCalled()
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
              backupId: op,
              archivePath: `backup/AUTO-MAS-op-${op}.zip`,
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
            dataRestored: true,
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
        ...(scenario === 'boot-failed' ? ['verify-takeover', 'recover'] : []),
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
    'restore-failed',
    'activation-failed',
    'yanked',
    'incomplete',
    'cancelled',
  ] as const)('同 SDK 热更回退只还原一次，撤包复核成功后才重启（%s）', async status => {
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
    const manifest = {
      ...fixture,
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
    if (status === 'restore-failed') revocation.restore.mockRejectedValueOnce(new Error('bad zip'))
    revocation.read.mockImplementationOnce(async (source, state, options) => {
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
      expect(source.repoRoot).toBe(path.join(root, 'repo'))
      expect(options).toEqual({ checkYanks: true })
      expect(revocation.restore).toHaveBeenCalledTimes(status === 'runtime-restored' ? 0 : 1)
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
        failureEvidence: { rollbackYanksStatus: 'pending' },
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
      expect(read().failureEvidence.restoredArchiveSha256).toBeUndefined()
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
        'settle',
      ])
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
      expect(backend.startForHandoff).toHaveBeenCalledExactlyOnceWith(
        {
          AUTO_MAS_OPERATION_ID: id,
          AUTO_MAS_START_REASON: 'update_restart',
          AUTO_MAS_TIMED_RESUME_FROM: '2026-12-07T02:08:30.000Z',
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
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
      expect(read().status).toBe('needs_repair')
      expect(backend.startForHandoff).toHaveBeenCalledOnce()
      expect(backend.stopBackend).toHaveBeenCalledOnce()
    } else if (status === 'activation-failed') {
      await expect(result).rejects.toMatchObject({ code: 'STARTUP_HANDOFF_RECOVERY_FAILED' })
      expect(backend.stopBackend).toHaveBeenCalledOnce()
      expect(fs.existsSync(archived)).toBe(true)
    } else if (status === 'restore-failed') {
      await expect(result).resolves.toMatchObject({
        code: 'STARTUP_RESTORE_FAILED',
        retryable: true,
      })
      expect(revocation.read).not.toHaveBeenCalled()
    } else if (status === 'cancelled') {
      await expect(result).rejects.toMatchObject({ name: 'AbortError' })
      expect(read()).toMatchObject({
        stage: 'rolling_back',
        status: 'in_progress',
        failureEvidence: {
          ...manifest.failureEvidence,
          restoredArchiveSha256: manifest.backup.archiveSha256,
        },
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
    expect(revocation.restore).toHaveBeenCalledTimes(status === 'runtime-restored' ? 0 : 1)
    expect(JSON.parse(fs.readFileSync(ledger, 'utf8')).commits).toEqual([
      ...originalCommits,
      target.targetSourceCommit,
    ])

    if (status === 'incomplete' || status === 'cancelled' || status === 'restore-failed') {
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
      expect(revocation.restore).toHaveBeenCalledTimes(status === 'restore-failed' ? 2 : 1)
      expect(backend.startForHandoff).toHaveBeenCalledOnce()
      expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    }
  })

  it.each([
    ['full_upgrade', '5.5.0', 'verifying_boot'],
    ['full_upgrade', '5.5.0', undefined],
  ] as const)(
    'rechecks an interrupted %s swap without changing its checkpoint (%s, %s)',
    async (kind, initialized, nextStage) => {
      const { root, active, config, backend } = startupFixture()
      const target = {
        ...fixture.target,
        appVersion: 'v5.6.0',
        originAppVersion: 'v5.5.0',
        targetSourceCommit: 'a'.repeat(40),
      }
      const revision = JSON.stringify({
        ...fixture,
        kind,
        target,
        stage: 'swapping',
        status: 'in_progress',
      })
      fs.writeFileSync(active, revision)
      const route = await checkStartupHandoff(root, target.appVersion, initialized)
      expect(route?.checkpoint).toEqual({ operationId: id, revision })
      const operation = vi.fn(async () => success({ oldBackendExited: true, nextStage }))
      const runtime = {
        operation,
        withOperationLease,
      }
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
    }
  )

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
    'revoked-online',
    'revoked-repair',
    'verifying_boot',
    'rolling_back',
  ] as const)('插件环境交接中断后按检查点续接或回退（%s）', async stage => {
    const { root, active, config, backend } = startupFixture()
    const revoked = stage === 'revoked-online' || stage === 'revoked-repair'
    const repair = stage === 'preparing' || stage === 'revoked-repair'
    const revert = stage === 'verifying_boot' || stage === 'rolling_back'
    const { target, baseline, lock } = fixture
    const candidate = { ...fixture.candidate, pluginPackages: ['old-plugin'] }
    const manifest = {
      ...fixture,
      stage: revoked ? 'backing_up' : stage,
      status: 'in_progress',
      kind: repair ? 'existing_install_repair' : 'online_plugin_batch',
      candidate: repair && !revoked ? null : candidate,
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
    let yanked = false
    revocation.read.mockImplementation(async (_, state, options) => {
      if (revoked && !yanked) {
        yanked = true
        state.yanksStatus = 'yanked'
        state.excludedVersions['old-plugin'].push('2')
        return
      }
      if (revert) expect(revocation.restore).toHaveBeenCalledOnce()
      else
        expect(options.requestedInstalls).toMatchObject([
          { packageName: 'old-plugin', version: revoked ? '3' : '2' },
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
      solveCandidate: vi.fn(async () => success({ lockSha256: lock.sha256 })),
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
              swapUnstarted: true,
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
    if (revoked) {
      expect(result).toMatchObject({ retryable: true, code: 'STARTUP_HANDOFF_CANDIDATE_YANKED' })
      expect(runtime.operation.mock.calls.flat()).not.toContain('swap')
      const retry = await checkStartupHandoff(root, target.appVersion, target.appVersion, true)
      expect(retry?.action).toBe('plugins')
      wheels[0].version = '3'
      await expect(
        resumePluginChange(
          runtime,
          config,
          retry!.checkpoint,
          new AbortController().signal,
          backend,
          confirm
        )
      ).resolves.toBeUndefined()
      expect(revocation.input.mock.calls.at(-1)?.[1].excludedVersions).toEqual({
        'old-plugin': ['1', '2'],
      })
    } else expect(result).toBeUndefined()
    expect(confirm).toHaveBeenCalledTimes(repair || revoked ? 1 : 0)
    expect(backend.activateAfterHandoff).toHaveBeenCalledOnce()
    expect(backend.startForHandoff).toHaveBeenCalledWith(
      expect.objectContaining({ AUTO_MAS_OPERATION_ID: id }),
      true,
      { requireBusinessReady: true }
    )
    const archived = JSON.parse(
      fs.readFileSync(path.join(path.dirname(active), 'history', id + '.json'), 'utf8')
    )
    expect(archived.status).toBe(revert ? 'rolled_back' : 'ready')
    expect(revocation.restore).toHaveBeenCalledTimes(revert ? 1 : 0)
    expect(backend.startForHandoff).not.toHaveBeenCalledWith(
      expect.objectContaining({ AUTO_MAS_RESTORE_MANIFEST: expect.anything() }),
      true,
      expect.anything()
    )
  })
})
