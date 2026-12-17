import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { activeManifest } from './operationHandoffService'
import { StartupPluginPreview } from './startupPluginPreview'
import { readStartupConflictReport } from './startupRecovery'

const boundary = vi.hoisted(() => ({
  read: vi.fn(),
  release: vi.fn(),
  solve: vi.fn(),
  run: vi.fn(),
  stop: vi.fn(),
}))

vi.mock('./runtime', () => ({
  createCommandId: () => '01K9T1S000B2C3D4E5F6G7H8J9',
  readSolverInputPreview: boundary.read,
  readReleaseMetadata: boundary.release,
  resolveSolverPython: ({ appRoot, dataRoot }: { appRoot: string; dataRoot: string }) => ({
    kind: 'offline',
    repoRoot: join(appRoot, 'repo'),
    python: join(appRoot, 'venv', 'python'),
    dataRoot,
  }),
  solvePluginPreview: boundary.solve,
  createRuntimeClient: () => ({
    run: boundary.run,
    stop: boundary.stop,
  }),
}))

const record = JSON.parse(
  await readFile(
    new URL('../../../docs/fixtures/operation-handoff/query-incomplete.json', import.meta.url),
    'utf8'
  )
)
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
    expect.any(AbortSignal)
  )
  expect(await readFile(manifest)).toEqual(original)
})

it('retries without uninstalls only while the latest outcome is query incomplete', async () => {
  const catalog = { status: 'ok' }
  boundary.release.mockImplementation(async (_source, state) => {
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
    expect.any(AbortSignal)
  )
})

it('整包恢复后仅从现役新版环境取得修复选择，不运行残留的暂存工具', async () => {
  const staged = join(root, 'runtime/candidates', id, 'repo')
  await mkdir(staged, { recursive: true })
  await writeFile(
    manifest,
    JSON.stringify({
      ...record,
      kind: 'full_upgrade',
      stage: 'rolling_back',
      failureEvidence: {
        ...record.failureEvidence,
        outcome: 'startup_failed',
        recoveryResult: 'retained_new_sdk_restored_data',
      },
    })
  )
  await expect(service.preview(id)).resolves.toMatchObject({
    choices: expect.arrayContaining([plugin]),
  })
  expect(boundary.read.mock.calls[0][0]).toMatchObject({
    repoRoot: join(root, 'repo'),
    python: join(root, 'venv', 'python'),
  })
  expect(boundary.read.mock.calls[0][0].stagedSourceRoot).toBeUndefined()
})

it('rejects a stale repair record and a selection that was never offered', async () => {
  await service.preview()
  await expect(service.preview(id, ['not-installed'])).rejects.toThrow('选择卸载项')
  await writeFile(manifest, JSON.stringify({ ...record, updatedAt: '2026-12-09T00:00:00Z' }))
  await expect(service.preview(id, ['mumu'])).rejects.toThrow('修复记录已变化')
  expect(boundary.solve).not.toHaveBeenCalled()
})

it.each(['online_plugin_batch', 'same_sdk_hot_update'])(
  '回退后发现撤包允许按现役环境预选卸载 %s',
  async kind => {
    await mkdir(join(root, 'runtime/candidates', id, 'repo'), { recursive: true })
    await writeFile(
      manifest,
      JSON.stringify({
        ...record,
        kind,
        stage: 'rolling_back',
        failureEvidence: {
          ...record.failureEvidence,
          outcome: 'startup_failed',
          recoveryResult: 'restored_previous',
          code: 'VERSION_REVOKED',
        },
      })
    )
    await expect(service.preview(id)).resolves.toMatchObject({
      choices: expect.arrayContaining([plugin]),
    })
    const [source, request] = boundary.read.mock.calls[0]
    expect(source.stagedSourceRoot).toBeUndefined()
    expect(boundary.release.mock.calls[0][2].catalogTarget).toEqual({
      appVersion: record.baseline.appVersion,
      originAppVersion: record.baseline.appVersion,
    })
    expect(request.includePresets).toBe(false)
    expect(request).toMatchObject({
      operationKind: 'existing_install_repair',
      target: {
        appVersion: record.baseline.appVersion,
        targetSourceCommit: record.baseline.sourceCommit,
      },
    })
  }
)
