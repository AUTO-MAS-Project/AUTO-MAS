import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { activeManifest } from './operationHandoffService'
import { StartupPluginPreview } from './startupPluginPreview'
import { startupRepairFailure } from './startupRecovery'
import { PluginConflictError } from './runtime/pluginConflictReport'

const boundary = vi.hoisted(() => ({
  read: vi.fn(),
  solve: vi.fn(),
  run: vi.fn(),
  stop: vi.fn(),
}))

vi.mock('./runtime', () => ({
  createCommandId: () => '01K9T1S000B2C3D4E5F6G7H8J9',
  readSolverInputPreview: boundary.read,
  createRuntimeClient: () => ({
    run: boundary.run,
    previewCandidate: boundary.solve,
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

it('blocks normal backend startup and resolves an explicit selection through the local CLI', async () => {
  const original = await readFile(manifest)
  await expect(startupRepairFailure({ mode: 'managed', appRoot: root })).resolves.toMatchObject({
    success: false,
    runtimeFailure: { conflictReport: { operationId: id, outcome: 'query_incomplete' } },
  })
  await expect(service.preview()).resolves.toMatchObject({
    operationId: id,
    choices: expect.arrayContaining([plugin]),
    report: { outcome: 'query_incomplete' },
  })
  expect(boundary.solve).not.toHaveBeenCalled()
  boundary.solve.mockResolvedValue({
    success: true,
    result: { details: { wheels: [{ package: 'auto-mas-plugin-maa', version: '0.2.0' }] } },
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
      checkYanks: true,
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

it('keeps new withdrawal exclusions through a query failure and allows correcting an uninstall', async () => {
  await service.preview()
  const exclusions = {
    ...record.failureEvidence.excludedVersions,
    'auto-mas-plugin-other': ['1.0'],
  }
  boundary.read.mockResolvedValueOnce(input).mockResolvedValueOnce({
    status: 'error',
    code: 'YANK_QUERY_INCOMPLETE',
    message: '请求超时',
    queryIncomplete: true,
    retryable: true,
    excludedVersions: exclusions,
  })
  await expect(service.preview(id, ['mumu'])).resolves.toMatchObject({
    report: { outcome: 'query_incomplete', conflicts: [] },
  })
  expect(boundary.solve).not.toHaveBeenCalled()

  boundary.solve.mockRejectedValue(
    new PluginConflictError({
      operationId: '01K9T1S000B2C3D4E5F6G7H8J9',
      outcome: 'uninstall_blocked',
      stage: 'candidate.input',
      retryable: false,
      message: '仍有依赖者',
      conflicts: [
        { packageName: plugin.packageName, requirements: ['>=0.1.3'], dependents: ['MAA'] },
      ],
    })
  )
  await expect(service.preview(id, ['mumu'])).resolves.toMatchObject({
    operationId: id,
    report: { operationId: id, outcome: 'uninstall_blocked', conflicts: [{ dependents: ['MAA'] }] },
  })
  expect(boundary.read).toHaveBeenLastCalledWith(
    expect.objectContaining({ checkYanks: true }),
    expect.objectContaining({ excludedVersions: exclusions }),
    expect.any(AbortSignal)
  )
})

it('rejects a stale repair record and a selection that was never offered', async () => {
  await service.preview()
  await expect(service.preview(id, ['not-installed'])).resolves.toMatchObject({
    report: { code: 'BASELINE_CHANGED' },
  })
  await writeFile(manifest, JSON.stringify({ ...record, updatedAt: '2026-12-09T00:00:00Z' }))
  await expect(service.preview(id, ['mumu'])).rejects.toThrow('修复记录已变化')
  expect(boundary.solve).not.toHaveBeenCalled()
})
