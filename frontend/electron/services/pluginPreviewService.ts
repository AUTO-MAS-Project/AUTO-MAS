import { getLogger } from './logger'
import {
  createCommandId,
  createRuntimeClient,
  readSolverInputPreview,
  readReleaseMetadata,
  localReleaseSource,
  solvePluginPreview,
  type ReleaseMetadata,
  type RuntimeLaunchConfig,
  type SolverInputPreview,
} from './runtime'
import type {
  ConflictPlugin,
  OnlinePluginPreview,
  PluginConflictReport,
} from './runtime/pluginConflictReport'

const logger = getLogger('插件预检')

export interface UpgradePreviewTarget {
  appVersion: string
  originAppVersion: string
  sdkVersion: string
  pythonVersion: string
  pyprojectToml: string
  uvLock: string
}

interface PreviewSession {
  operationId: string
  target: UpgradePreviewTarget
  choices: readonly ConflictPlugin[]
  release: ReleaseMetadata
  supportsSolve?: boolean
  retryable: boolean
}

export class PluginPreviewService {
  private session?: PreviewSession
  private current?: { controller: AbortController; operation: Promise<OnlinePluginPreview> }

  constructor(
    private readonly launchConfig: () => RuntimeLaunchConfig,
    private readonly backendUrl: () => string
  ) {}

  async cancel(): Promise<void> {
    const current = this.current
    current?.controller.abort()
    this.session = undefined
    await current?.operation.catch(() => {})
  }

  openUpgrade(target: UpgradePreviewTarget, signal?: AbortSignal): Promise<OnlinePluginPreview> {
    if (this.current) throw new Error('已有插件预检正在进行')
    const session: PreviewSession = {
      operationId: createCommandId(),
      target,
      choices: [],
      release: { excludedVersions: Object.create(null) },
      retryable: false,
    }
    this.session = session
    return this.run(session, signal)
  }

  async solve(operationId: string): Promise<OnlinePluginPreview> {
    const session = this.session
    if (!session || session.operationId !== operationId) throw new Error('预检已失效，请重新打开')
    if (this.current) throw new Error('已有插件预检正在进行')
    if (!session.retryable) throw new Error('当前升级预检无法重试，请重新检查更新')
    return this.run(session)
  }

  private run(session: PreviewSession, signal?: AbortSignal): Promise<OnlinePluginPreview> {
    session.retryable = false
    const controller = new AbortController()
    const control = signal ? AbortSignal.any([controller.signal, signal]) : controller.signal
    const operation = this.read(session, control).finally(() => {
      this.current = undefined
    })
    this.current = { controller, operation }
    return operation
  }

  private async read(session: PreviewSession, control: AbortSignal): Promise<OnlinePluginPreview> {
    const { operationId, target: upgrade } = session
    const source = { kind: 'online' as const, baseUrl: this.backendUrl() }
    const attemptId = createCommandId()
    const request = {
      operationKind: 'full_upgrade',
      operationId: attemptId,
      requestedInstalls: [],
      target: {
        appVersion: upgrade.appVersion,
        originAppVersion: upgrade.originAppVersion,
        sdkVersion: upgrade.sdkVersion,
        pythonVersion: upgrade.pythonVersion,
      },
      pyprojectToml: upgrade.pyprojectToml,
      uvLock: upgrade.uvLock,
      confirmedUninstalls: [],
    }
    const respond = (report: PluginConflictReport): OnlinePluginPreview => {
      session.retryable = report.retryable
      return { operationId, choices: session.choices, report }
    }
    const respondInputError = (input: Extract<SolverInputPreview, { status: 'error' }>) =>
      respond({
        operationId,
        code: input.code,
        outcome: input.queryIncomplete ? 'query_incomplete' : 'failed',
        stage: 'candidate.input',
        message: input.message,
        ...(input.queryIssues && { queryIssues: input.queryIssues }),
        retryable: input.retryable === true,
        conflicts: [],
      })
    const unsupported = (): OnlinePluginPreview => {
      session.choices = []
      return { operationId, choices: [], availability: 'runtime_unsupported' }
    }
    const config = this.launchConfig()
    if (!config.runtimePath) return unsupported()
    const client = createRuntimeClient({
      runtimePath: config.runtimePath,
      appRoot: config.appRoot,
      dataRoot: config.dataRoot,
    })
    const timeout = AbortSignal.timeout(210_000)
    const signal = AbortSignal.any([control, timeout])
    const stop = () =>
      client.stop().catch(error => logger.warn(`停止插件预检 Runtime 失败：${String(error)}`))
    signal.addEventListener('abort', stop, { once: true })
    try {
      signal.throwIfAborted()
      if (session.supportsSolve === undefined) {
        const version = await client.run(['version'])
        signal.throwIfAborted()
        if (!version.success) throw new Error(version.result.message)
        session.supportsSolve = version.hello.capabilities.includes('candidate.solve.v1')
      }
      if (!session.supportsSolve) return unsupported()

      const metadataError = await readReleaseMetadata(
        localReleaseSource(config),
        session.release,
        {
          catalogTarget: request.target,
          checkYanks: true,
        },
        signal
      )
      if (metadataError) return respondInputError(metadataError)
      const preview = await readSolverInputPreview(
        source,
        {
          ...request,
          catalog: session.release.catalog,
          excludedVersions: session.release.excludedVersions,
        },
        signal
      )
      if (preview.status === 'error') return respondInputError(preview)
      session.choices = preview.plugins.filter(item => item.installedVersion !== null)
      if (!preview.baselineSdkVersion)
        return respondInputError({
          status: 'error',
          code: 'BASELINE_SDK_UNAVAILABLE',
          message: '未能读取当前环境的 auto-mas-core 版本，请重试',
          queryIncomplete: true,
          retryable: true,
        })
      const result = await solvePluginPreview(client, preview, {
        operationId,
        attemptId,
        baseline: {
          appVersion: upgrade.originAppVersion,
          sdkVersion: preview.baselineSdkVersion,
        },
        uninstalls: [],
        signal,
      })
      if ('report' in result) return respond(result.report)
      return { ...result, choices: session.choices }
    } finally {
      signal.removeEventListener('abort', stop)
      await stop()
    }
  }
}
