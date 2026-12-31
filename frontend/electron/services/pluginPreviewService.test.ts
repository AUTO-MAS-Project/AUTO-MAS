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
const upgrade = {
  appVersion: 'v5.10.0-beta.1',
  originAppVersion: 'v5.9.0',
  sdkVersion: '5.10.0b1',
  pythonVersion: '3.12.13',
  pyprojectToml: '',
  uvLock: '',
}
const installed = {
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
      requirements: ['old-adapter>=1.0'],
      excludedVersions,
    },
    plugins: [installed],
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

describe('应用升级插件预检', () => {
  beforeEach(() => {
    boundary.read.mockReset().mockResolvedValue(preview())
    boundary.release.mockReset()
    boundary.solve.mockReset().mockResolvedValue({
      operationId,
      changes: {
        uninstalls: [],
        resolved: [{ packageName: 'old-adapter', version: '2.0' }],
      },
    })
    boundary.version.mockReset().mockResolvedValue({
      success: true,
      hello: { capabilities: ['candidate.solve.v1'] },
    })
    boundary.stop.mockReset().mockResolvedValue(undefined)
  })

  it('T02 查询未完成时保留已知撤包信息，重试后仅构造一次 T06 输入', async () => {
    boundary.release.mockImplementationOnce(async (_source, state) => {
      state.excludedVersions = retainedExclusions
      return {
        code: 'YANK_QUERY_INCOMPLETE',
        queryIssues: [{ reason: 'timeout' }],
        message: '查询未完成',
        queryIncomplete: true,
        retryable: true,
      }
    })
    const controller = service()
    await expect(controller.openUpgrade(upgrade)).resolves.toMatchObject({
      report: {
        outcome: 'query_incomplete',
        retryable: true,
        queryIssues: [{ reason: 'timeout' }],
      },
    })
    expect(boundary.solve).not.toHaveBeenCalled()
    await expect(controller.solve(operationId)).resolves.toMatchObject({
      operationId,
      choices: [installed],
      changes: { uninstalls: [] },
    })
    expect(boundary.read).toHaveBeenCalledExactlyOnceWith(
      { kind: 'online', baseUrl: 'http://127.0.0.1:1' },
      expect.objectContaining({
        operationKind: 'full_upgrade',
        requestedInstalls: [],
        confirmedUninstalls: [],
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
    await service().openUpgrade(upgrade)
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
    await expect(controller.openUpgrade(upgrade)).resolves.toMatchObject({
      choices: [installed],
      report: { code: 'BASELINE_SDK_UNAVAILABLE', outcome: 'query_incomplete', retryable: true },
    })
    expect(boundary.solve).not.toHaveBeenCalled()
    await expect(controller.solve(operationId)).resolves.toHaveProperty('changes')
  })

  it('本地旧交接阻断时不可重试升级，也不会发起求解', async () => {
    boundary.release.mockResolvedValueOnce({
      code: 'LEGACY_INSTALLATION_INCOMPLETE',
      message: 'plugins/pypi/site-packages.previous',
      retryable: false,
    })
    const controller = service()
    await expect(controller.openUpgrade(upgrade)).resolves.toMatchObject({
      report: { code: 'LEGACY_INSTALLATION_INCOMPLETE', outcome: 'failed', retryable: false },
    })
    await expect(controller.solve(operationId)).rejects.toThrow('无法重试')
    expect(boundary.read).not.toHaveBeenCalled()
    expect(boundary.solve).not.toHaveBeenCalled()
  })

  it('旧 Runtime 保留原冲突界面，不读取卸载项或尝试求解', async () => {
    boundary.version.mockResolvedValue({ success: true, hello: { capabilities: [] } })
    await expect(service().openUpgrade(upgrade)).resolves.toEqual({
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
      report: { outcome: 'query_incomplete', retryable: true },
    })
    boundary.solve.mockImplementationOnce(async (_client, _input, { signal }) => {
      entered.resolve()
      await running.promise
      signal.throwIfAborted()
    })
    const controller = service()
    await controller.openUpgrade(upgrade)
    boundary.stop.mockImplementationOnce(async () => {
      running.resolve()
    })
    const attempt = controller.solve(operationId)
    const cancelled = expect(attempt).rejects.toMatchObject({ name: 'AbortError' })
    await entered.promise
    await controller.cancel()
    await cancelled
    expect(boundary.read).toHaveBeenCalledTimes(2)
    await expect(controller.solve(operationId)).rejects.toThrow('预检已失效')
  })
})
