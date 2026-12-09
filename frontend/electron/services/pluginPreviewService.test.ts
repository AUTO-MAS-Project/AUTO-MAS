import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { PluginPreviewService } from './pluginPreviewService'
import type { SolverInputPreview } from './runtime'

const boundary = vi.hoisted(() => ({
  read: vi.fn(),
  solve: vi.fn(),
  version: vi.fn(),
  stop: vi.fn(async () => {}),
}))

vi.mock('./runtime', () => ({
  createCommandId: () => '01K9T7E000A1B2C3D4E5F6G7H8',
  readSolverInputPreview: boundary.read,
  createRuntimeClient: () => ({
    run: boundary.version,
    previewCandidate: boundary.solve,
    stop: boundary.stop,
  }),
}))

const operationId = '01K9T7E000A1B2C3D4E5F6G7H8'
const target = { pluginName: 'new_adapter', packageName: 'new-adapter', version: '2.0' }
const removed = {
  pluginName: 'old_adapter',
  packageName: 'old-adapter',
  displayName: 'Old adapter',
  installedVersion: '1.0',
  effectiveSpecifier: 'old-adapter>=1.0',
  requiresDist: [],
  dependents: [],
  affectedData: { scripts: 2, plans: 1, games: 0 },
}
const retainedExclusions = { 'old-adapter': ['1.0'] }

function preview(inputDigest = 'preview', excludedVersions = {}): SolverInputPreview {
  return {
    status: 'ok',
    readyToSolve: true,
    inputDigest,
    solverInput: {
      schemaVersion: 1,
      operationId,
      target: {
        appVersion: 'v5.10.0-beta.1',
        sdkVersion: '5.10.0b1',
        pythonVersion: '3.12.13',
        platform: 'win32-x64',
      },
      hostDependencies: [],
      requirements: ['new-adapter==2.0'],
      excludedVersions,
    },
    plugins: [removed, { ...removed, ...target, installedVersion: null }],
    uninstallConflicts: [],
  }
}

function service() {
  return new PluginPreviewService(
    () => ({
      mode: 'managed',
      appRoot: 'unused',
      dataRoot: 'unused',
      runtimePath: 'mock-runtime',
    }),
    () => 'http://127.0.0.1:1'
  )
}

describe('插件中心重新预检', () => {
  beforeEach(() => {
    boundary.read.mockReset()
    boundary.solve.mockReset()
    boundary.version.mockReset().mockResolvedValue({
      success: true,
      hello: { capabilities: ['candidate.solve.v1'] },
    })
    boundary.stop.mockClear()
  })

  it('只求解明确选择的卸载项，撤包查询重试保留已收集排除，并返回脱敏预览', async () => {
    boundary.read
      .mockResolvedValueOnce(preview())
      .mockResolvedValueOnce({
        status: 'error',
        code: 'YANK_QUERY_INCOMPLETE',
        message: '查询未完成',
        queryIncomplete: true,
        retryable: true,
        excludedVersions: retainedExclusions,
      })
      .mockResolvedValueOnce(preview('updated', retainedExclusions))
      .mockResolvedValueOnce(preview('updated', retainedExclusions))
    boundary.solve.mockResolvedValue({
      success: true,
      result: {
        details: {
          wheels: [
            { package: 'new-adapter', version: '2.0', url: 'private', filename: 'private.whl' },
            { package: 'unrelated-dependency', version: '1.1' },
          ],
        },
      },
    })
    boundary.solve.mockResolvedValueOnce({
      success: false,
      conflictReport: {
        operationId,
        outcome: 'unsolvable',
        stage: 'candidate.solve',
        message: '无解',
        retryable: false,
        conflicts: [],
      },
    })
    const controller = service()
    await expect(controller.open(target)).resolves.toMatchObject({
      operationId,
      choices: [removed],
      report: { outcome: 'unsolvable' },
    })
    await expect(controller.solve(operationId, ['new_adapter'])).rejects.toThrow('请选择')
    await expect(controller.solve(operationId, ['old_adapter'])).resolves.toMatchObject({
      report: { outcome: 'query_incomplete', retryable: true },
    })
    expect(boundary.solve).toHaveBeenCalledOnce()
    await expect(controller.solve(operationId)).resolves.toEqual({
      operationId,
      choices: [removed],
      changes: {
        uninstalls: ['old_adapter'],
        resolved: [{ packageName: 'new-adapter', version: '2.0' }],
      },
    })
    expect(boundary.read).toHaveBeenNthCalledWith(
      3,
      expect.objectContaining({ checkYanks: true }),
      expect.objectContaining({
        operationId,
        requestedInstalls: [target],
        confirmedUninstalls: ['old_adapter'],
        excludedVersions: retainedExclusions,
      }),
      expect.any(AbortSignal)
    )
    expect(boundary.solve).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({
        operationId,
        preview: preview('updated', retainedExclusions),
      })
    )
    expect(boundary.stop).toHaveBeenCalledTimes(3)
  })

  it('首次查询未完成时，按原输入重试且无需选择卸载项', async () => {
    boundary.read
      .mockResolvedValueOnce({
        status: 'error',
        code: 'YANK_QUERY_INCOMPLETE',
        message: '查询未完成',
        queryIncomplete: true,
        retryable: true,
        excludedVersions: retainedExclusions,
      })
      .mockResolvedValue(preview('stable', retainedExclusions))
    boundary.solve.mockResolvedValue({
      success: true,
      result: { details: { wheels: [{ package: 'new-adapter', version: '2.0' }] } },
    })
    const controller = service()
    await expect(controller.open(target)).resolves.toMatchObject({
      report: { outcome: 'query_incomplete' },
    })
    await expect(controller.solve(operationId)).resolves.toMatchObject({
      changes: { uninstalls: [], resolved: [{ packageName: 'new-adapter', version: '2.0' }] },
    })
    expect(boundary.read).toHaveBeenLastCalledWith(
      expect.any(Object),
      expect.objectContaining({
        operationId,
        confirmedUninstalls: [],
        excludedVersions: retainedExclusions,
      }),
      expect.any(AbortSignal)
    )
  })

  it('求解结束时丢弃基线已变化的预览', async () => {
    boundary.read
      .mockResolvedValueOnce(preview())
      .mockResolvedValueOnce(preview('before'))
      .mockResolvedValueOnce(preview('after'))
    boundary.solve.mockResolvedValue({ success: true })
    boundary.solve.mockResolvedValueOnce({
      success: false,
      conflictReport: { outcome: 'unsolvable' },
    })
    const controller = service()
    await controller.open(target)
    await expect(controller.solve(operationId, ['old_adapter'])).resolves.toMatchObject({
      report: { code: 'BASELINE_CHANGED', retryable: true },
    })
    expect(boundary.stop).toHaveBeenCalledTimes(2)
  })

  it('旧 Runtime 保留原冲突界面，不读取卸载项或尝试求解', async () => {
    boundary.version.mockResolvedValue({ success: true, hello: { capabilities: [] } })
    const controller = service()
    await expect(controller.open(target)).resolves.toEqual({
      operationId,
      choices: [],
      availability: 'runtime_unsupported',
    })
    expect(boundary.read).not.toHaveBeenCalled()
    expect(boundary.solve).not.toHaveBeenCalled()
    expect(boundary.stop).toHaveBeenCalledOnce()
  })

  it('关闭预览会等 Runtime 收尾，取消后不再读取基线', async () => {
    boundary.read.mockResolvedValue(preview())
    const entered = Promise.withResolvers<void>()
    const running = Promise.withResolvers<unknown>()
    boundary.solve.mockResolvedValueOnce({
      success: false,
      conflictReport: { outcome: 'unsolvable' },
    })
    boundary.solve.mockImplementationOnce(() => {
      entered.resolve()
      return running.promise
    })
    const controller = service()
    await controller.open(target)
    boundary.stop.mockImplementationOnce(async () => {
      running.resolve({ success: false })
    })
    const attempt = controller.solve(operationId, ['old_adapter'])
    const cancelled = expect(attempt).rejects.toMatchObject({ name: 'AbortError' })
    await entered.promise
    await controller.cancel()
    await cancelled
    expect(boundary.read).toHaveBeenCalledTimes(2)
    await expect(controller.solve(operationId, ['old_adapter'])).rejects.toThrow('预检已失效')
  })
})
