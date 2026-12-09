import {
  createCommandId,
  createRuntimeClient,
  readSolverInputPreview,
  type RuntimeLaunchConfig,
  type SolverInputPreview,
} from './runtime'
import {
  canonicalPackage,
  PluginConflictError,
  type ConflictPlugin,
  type OnlinePluginPreview,
  type PluginConflictReport,
  type PluginPreviewTarget,
} from './runtime/pluginConflictReport'

export interface UpgradePreviewTarget {
  appVersion: string
  originAppVersion: string
  sdkVersion: string
  baselineSdkVersion: string
  pythonVersion: string
  pyprojectToml: string
  uvLock: string
}

type PreviewTarget =
  | { kind: 'plugin'; plugin: PluginPreviewTarget }
  | { kind: 'upgrade'; upgrade: UpgradePreviewTarget }

interface PreviewSession {
  operationId: string
  target: PreviewTarget
  choices: readonly ConflictPlugin[]
  excludedVersions: Record<string, string[]>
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
      excludedVersions: {},
      uninstalls: [],
      retryable: false,
    }
    this.session = session
    return this.run(session, [], signal)
  }

  async solve(operationId: string, uninstalls?: readonly string[]): Promise<OnlinePluginPreview> {
    const session = this.session
    if (!session || session.operationId !== operationId) throw new Error('预检已失效，请重新打开')
    if (this.current) throw new Error('已有插件预检正在进行')
    if (uninstalls === undefined && session.retryable) return this.run(session, session.uninstalls)
    const allowed = new Set(session.choices.map(plugin => plugin.pluginName))
    if (
      !Array.isArray(uninstalls) ||
      !uninstalls.length ||
      uninstalls.some(name => !allowed.has(name))
    )
      throw new Error('请选择当前预检列出的卸载项')
    return this.run(session, [...new Set(uninstalls)])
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
    const upgrade = target.kind === 'upgrade' ? target.upgrade : undefined
    const source = {
      kind: 'online' as const,
      baseUrl: this.backendUrl(),
      resolveCatalog: target.kind === 'upgrade',
    }
    const request = {
      operationKind: upgrade ? 'full_upgrade' : 'online_plugin_batch',
      operationId,
      requestedInstalls: plugin ? [plugin] : [],
      target: upgrade && {
        appVersion: upgrade.appVersion,
        originAppVersion: upgrade.originAppVersion,
        sdkVersion: upgrade.sdkVersion,
        pythonVersion: upgrade.pythonVersion,
      },
      pyprojectToml: upgrade?.pyprojectToml,
      uvLock: upgrade?.uvLock,
      confirmedUninstalls: uninstalls,
      excludedVersions: session.excludedVersions,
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
    const stop = () => {
      void client.stop().catch(() => {})
    }
    signal.addEventListener('abort', stop, { once: true })
    try {
      signal.throwIfAborted()
      const version = await client.run(['version'])
      signal.throwIfAborted()
      if (!version.success) throw new Error(version.result.message)
      if (!version.hello.capabilities.includes('candidate.solve.v1')) return unsupported()

      const preview = await readSolverInputPreview({ ...source, checkYanks: true }, request, signal)
      if (preview.status === 'error') {
        if (preview.excludedVersions) session.excludedVersions = preview.excludedVersions
        return respondInputError(preview)
      }
      session.excludedVersions = preview.solverInput.excludedVersions ?? session.excludedVersions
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
      const run = await client.previewCandidate({
        operationId,
        preview,
        baseline: {
          appVersion: upgrade?.originAppVersion ?? appVersion,
          sdkVersion: upgrade?.baselineSdkVersion ?? sdkVersion,
        },
      })
      signal.throwIfAborted()
      if (run.conflictReport) return respond(run.conflictReport)
      if (!run.success) throw new Error(run.result.message)

      const latest = await readSolverInputPreview(
        source,
        { ...request, excludedVersions: session.excludedVersions },
        signal
      )
      if (latest.status === 'error') return respondInputError(latest)
      if (
        !preview.inputDigest ||
        latest.inputDigest !== preview.inputDigest ||
        !latest.readyToSolve
      ) {
        return respondInputError({
          status: 'error',
          code: 'BASELINE_CHANGED',
          message: '插件环境在求解期间发生变化，请重新预检',
          retryable: true,
        })
      }

      const wheels: unknown = run.result.details.wheels
      const targetPackage = plugin && canonicalPackage(plugin.packageName)
      const installed = new Map(
        latest.plugins.map(plugin => [
          canonicalPackage(plugin.packageName),
          plugin.installedVersion,
        ])
      )
      const resolved = Array.isArray(wheels)
        ? wheels.flatMap(wheel => {
            if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string') return []
            if (
              wheel.package !== targetPackage &&
              (!installed.has(wheel.package) || installed.get(wheel.package) === wheel.version)
            )
              return []
            return [{ packageName: wheel.package, version: wheel.version }]
          })
        : []
      return { operationId, choices: session.choices, changes: { uninstalls, resolved } }
    } catch (error) {
      if (error instanceof PluginConflictError) return respond(error.report)
      throw error
    } finally {
      signal.removeEventListener('abort', stop)
      await client.stop()
    }
  }
}
