import type { UpgradePreview } from './upgradePreview'
import { getLogger } from './logger'
import {
  createCommandId,
  createRuntimeClient,
  readSolverInputPreview,
  readReleaseMetadata,
  resolveSolverPython,
  solvePluginPreview,
  type ReleaseMetadata,
  type RuntimeLaunchConfig,
  type SolverInputPreview,
} from './runtime'
import {
  canonicalPackage,
  type ConflictPlugin,
  type OnlinePluginPreview,
  type PluginConflictReport,
  type PluginPreviewTarget,
} from './runtime/pluginConflictReport'

const logger = getLogger('插件预检')

export interface UpgradePreviewTarget {
  appVersion: string
  originAppVersion: string
  sdkVersion: string
  pythonVersion: string
  pyprojectToml: string
  uvLock: string
  materials?: UpgradePreview
}

type PreviewTarget =
  | { kind: 'plugin'; plugin: PluginPreviewTarget }
  | { kind: 'upgrade'; upgrade: UpgradePreviewTarget }

interface PreviewSession {
  operationId: string
  target: PreviewTarget
  choices: readonly ConflictPlugin[]
  release: ReleaseMetadata
  supportsSolve?: boolean
  uninstalls: string[]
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

  async open(target: PluginPreviewTarget): Promise<OnlinePluginPreview> {
    const name = /^[a-z\d][a-z\d_.-]{0,199}$/i
    const version = /^[a-z\d][a-z\d_.!+-]{0,99}$/i
    if (
      !target ||
      typeof target.pluginName !== 'string' ||
      !name.test(target.pluginName) ||
      typeof target.packageName !== 'string' ||
      !name.test(target.packageName) ||
      typeof target.version !== 'string' ||
      !version.test(target.version)
    )
      throw new Error('市场插件或版本无效')
    return this.start({ kind: 'plugin', plugin: target })
  }

  openUpgrade(target: UpgradePreviewTarget, signal?: AbortSignal): Promise<OnlinePluginPreview> {
    return this.start({ kind: 'upgrade', upgrade: target }, signal)
  }

  private start(target: PreviewTarget, signal?: AbortSignal) {
    if (this.current) throw new Error('已有插件预检正在进行')
    const session: PreviewSession = {
      operationId: createCommandId(),
      target,
      choices: [],
      release: (target.kind === 'upgrade' && target.upgrade.materials?.metadata) || {
        excludedVersions: Object.create(null),
      },
      uninstalls: [],
      retryable: false,
    }
    this.session = session
    return this.run(session, [], signal)
  }

  async solve(
    operationId: string,
    uninstalls?: readonly string[],
    signal?: AbortSignal
  ): Promise<OnlinePluginPreview> {
    const session = this.session
    if (!session || session.operationId !== operationId) throw new Error('预检已失效，请重新打开')
    if (this.current) throw new Error('已有插件预检正在进行')
    if (uninstalls === undefined && session.retryable)
      return this.run(session, session.uninstalls, signal)
    const allowed = new Set(session.choices.map(plugin => plugin.pluginName))
    if (!Array.isArray(uninstalls) || uninstalls.some(name => !allowed.has(name)))
      throw new Error('请选择当前预检列出的卸载项')
    return this.run(session, [...new Set(uninstalls)], signal)
  }

  private run(
    session: PreviewSession,
    uninstalls: string[],
    signal?: AbortSignal
  ): Promise<OnlinePluginPreview> {
    session.uninstalls = uninstalls
    session.retryable = false
    const controller = new AbortController()
    const control = signal ? AbortSignal.any([controller.signal, signal]) : controller.signal
    const operation = this.read(session, control, uninstalls).finally(() => {
      this.current = undefined
    })
    this.current = { controller, operation }
    return operation
  }

  private async read(
    session: PreviewSession,
    control: AbortSignal,
    uninstalls: string[]
  ): Promise<OnlinePluginPreview> {
    const { operationId, target } = session
    const plugin = target.kind === 'plugin' ? target.plugin : undefined
    const upgrade = target.kind === 'plugin' ? undefined : target.upgrade
    const materials = upgrade?.materials
    const source = { kind: 'online' as const, baseUrl: this.backendUrl() }
    // 整包确认要保留原生锁，插件中心仍使用可丢弃的尝试目录。
    const attemptId = materials ? operationId : createCommandId()
    const request = {
      operationKind: upgrade ? 'full_upgrade' : 'online_plugin_batch',
      operationId: attemptId,
      requestedInstalls: plugin ? [plugin] : [],
      target: upgrade && {
        appVersion: upgrade.appVersion,
        originAppVersion: upgrade.originAppVersion,
        sdkVersion: upgrade.sdkVersion,
        pythonVersion: upgrade.pythonVersion,
        ...materials?.identity,
      },
      pyprojectToml: upgrade?.pyprojectToml,
      uvLock: upgrade?.uvLock,
      confirmedUninstalls: uninstalls,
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
    const read = async (): Promise<OnlinePluginPreview> => {
      signal.throwIfAborted()
      if (session.supportsSolve === undefined) {
        const version = await client.run(['version'])
        signal.throwIfAborted()
        if (!version.success) throw new Error(version.result.message)
        session.supportsSolve =
          version.hello.capabilities.includes('candidate.solve.v1') &&
          (!materials || version.hello.capabilities.includes('operation.handoff.v1'))
      }
      if (!session.supportsSolve) return unsupported()

      const metadataError = await readReleaseMetadata(
        resolveSolverPython(config),
        session.release,
        {
          catalogTarget: materials?.catalogTarget ?? request.target,
          requestedInstalls: request.requestedInstalls,
          checkYanks: true,
        },
        signal
      )
      if (metadataError) return respondInputError(metadataError)
      const input = {
        ...request,
        catalog: session.release.catalog,
        excludedVersions: session.release.excludedVersions,
      }
      const readInput = (control: AbortSignal) => readSolverInputPreview(source, input, control)
      const preview = await readInput(signal)
      if (preview.status === 'error') return respondInputError(preview)
      session.choices = preview.plugins.filter(
        item => item.installedVersion !== null && item.pluginName !== plugin?.pluginName
      )
      if (uninstalls.some(name => !session.choices.some(item => item.pluginName === name)))
        return respondInputError({
          status: 'error',
          code: 'BASELINE_CHANGED',
          message: '已安装插件发生变化，请重新选择卸载项',
          retryable: true,
        })

      const { appVersion, sdkVersion } = preview.solverInput.target
      if (upgrade && !preview.baselineSdkVersion)
        return respondInputError({
          status: 'error',
          code: 'BASELINE_SDK_UNAVAILABLE',
          message: '未能读取当前环境的 auto-mas-core 版本，请重试',
          queryIncomplete: true,
          retryable: true,
        })
      const options = {
        operationId,
        attemptId,
        baseline: {
          appVersion: upgrade?.originAppVersion ?? appVersion,
          sdkVersion: preview.baselineSdkVersion ?? sdkVersion,
        },
        uninstalls,
        targetPackage: plugin && canonicalPackage(plugin.packageName),
        signal,
      }
      const result = materials
        ? await materials.solve(client, preview, options, config, readInput)
        : await solvePluginPreview(client, preview, options)
      if ('status' in result) return respondInputError(result)
      if ('report' in result) return respond(result.report)
      return { ...result, choices: session.choices }
    }

    // 整包预检停机超时后，命令可能永远收不到 close。让取消方继续核对写入状态。
    let rejectStop: ((error: unknown) => void) | undefined
    const stopFailed =
      materials &&
      new Promise<never>((_, reject) => {
        rejectStop = reject
      })
    let stopping: Promise<void> | undefined
    const stop = () => {
      if (materials && stopping) return stopping
      stopping = client.stop().catch(error => {
        logger.warn(`停止插件预检 Runtime 失败：${String(error)}`)
        rejectStop?.(error)
      })
      return stopping
    }
    signal.addEventListener('abort', stop, { once: true })
    try {
      return await (stopFailed ? Promise.race([read(), stopFailed]) : read())
    } finally {
      signal.removeEventListener('abort', stop)
      await stop()
    }
  }
}
