import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { activeManifest } from './operationHandoffService'
import { handoffFixture } from '../../tests/startupHandoff'
import { StartupPluginPreview } from './startupPluginPreview'
import { readStartupConflictReport } from './startupRecovery'

const boundary = vi.hoisted(() => ({
  read: vi.fn(),
  release: vi.fn(),
  solve: vi.fn(),
  run: vi.fn(),
  stop: vi.fn(),
}))

vi.mock('./updateStaging', () => ({ isPreviousHandoffOwnerAlive: async () => false }))
vi.mock('./runtime', () => ({
  createCommandId: () => '01K9T1S000B2C3D4E5F6G7H8J9',
  readSolverInputPreview: boundary.read,
  readReleaseMetadata: boundary.release,
  resolveSolverPython: ({ appRoot, dataRoot }: { appRoot: string; dataRoot: string }) => ({
    kind: 'offline',
    repoRoot: join(appRoot, 'repo'),
    dataRoot,
  }),
  solvePluginPreview: boundary.solve,
  createRuntimeClient: () => ({
    withOperationLease: <T>(action: (held: () => void) => Promise<T>) => action(vi.fn()),
    run: boundary.run,
    stop: boundary.stop,
  }),
}))

const record = handoffFixture('query-incomplete')
const id = record.operationId
const plugin = {
  pluginName: 'mumu',
  packageName: 'auto-mas-plugin-mumu',
  displayName: 'MuMu',
  installedVersion: '0.1.3',
  effectiveSpecifier: '>=0.1.3',
  requiresDist: [],
  dependents: [],
  affectedData: { scripts: 2, plans: 1, games: 0 },
}
const input = {
  status: 'ok',
  readyToSolve: true,
  inputDigest: 'actual-input',
  plugins: [plugin, { ...plugin, pluginName: 'maa', packageName: 'auto-mas-plugin-maa' }],
  uninstallConflicts: [],
  solverInput: { excludedVersions: record.failureEvidence.excludedVersions },
}

let root: string
let manifest: string
let service: StartupPluginPreview
beforeEach(async () => {
  vi.resetAllMocks()
  root = await mkdtemp(join(tmpdir(), 'startup-plugin-preview-'))
  manifest = activeManifest(root)
  await mkdir(dirname(manifest), { recursive: true })
  await writeFile(manifest, JSON.stringify(record))
  service = new StartupPluginPreview(() => ({
    mode: 'managed',
    runtimePath: join(root, 'runtime.exe'),
    appRoot: root,
    dataRoot: join(root, 'user-data'),
  }))
  boundary.read.mockResolvedValue(input)
  boundary.run.mockResolvedValue({
    success: true,
    hello: { capabilities: ['candidate.solve.v1'] },
  })
  boundary.stop.mockResolvedValue(undefined)
})

afterEach(async () => {
  await service.cancel()
  await rm(root, { recursive: true, force: true })
})

it('退出修复清理暂存源码后，重开仍按原目标提交预检', async () => {
  await writeFile(
    manifest,
    JSON.stringify({
      ...record,
      candidate: { stagedSourceDir: `runtime/candidates/${id}/repo` },
    })
  )
  await expect(service.preview(id)).resolves.toMatchObject({
    operationId: id,
    report: { outcome: 'query_incomplete' },
  })
  expect(boundary.read).toHaveBeenCalledWith(
    expect.objectContaining({ stagedSourceRoot: undefined }),
    expect.objectContaining({
      target: expect.objectContaining({ targetSourceCommit: record.target.targetSourceCommit }),
    }),
    expect.any(AbortSignal),
    undefined
  )
})

it('reads the startup report and previews an explicit selection through the local CLI', async () => {
  const original = await readFile(manifest)
  await expect(readStartupConflictReport(root)).resolves.toMatchObject({
    operationId: id,
    outcome: 'query_incomplete',
  })
  await expect(service.preview('01K9T1S000B2C3D4E5F6G7H8J8')).rejects.toThrow('修复记录已变化')
  expect(boundary.read).not.toHaveBeenCalled()
  await expect(service.preview(id)).resolves.toMatchObject({
    operationId: id,
    choices: expect.arrayContaining([plugin]),
    report: { outcome: 'query_incomplete' },
  })
  expect(boundary.solve).not.toHaveBeenCalled()
  boundary.solve.mockResolvedValue({
    operationId: id,
    changes: {
      uninstalls: ['mumu'],
      resolved: [{ packageName: 'auto-mas-plugin-maa', version: '0.2.0' }],
    },
  })
  await expect(service.preview(id, ['mumu'])).resolves.toMatchObject({
    operationId: id,
    changes: {
      uninstalls: ['mumu'],
      resolved: [{ packageName: 'auto-mas-plugin-maa', version: '0.2.0' }],
    },
  })
  expect(boundary.read).toHaveBeenCalledWith(
    expect.objectContaining({
      kind: 'offline',
      dataRoot: join(root, 'user-data'),
    }),
    expect.objectContaining({
      operationId: '01K9T1S000B2C3D4E5F6G7H8J9',
      confirmedUninstalls: ['mumu'],
      excludedVersions: record.failureEvidence.excludedVersions,
    }),
    expect.any(AbortSignal),
    undefined
  )
  expect(await readFile(manifest)).toEqual(original)
  await expect(service.confirm(id, 'stale')).rejects.toThrow('修复预览已失效')
  await service.confirm(id, '01K9T1S000B2C3D4E5F6G7H8J9')
  expect(JSON.parse(await readFile(manifest, 'utf8'))).toMatchObject({
    operationId: id,
    userDecisions: { confirmedUninstalls: ['mumu'] },
    failureEvidence: { retryable: true },
  })
  await expect(service.confirm(id, '01K9T1S000B2C3D4E5F6G7H8J9')).rejects.toThrow('修复预览已失效')
})

it('回退还原后按旧环境预览卸载，确认才保留旧记录并创建独立修复', async () => {
  const previous = handoffFixture('online-batch-success')
  const rollback = {
    ...previous,
    kind: 'same_sdk_hot_update',
    stage: 'rolling_back',
    status: 'needs_repair',
    target: { ...previous.target, targetSourceCommit: 'f'.repeat(40) },
    failureEvidence: {
      ...record.failureEvidence,
      outcome: 'unsolvable',
      recoveryResult: 'restored_previous',
      rollbackYanksStatus: 'yanked',
      restoredArchiveSha256: previous.backup.archiveSha256,
    },
  }
  const op = rollback.operationId
  await writeFile(manifest, JSON.stringify(rollback))
  await expect(service.preview(op)).resolves.toMatchObject({
    operationId: op,
    choices: expect.arrayContaining([plugin]),
  })
  expect(boundary.read).toHaveBeenCalledWith(
    expect.objectContaining({ stagedSourceRoot: undefined }),
    expect.objectContaining({
      operationKind: 'existing_install_repair',
      target: expect.objectContaining({
        targetSourceCommit: previous.baseline.sourceCommit,
      }),
    }),
    expect.any(AbortSignal),
    undefined
  )
  boundary.solve.mockResolvedValue({
    operationId: op,
    changes: { uninstalls: ['mumu'], resolved: [] },
  })
  const approved = await service.preview(op, ['mumu'])
  expect(JSON.parse(await readFile(manifest, 'utf8'))).toEqual(rollback)
  await service.confirm(op, approved!.attemptId!)
  const repair = JSON.parse(await readFile(manifest, 'utf8'))
  expect(repair).toMatchObject({
    kind: 'existing_install_repair',
    stage: 'preparing',
    status: 'needs_repair',
    userDecisions: { confirmedUninstalls: ['mumu'] },
    target: { targetSourceCommit: previous.baseline.sourceCommit },
    failureEvidence: { retryable: true, excludedVersions: record.failureEvidence.excludedVersions },
  })
  expect(repair.operationId).not.toBe(op)
  expect(repair.candidate).toBeUndefined()
  expect(repair.lock).toBeUndefined()
  expect(
    JSON.parse(await readFile(join(dirname(manifest), 'history', op + '.json'), 'utf8'))
  ).toEqual(rollback)
})

it('retries without uninstalls only while the latest outcome is query incomplete', async () => {
  const catalog = { status: 'ok' }
  boundary.release.mockImplementationOnce(async (_source, state) => {
    state.catalog = catalog
  })
  const oldInput = join(dirname(manifest), id, 'solver-input.json')
  await mkdir(dirname(oldInput))
  await writeFile(
    oldInput,
    JSON.stringify({
      schemaVersion: 1,
      operationId: id,
      hostDependencies: ['httpx>=0.28'],
      hostConstraints: ['httpx==0.28.1'],
    })
  )
  await service.preview()
  boundary.solve.mockResolvedValueOnce({
    operationId: id,
    report: { outcome: 'unsolvable', retryable: false, conflicts: [] },
  })
  await expect(service.preview(id, [])).resolves.toMatchObject({
    report: { outcome: 'unsolvable' },
  })
  await expect(service.preview(id, [])).rejects.toThrow('选择卸载项')
  boundary.solve.mockResolvedValueOnce({
    operationId: id,
    report: { outcome: 'query_incomplete', retryable: true, conflicts: [] },
  })
  await expect(service.preview(id, ['mumu'])).resolves.toMatchObject({
    report: { outcome: 'query_incomplete' },
  })
  boundary.solve.mockResolvedValueOnce({
    operationId: id,
    changes: { uninstalls: [], resolved: [] },
  })
  await expect(service.preview(id, [])).resolves.toMatchObject({ changes: { uninstalls: [] } })
  expect(boundary.read).toHaveBeenCalledTimes(4)
  expect(boundary.run).toHaveBeenCalledOnce()
  expect(boundary.read).toHaveBeenLastCalledWith(
    expect.objectContaining({ kind: 'offline' }),
    expect.objectContaining({
      catalog,
      hostDependencies: ['httpx>=0.28'],
      hostConstraints: ['httpx==0.28.1'],
      confirmedUninstalls: [],
    }),
    expect.any(AbortSignal),
    undefined
  )
})

it('rejects a stale repair record and a selection that was never offered', async () => {
  await service.preview()
  await expect(service.preview(id, ['not-installed'])).rejects.toThrow('选择卸载项')
  await writeFile(manifest, JSON.stringify({ ...record, updatedAt: '2026-12-09T00:00:00Z' }))
  await expect(service.preview(id, ['mumu'])).rejects.toThrow('修复记录已变化')
  expect(boundary.solve).not.toHaveBeenCalled()
})

it('每轮重新预检查新撤包并保留已有排除，查询未完成时停在求解前', async () => {
  const prior = record.failureEvidence.excludedVersions
  boundary.release.mockImplementation(async (_source, state, options) => {
    if (!options.checkYanks) return
    expect(state.yanksChecked).toBe(false)
    expect(state.excludedVersions).toMatchObject(prior)
    const previous = state.excludedVersions['test-plugin']
    state.excludedVersions['test-plugin'] = ['0.1.0']
    if (previous)
      return {
        code: 'YANK_QUERY_INCOMPLETE',
        message: '撤包查询未完成',
      }
    state.yanksChecked = true
  })
  await service.preview()
  boundary.solve.mockResolvedValue({
    operationId: id,
    report: { outcome: 'unsolvable', retryable: false, conflicts: [] },
  })
  await expect(service.preview(id, ['mumu'])).resolves.toMatchObject({
    report: { outcome: 'unsolvable' },
  })
  await expect(service.preview(id, ['maa'])).resolves.toMatchObject({
    report: { outcome: 'query_incomplete', code: 'YANK_QUERY_INCOMPLETE' },
  })
  expect(boundary.solve).toHaveBeenCalledOnce()
})
