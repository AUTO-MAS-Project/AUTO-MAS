import { beforeEach, expect, it, vi } from 'vite-plus/test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { createHash } from 'node:crypto'
import {
  handoffFixture,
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
import { activeManifest, onlineBackup, OperationHandoff } from './operationHandoffService'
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

it.each([
  ['first_run', 'occupied'],
  ['full_upgrade', 'occupied'],
  ['full_upgrade', 'rename-failed'],
  ['first_run', 'moved'],
  ['first_run', 'unknown'],
  ['full_upgrade', 'partially-moved'],
  ['full_upgrade', 'yanked'],
  ['same_sdk_hot_update', 'moved'],
  ['same_sdk_hot_update', 'partially-moved'],
  ['same_sdk_hot_update', 'unverified'],
] as const)('重启会按实际磁盘状态和当前撤包结果继续换入（%s / %s）', async (kind, scenario) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'resume-installed-swap-'))
  try {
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
    fs.mkdirSync(path.dirname(activeManifest(root)), { recursive: true })
    fs.writeFileSync(activeManifest(root), JSON.stringify(manifest))
    const routed = await checkStartupHandoff(root, installedVersion, initialized, true)
    expect(routed?.checkpoint).toBeDefined()
    const read = () => JSON.parse(fs.readFileSync(activeManifest(root), 'utf8'))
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
      metadata.yanksStatus = scenario === 'yanked' ? 'yanked' : 'ok'
      if (scenario === 'yanked') metadata.excludedVersions['example-plugin'] = ['1']
    })
    const runtime = {
      withOperationLease: async <T>(callback: (assertHeld: () => void) => Promise<T>) =>
        callback(() => {}),
      operation: vi.fn(async (command: string) => {
        if (command === 'settle') return success({ cleanupPending: false })
        if (command === 'recover')
          return success({
            recoveryResult: 'restored_previous',
            dataRestored: true,
            skippedCommit: installedCommit,
            restoreManifest: activeManifest(root),
          })
        if (scenario === 'unverified' && read().stage === 'rolling_back')
          return success({
            oldBackendExited: true,
            sourceDir: `runtime/previous/${id}/repo`,
            venvDir: `runtime/previous/${id}/venv`,
          })
        return success({
          oldBackendExited: true,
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
    const backend = {
      startForHandoff: vi.fn(async () => {
        expect(read().stage).toBe(scenario === 'unverified' ? 'rolling_back' : 'verifying_boot')
        expect(save).not.toHaveBeenCalled()
        return { success: true }
      }),
      stopBackend: vi.fn(async () => ({ success: true })),
      activateAfterHandoff: vi.fn(async () => {}),
    }
    const result = await resumeInterruptedCandidateSwap(
      runtime,
      { mode: 'managed', appRoot: root, dataRoot: root, runtimePath: null },
      preset,
      routed!.checkpoint!,
      new AbortController().signal,
      backend,
      kind === 'same_sdk_hot_update' ? undefined : save
    )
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
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

it.each(['ready', 'yanked', 'unknown'] as const)(
  '已有安装只有预检通过才复用（%s）',
  async scenario => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'installed-startup-'))
    try {
      writeReleasePreset(root)
      fs.writeFileSync(path.join(root, 'resources/auto-mas-runtime.exe'), 'independently updated')
      const sdk = await readInstalledStartupSdk(root, installedVersion)
      expect(sdk).toBe(installedSdk)
      const runtime = {
        withOperationLease: async <T>(callback: (assertHeld: () => void) => Promise<T>) =>
          callback(() => {}),
        operation: vi.fn(),
        run: vi.fn(async () =>
          success({ healthy: true, version: installedVersion, commit: installedCommit })
        ),
        baselineDigest: vi.fn(async () =>
          success({ environmentDigest: 'sha256:' + sha256('installed') })
        ),
      }
      const config = { mode: 'managed' as const, runtimePath: null, appRoot: root, dataRoot: root }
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
        expect(fs.existsSync(activeManifest(root))).toBe(false)
      } else {
        expect(result).toMatchObject({
          outcome: scenario === 'unknown' ? 'query_incomplete' : 'unsolvable',
        })
        expect(JSON.parse(fs.readFileSync(activeManifest(root), 'utf8'))).toMatchObject({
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
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  }
)

it('核对安装器收据及每个预置文件，已就绪同版允许 Runtime 独立升级', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'startup-preset-'))
  try {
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
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

it.each(['ready', 'query-incomplete', 'wrong-source', 'boot-failed'] as const)(
  '首装只换入安装包对应的已核验候选（%s）',
  async scenario => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'first-run-handoff-'))
    try {
      const { lockSha256, platform } = writeReleasePreset(root)
      const preset = (await readStartupInstalledPreset(root, installedVersion))!
      const read = () => JSON.parse(fs.readFileSync(activeManifest(root), 'utf8'))
      const withOperationLease = async <T>(action: (assertHeld: () => void) => Promise<T>) =>
        action(() => {})
      const candidate = {
        operationId: id,
        venvDir: `runtime/candidates/${id}/venv`,
        candidateDigest: 'sha256:' + sha256('candidate'),
      }
      const runtime = {
        withOperationLease,
        run: vi.fn(async (argv: string[]) =>
          argv[1] === 'check'
            ? success({
                healthy: true,
                version: installedVersion,
                commit: scenario === 'wrong-source' ? '2'.repeat(40) : installedCommit,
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
          expect(
            fs.readFileSync(
              path.join(root, 'runtime-state', 'operations', id, 'native.uv.lock'),
              'utf8'
            )
          ).toBe(nativeLock)
          return success(candidate)
        }),
        verifyCandidate: vi.fn(async () =>
          success({
            ...candidate,
            verified: true,
            lockSha256,
            platform,
            stagedSourceDir: '',
            wheels: [{ package: 'auto-mas-maa-adapter', version: '0.1.4' }],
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
      revocation.read.mockImplementation(async (_source, metadata) => {
        if (scenario === 'query-incomplete')
          return { code: 'YANK_QUERY_INCOMPLETE', queryIncomplete: true, retryable: true }
        metadata.yanksStatus = 'ok'
      })
      const saveVersion = vi.fn()
      const backend = {
        startForHandoff: vi.fn(async () => {
          expect(read().stage).toBe('verifying_boot')
          expect(saveVersion).not.toHaveBeenCalled()
          return { success: scenario !== 'boot-failed' }
        }),
        activateAfterHandoff: vi.fn(async () => {
          expect(saveVersion).toHaveBeenCalledOnce()
          expect(fs.existsSync(activeManifest(root))).toBe(false)
        }),
        stopBackend: vi.fn(async () => ({ success: true })),
      }
      const config = { mode: 'managed' as const, runtimePath: null, appRoot: root, dataRoot: root }
      const report = await applyInstalledStartup(
        { ...runtime, solveCandidate: vi.fn(), baselineDigest: vi.fn() },
        config,
        preset,
        undefined,
        new AbortController().signal,
        backend,
        saveVersion
      )
      if (scenario === 'ready') {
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
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  }
)

it.each(['partial', 'unknown', 'origin', 'owner', 'backend', 'receipt'] as const)(
  '更高版本不能绕过交接守卫，原记录保持不变（%s）',
  async scenario => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'newer-install-'))
    try {
      const previous = pendingEarlierUpgrade()
      if (scenario === 'partial')
        Object.assign(previous, { stage: 'swapping', status: 'in_progress' })
      if (scenario === 'unknown') previous.handoffProtocol = 2
      if (scenario === 'origin') previous.baseline.appVersion = 'v5.4.0'
      const active = activeManifest(root)
      const original = JSON.stringify(previous)
      fs.mkdirSync(path.dirname(active), { recursive: true })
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
          withOperationLease: <T>(run: (held: () => void) => Promise<T>) => run(vi.fn()),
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
            { appRoot: root, dataRoot: root, mode: 'managed', runtimePath: null },
            receipt,
            (await route)!.checkpoint,
            new AbortController().signal,
            { startForHandoff: vi.fn(), stopBackend: vi.fn(), activateAfterHandoff: vi.fn() },
            vi.fn()
          )
        ).rejects.toThrow()
        expect(runtime.solveCandidate).not.toHaveBeenCalled()
        expect(operation).toHaveBeenCalledTimes(scenario === 'backend' ? 1 : 0)
      }
      expect(fs.readFileSync(active, 'utf8')).toBe(original)
      expect(fs.existsSync(path.join(path.dirname(active), 'history'))).toBe(false)
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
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
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'direct-install-handoff-'))
  try {
    const { lockSha256, platform } = writeReleasePreset(root)
    const preset = (await readStartupInstalledPreset(root, installedVersion, originVersion))!
    const stagedSourceDir = `runtime/candidates/${id}/repo`
    const candidate = {
      operationId: id,
      stagedSourceDir,
      venvDir: `runtime/candidates/${id}/venv`,
      candidateDigest: 'sha256:' + sha256('new candidate'),
    }
    const read = () => JSON.parse(fs.readFileSync(activeManifest(root), 'utf8'))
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
      withOperationLease: async <T>(action: (assertHeld: () => void) => Promise<T>) =>
        action(() => {}),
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
    const backend = {
      startForHandoff: vi.fn(async () => {
        expect(read().stage).toBe('verifying_boot')
        expect(saveVersion).not.toHaveBeenCalled()
        if (scenario === 'boot-threw') throw new Error('supervisor connection dropped')
        return { success: scenario !== 'boot-failed' }
      }),
      stopBackend: vi.fn(async () => ({ success: true })),
      activateAfterHandoff: vi.fn(async () => {
        expect(saveVersion).toHaveBeenCalledOnce()
        expect(fs.existsSync(activeManifest(root))).toBe(false)
      }),
    }
    const config = { mode: 'managed' as const, runtimePath: null, appRoot: root, dataRoot: root }
    const confirm = vi.fn(async () => scenario !== 'cancel')
    const superseded = pendingEarlierUpgrade()
    if (scenario === 'superseded') {
      fs.mkdirSync(path.dirname(activeManifest(root)), { recursive: true })
      fs.writeFileSync(activeManifest(root), JSON.stringify(superseded))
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
      fs.mkdirSync(path.dirname(activeManifest(root)), { recursive: true })
      fs.writeFileSync(activeManifest(root), JSON.stringify(previous))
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
      const history = path.join(
        path.dirname(activeManifest(root)),
        'history',
        superseded.operationId + '.json'
      )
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
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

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
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-hot-apply-'))
  const active = activeManifest(root)
  const config = { mode: 'managed' as const, appRoot: root, dataRoot: root, runtimePath: null }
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
  try {
    fs.mkdirSync(path.dirname(active), { recursive: true })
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
      const stage = JSON.parse(fs.readFileSync(active, 'utf8')).stage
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
      withOperationLease: <T>(action: (assertHeld: () => void) => Promise<T>) => action(vi.fn()),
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
    const backend = {
      startForHandoff: vi.fn(async () => {
        expect(JSON.parse(fs.readFileSync(active, 'utf8')).stage).toBe('verifying_boot')
        return { success: scenario !== 'boot-failed' }
      }),
      activateAfterHandoff: vi.fn(async () => {
        expect(fs.existsSync(active)).toBe(false)
      }),
      stopBackend: vi.fn(async () => ({ success: true })),
    }
    if (scenario === 'boot-failed')
      backend.startForHandoff
        .mockImplementationOnce(async () => ({ success: false }))
        .mockImplementationOnce(async () => {
          expect(JSON.parse(fs.readFileSync(active, 'utf8')).stage).toBe('rolling_back')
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
        expect(JSON.parse(fs.readFileSync(active, 'utf8')).stage).toBe('swapping')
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
      expect(JSON.parse(fs.readFileSync(active, 'utf8'))).toMatchObject({
        stage: 'backing_up',
        status: 'needs_repair',
      })
      expect(backend.startForHandoff).not.toHaveBeenCalled()
      expect(backend.activateAfterHandoff).not.toHaveBeenCalled()
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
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
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-hot-recover-'))
  const active = activeManifest(root)
  const ledger = path.join(path.dirname(active), 'skipped-commits.json')
  const archived = path.join(path.dirname(active), 'history', id + '.json')
  const originalCommits = ['b'.repeat(40)]
  const config = { mode: 'managed' as const, appRoot: root, dataRoot: root, runtimePath: null }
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
  try {
    fs.mkdirSync(path.dirname(active), { recursive: true })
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
        expect(JSON.parse(fs.readFileSync(active, 'utf8'))).toMatchObject({
          stage: 'completed',
          status: 'rolled_back',
        })
        return success({ cleanupPending: status === 'cleanup-pending' })
      }
      expect(JSON.parse(fs.readFileSync(active, 'utf8'))).toMatchObject({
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
      withOperationLease: <T>(action: (assertHeld: () => void) => Promise<T>) => action(vi.fn()),
    }
    const backend = {
      startForHandoff: vi.fn(async () => {
        expect(JSON.parse(fs.readFileSync(active, 'utf8'))).toMatchObject({
          stage: 'rolling_back',
          status: 'in_progress',
        })
        expect(
          JSON.parse(fs.readFileSync(active, 'utf8')).failureEvidence.restoredArchiveSha256
        ).toBeUndefined()
        return { success: status !== 'boot-failed' }
      }),
      stopBackend: vi.fn(async () => ({ success: true })),
      activateAfterHandoff: vi.fn(async () => {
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
      }),
    }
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
      expect(JSON.parse(fs.readFileSync(active, 'utf8')).status).toBe('needs_repair')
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
      expect(JSON.parse(fs.readFileSync(active, 'utf8'))).toMatchObject({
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
      expect(JSON.parse(fs.readFileSync(active, 'utf8'))).toMatchObject({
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
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

it.each([
  ['full_upgrade', '5.5.0', 'verifying_boot'],
  ['full_upgrade', '5.5.0', undefined],
] as const)(
  'rechecks an interrupted %s swap without changing its checkpoint (%s, %s)',
  async (kind, initialized, nextStage) => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-swap-check-'))
    const active = activeManifest(root)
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
    try {
      fs.mkdirSync(path.dirname(active), { recursive: true })
      fs.writeFileSync(active, revision)
      const route = await checkStartupHandoff(root, target.appVersion, initialized)
      expect(route?.checkpoint).toEqual({ operationId: id, revision })
      const operation = vi.fn(async () => success({ oldBackendExited: true, nextStage }))
      const runtime = {
        operation,
        withOperationLease: <T>(action: (assertHeld: () => void) => Promise<T>) => action(vi.fn()),
      }
      await expect(
        resumeInterruptedCandidateSwap(
          runtime,
          { appRoot: root, dataRoot: root, mode: 'managed', runtimePath: null },
          undefined,
          route!.checkpoint!,
          new AbortController().signal,
          { startForHandoff: vi.fn(), stopBackend: vi.fn(), activateAfterHandoff: vi.fn() }
        )
      ).rejects.toMatchObject({ code: 'STARTUP_HANDOFF_TARGET_MISMATCH' })
      expect(operation).not.toHaveBeenCalled()
      expect(fs.readFileSync(active, 'utf8')).toBe(revision)
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  }
)

it.each(['verifying_boot', 'rolling_back', 'restore fails', 'exit unconfirmed'] as const)(
  'restores interrupted full upgrades without admitting the business backend (%s)',
  async scenario => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-recover-'))
    const active = activeManifest(root)
    const manifest = handoffFixture('startup-handoff-success')
    manifest.stage = scenario === 'rolling_back' ? 'rolling_back' : 'verifying_boot'
    manifest.status = 'in_progress'
    const revision = JSON.stringify(manifest)
    try {
      fs.mkdirSync(path.dirname(active), { recursive: true })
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
          const checkpoint = JSON.parse(fs.readFileSync(active, 'utf8'))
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
        withOperationLease: <T>(action: (assertHeld: () => void) => Promise<T>) => action(vi.fn()),
      }
      const result = recoverInterruptedInstallation(runtime, root, root, route!.checkpoint!)
      if (scenario === 'restore fails' || scenario === 'exit unconfirmed') {
        await expect(result).rejects.toMatchObject({ code: 'HANDOFF_FAILED' })
        const persisted = JSON.parse(fs.readFileSync(active, 'utf8'))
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
      const persisted = JSON.parse(fs.readFileSync(active, 'utf8'))
      expect(persisted.status).toBe('needs_repair')
      expect(persisted.target).toEqual(manifest.target)
      expect(persisted.backup).toEqual(manifest.backup)
      expect(operation.mock.calls.map(call => call[0])).toEqual(['verify-takeover', 'recover'])
      await expect(readStartupConflictReport(root)).resolves.toMatchObject({
        code: 'STARTUP_UPGRADE_INTERRUPTED',
        recovery: 'retained_new_sdk_restored_data',
      })
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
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
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-settle-'))
    const active = activeManifest(root)
    const history = path.join(path.dirname(active), 'history', id + '.json')
    const previousVersion = fixture.target.appVersion
    const revision = JSON.stringify({ ...fixture, stage: 'completed', status: 'ready' })
    try {
      fs.mkdirSync(path.dirname(active), { recursive: true })
      fs.writeFileSync(active, revision)
      const startup = await checkStartupHandoff(root, previousVersion, previousVersion)
      expect(startup?.checkpoint).toEqual({ operationId: id, revision })
      const operation = vi.fn(async () => {
        if (scenario === 'record replaced') fs.writeFileSync(active, '{}')
        return success({ cleanupPending: scenario === 'cleanup pending' })
      })
      const runtime = {
        operation,
        withOperationLease: <T>(action: (assertHeld: () => void) => Promise<T>) => action(vi.fn()),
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
    } finally {
      fs.rmSync(root, { recursive: true, force: true })
    }
  }
)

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
    const saveFixture = (name: Parameters<typeof handoffFixture>[0]) =>
      fs.writeFileSync(manifest, JSON.stringify(handoffFixture(name)))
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

it.each([
  'preparing',
  'draining_and_preparing',
  'backing_up',
  'swapping',
  'verifying_boot',
  'rolling_back',
] as const)('插件环境交接中断后按检查点续接或回退（%s）', async stage => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'startup-plugins-'))
  try {
    const active = activeManifest(root)
    fs.mkdirSync(path.dirname(active), { recursive: true })
    const repair = stage === 'preparing'
    const revert = stage === 'verifying_boot' || stage === 'rolling_back'
    const { target, baseline, lock } = fixture
    const candidate = { ...fixture.candidate, pluginPackages: ['old-plugin'] }
    const manifest = {
      ...fixture,
      stage,
      status: 'in_progress',
      kind: repair ? 'existing_install_repair' : 'online_plugin_batch',
      candidate: repair ? null : candidate,
      failureEvidence: { excludedVersions: { 'old-plugin': ['1'] } },
    }
    fs.writeFileSync(active, JSON.stringify(manifest))
    const route = await checkStartupHandoff(root, target.appVersion, target.appVersion, true)
    expect(route?.action).toBe('plugins')
    revocation.baseline.mockResolvedValue(baseline)
    revocation.input.mockResolvedValue({
      status: 'ok',
      readyToSolve: true,
      solverInput: { operationId: id, target },
      uninstallConflicts: [],
      plugins: [{ pluginName: 'old', packageName: 'old-plugin', installedVersion: '1' }],
    })
    revocation.read.mockImplementation(async (_, state, options) => {
      if (revert) expect(revocation.restore).toHaveBeenCalledOnce()
      else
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
      withOperationLease: <T>(action: (held: () => void) => Promise<T>) => action(vi.fn()),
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
    const backend = {
      startForHandoff: vi.fn(async () => ({ success: true })),
      stopBackend: vi.fn(async () => ({ success: true })),
      activateAfterHandoff: vi.fn(async () => {}),
    }
    const confirm = vi.fn(async () => true)
    const result = await resumePluginChange(
      runtime,
      { mode: 'managed', appRoot: root, dataRoot: root, runtimePath: null },
      route!.checkpoint,
      new AbortController().signal,
      backend,
      confirm
    )
    expect(result).toBeUndefined()
    expect(confirm).toHaveBeenCalledTimes(repair ? 1 : 0)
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
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})
