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

interface PreviewSession {
  operationId: string
  target: PluginPreviewTarget
  choices: readonly ConflictPlugin[]
  excludedVersions: Record<string, string[]>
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
    if (this.current) throw new Error('已有插件预检正在进行')
    const session: PreviewSession = {
      operationId: createCommandId(),
      target,
      choices: [],
      excludedVersions: {},
    }
    this.session = session
    return this.run(session)
  }

  async solve(operationId: string, uninstalls: readonly string[]): Promise<OnlinePluginPreview> {
    const session = this.session
    if (!session || session.operationId !== operationId) throw new Error('预检已失效，请重新打开')
    if (this.current) throw new Error('已有插件预检正在进行')
    const allowed = new Set(session.choices.map(plugin => plugin.pluginName))
    if (
      !Array.isArray(uninstalls) ||
      !uninstalls.length ||
      uninstalls.some(name => !allowed.has(name))
    )
      throw new Error('请选择当前预检列出的卸载项')
    return this.run(session, [...new Set(uninstalls)])
  }

  private run(session: PreviewSession, uninstalls?: string[]): Promise<OnlinePluginPreview> {
    const controller = new AbortController()
    const operation = this.read(session, controller.signal, uninstalls).finally(() => {
      this.current = undefined
    })
    this.current = { controller, operation }
    return operation
  }

  private async read(
    session: PreviewSession,
    control: AbortSignal,
    uninstalls?: string[]
  ): Promise<OnlinePluginPreview> {
    const { operationId, target } = session
    const source = { kind: 'online' as const, baseUrl: this.backendUrl() }
    const request = {
      operationKind: 'online_plugin_batch',
      operationId,
      requestedInstalls: [target],
      confirmedUninstalls: uninstalls ?? [],
      excludedVersions: session.excludedVersions,
    }
    const respond = (report?: PluginConflictReport): OnlinePluginPreview => ({
      operationId,
      choices: session.choices,
      report,
    })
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

      const preview = await readSolverInputPreview(
        { ...source, checkYanks: uninstalls !== undefined },
        request,
        signal
      )
      if (preview.status === 'error') {
        if (preview.excludedVersions) session.excludedVersions = preview.excludedVersions
        return respondInputError(preview)
      }
      session.excludedVersions = preview.solverInput.excludedVersions ?? session.excludedVersions
      session.choices = preview.plugins.filter(
        plugin => plugin.installedVersion !== null && plugin.pluginName !== target.pluginName
      )
      if (!uninstalls) return respond()

      const { appVersion, sdkVersion } = preview.solverInput.target
      const run = await client.previewCandidate({
        operationId,
        preview,
        baseline: { appVersion, sdkVersion },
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
      const targetPackage = canonicalPackage(target.packageName)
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
