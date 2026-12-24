import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { PluginPreviewService } from './pluginPreviewService'
import type { SolverInputPreview } from './runtime'

const boundary = vi.hoisted(() => ({
  read: vi.fn(),
  release: vi.fn(),
  solve: vi.fn(),
  version: vi.fn(),
  stop: vi.fn(async () => {}),
}))

vi.mock('./runtime', () => ({
  createCommandId: () => '01K9T7E000A1B2C3D4E5F6G7H8',
  readSolverInputPreview: boundary.read,
  readReleaseMetadata: boundary.release,
  localReleaseSource: () => ({}),
  solvePluginPreview: boundary.solve,
  createRuntimeClient: () => ({
    run: boundary.version,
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

function preview(excludedVersions = {}): SolverInputPreview {
  return {
    status: 'ok',
    readyToSolve: true,
    baselineSdkVersion: '5.9.0.dev2',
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

describe('在线插件预检', () => {
  beforeEach(() => {
    boundary.read.mockReset().mockResolvedValue(preview())
    boundary.release.mockReset()
    boundary.solve.mockReset().mockResolvedValue({
      operationId,
      changes: {
        uninstalls: ['old_adapter'],
        resolved: [{ packageName: 'new-adapter', version: '2.0' }],
      },
    })
    boundary.version.mockReset().mockResolvedValue({
      success: true,
      hello: { capabilities: ['candidate.solve.v1'] },
    })
    boundary.stop.mockReset().mockResolvedValue(undefined)
  })

  it('经 T02 保留部分撤回事实，改选后只构造一次 T06 输入', async () => {
    boundary.release
      .mockResolvedValueOnce(undefined)
      .mockImplementationOnce(async (_source, state) => {
        state.excludedVersions = retainedExclusions
        return {
          code: 'YANK_QUERY_INCOMPLETE',
          queryIssues: [{ reason: 'timeout' }],
          message: '查询未完成',
          queryIncomplete: true,
          retryable: true,
        }
      })
    boundary.solve.mockResolvedValueOnce({
      operationId,
      report: { outcome: 'unsolvable', retryable: false },
    })
    const controller = service()
    await expect(controller.open(target)).resolves.toMatchObject({
      operationId,
      choices: [removed],
      report: { outcome: 'unsolvable' },
    })
    await expect(controller.solve(operationId, ['new_adapter'])).rejects.toThrow('请选择')
    await expect(controller.solve(operationId, ['old_adapter'])).resolves.toMatchObject({
      report: {
        outcome: 'query_incomplete',
        retryable: true,
        queryIssues: [{ reason: 'timeout' }],
      },
    })
    expect(boundary.solve).toHaveBeenCalledOnce()
    await expect(controller.solve(operationId)).resolves.toMatchObject({
      operationId,
      choices: [removed],
      changes: { uninstalls: ['old_adapter'] },
    })
    expect(boundary.read).toHaveBeenCalledTimes(2)
    expect(boundary.read).toHaveBeenLastCalledWith(
      { kind: 'online', baseUrl: 'http://127.0.0.1:1' },
      expect.objectContaining({
        requestedInstalls: [target],
        confirmedUninstalls: ['old_adapter'],
        excludedVersions: retainedExclusions,
      }),
      expect.any(AbortSignal)
    )
    expect(boundary.version).toHaveBeenCalledOnce()
  })

  it('升级使用后端实际 SDK 和同一次预检的目标发行表', async () => {
    const catalog = { status: 'ok' }
    boundary.release.mockImplementationOnce(async (_source, state) => {
      state.catalog = catalog
    })
    await service().openUpgrade({
      appVersion: 'v5.10.0-beta.1',
      originAppVersion: 'v5.9.0',
      sdkVersion: '5.10.0b1',
      pythonVersion: '3.12.13',
      pyprojectToml: '',
      uvLock: '',
    })
    expect(boundary.read).toHaveBeenCalledExactlyOnceWith(
      expect.any(Object),
      expect.objectContaining({ catalog }),
      expect.any(AbortSignal)
    )
    expect(boundary.solve).toHaveBeenCalledWith(
      expect.any(Object),
      expect.any(Object),
      expect.objectContaining({ baseline: { appVersion: 'v5.9.0', sdkVersion: '5.9.0.dev2' } })
    )
  })

  it('整包升级无法读取基线 SDK 时可以重试，且不会把目标 SDK 当作基线', async () => {
    boundary.read.mockResolvedValueOnce({ ...preview(), baselineSdkVersion: null })
    const controller = service()
    await expect(
      controller.openUpgrade({
        appVersion: 'v5.10.0-beta.1',
        originAppVersion: 'v5.9.0',
        sdkVersion: '5.10.0b1',
        pythonVersion: '3.12.13',
        pyprojectToml: '',
        uvLock: '',
      })
    ).resolves.toMatchObject({
      choices: [removed],
      report: { code: 'BASELINE_SDK_UNAVAILABLE', outcome: 'query_incomplete', retryable: true },
    })
    expect(boundary.solve).not.toHaveBeenCalled()
    await expect(controller.solve(operationId)).resolves.toHaveProperty('changes')
  })

  it.each(['plugin', 'upgrade'] as const)('%s 预检区分沿用原选择和明确清空', async kind => {
    const incomplete = {
      operationId,
      report: { outcome: 'query_incomplete', retryable: true },
    }
    boundary.solve.mockResolvedValue(incomplete)
    const controller = service()
    const initial =
      kind === 'plugin'
        ? controller.open(target)
        : controller.openUpgrade({
            appVersion: 'v5.10.0-beta.1',
            originAppVersion: 'v5.9.0',
            sdkVersion: '5.10.0b1',
            pythonVersion: '3.12.13',
            pyprojectToml: '',
            uvLock: '',
          })
    await expect(initial).resolves.toMatchObject({ ...incomplete, choices: [removed] })

    async function expectSelection(selection: string[] | undefined, confirmedUninstalls: string[]) {
      await expect(controller.solve(operationId, selection)).resolves.toMatchObject(incomplete)
      expect(boundary.read).toHaveBeenLastCalledWith(
        expect.any(Object),
        expect.objectContaining({ confirmedUninstalls }),
        expect.any(AbortSignal)
      )
    }

    await expectSelection(undefined, [])
    await expectSelection(['old_adapter'], ['old_adapter'])
    await expectSelection(undefined, ['old_adapter'])
    await expectSelection([], [])
    await expectSelection(undefined, [])
  })

  it('旧 Runtime 保留原冲突界面，不读取卸载项或尝试求解', async () => {
    boundary.version.mockResolvedValue({ success: true, hello: { capabilities: [] } })
    await expect(service().open(target)).resolves.toEqual({
      operationId,
      choices: [],
      availability: 'runtime_unsupported',
    })
    expect(boundary.read).not.toHaveBeenCalled()
    expect(boundary.release).not.toHaveBeenCalled()
    expect(boundary.solve).not.toHaveBeenCalled()
  })

  it('关闭预览会等 Runtime 收尾并清除会话', async () => {
    const entered = Promise.withResolvers<void>()
    const running = Promise.withResolvers<void>()
    boundary.solve.mockResolvedValueOnce({
      operationId,
      report: { outcome: 'unsolvable', retryable: false },
    })
    boundary.solve.mockImplementationOnce(async (_client, _input, { signal }) => {
      entered.resolve()
      await running.promise
      signal.throwIfAborted()
    })
    const controller = service()
    await controller.open(target)
    boundary.stop.mockImplementationOnce(async () => {
      running.resolve()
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
