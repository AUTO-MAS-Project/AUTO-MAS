import { lstat, readFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { activeManifest } from './operationHandoffService'
import {
  createCommandId,
  createRuntimeClient,
  readSolverInputPreview,
  type RuntimeLaunchConfig,
  type RuntimeSolverSource,
  type SolverInputSource,
} from './runtime'
import { readStartupRepair } from './startupRecovery'
import {
  canonicalPackage,
  PluginConflictError,
  type OnlinePluginPreview,
  type PluginConflictReport,
} from './runtime/pluginConflictReport'

async function readRepairSources(appRoot: string, operationId: string) {
  const path = join(dirname(activeManifest(appRoot)), operationId, 'solver-input.json')
  try {
    const info = await lstat(path)
    if (!info.isFile() || info.size > 4 * 1024 * 1024) return
    const input = JSON.parse(await readFile(path, 'utf8'))
    if (
      input?.schemaVersion === 1 &&
      input.operationId === operationId &&
      Array.isArray(input.sources) &&
      input.sources.every(
        (source: RuntimeSolverSource | null) =>
          typeof source?.key === 'string' && typeof source.simpleUrl === 'string'
      )
    )
      return input.sources as RuntimeSolverSource[]
  } catch (error) {
    // 元数据查询未完成时，Runtime 可能还没收到任何求解输入。
    if ((error as NodeJS.ErrnoException)?.code !== 'ENOENT')
      throw new Error('原预检的求解输入无法读取')
  }
}

/** 修复预览用新的尝试编号，保留活跃记录和原来的锁与证据。 */
export class StartupPluginPreview {
  private current?: {
    controller: AbortController
    operation: Promise<OnlinePluginPreview | undefined>
  }
  private revision?: string
  private excludedVersions: Record<string, string[]> = {}

  constructor(private readonly launchConfig: () => RuntimeLaunchConfig) {}

  async cancel() {
    const current = this.current
    current?.controller.abort()
    await current?.operation.catch(() => {})
  }

  preview(operationId?: string, uninstalls?: readonly string[]) {
    if (this.current) throw new Error('已有启动修复预检正在进行')
    const controller = new AbortController()
    const operation = this.read(controller.signal, operationId, uninstalls).finally(() => {
      this.current = undefined
    })
    this.current = { controller, operation }
    return operation
  }

  private async read(signal: AbortSignal, requestedId?: string, uninstalls?: readonly string[]) {
    const config = this.launchConfig()
    if (config.mode !== 'managed') return
    const repair = await readStartupRepair(config.appRoot)
    if (!repair) return
    const { manifest, report, revision, operationId } = repair
    if (!['unsolvable', 'query_incomplete'].includes(report.outcome)) return
    const rerun = requestedId !== undefined
    if (
      rerun &&
      (requestedId !== operationId ||
        !Array.isArray(uninstalls) ||
        (!uninstalls.length && report.outcome !== 'query_incomplete'))
    )
      throw new Error('请为当前修复记录选择卸载项')
    if (rerun && this.revision !== revision) throw new Error('启动修复记录已变化，请重新打开应用')

    const kind = manifest.kind
    const target = manifest.target as Record<string, unknown> | null
    const baseline = manifest.baseline as Record<string, unknown> | null
    if (
      (kind !== 'existing_install_repair' &&
        kind !== 'first_run' &&
        kind !== 'full_upgrade' &&
        kind !== 'same_sdk_hot_update') ||
      typeof target?.appVersion !== 'string' ||
      typeof baseline?.appVersion !== 'string' ||
      typeof baseline.sdkVersion !== 'string'
    )
      return
    const candidate = manifest.candidate as Record<string, unknown> | null
    const staged = `runtime/candidates/${operationId}/repo`
    const venv = join(config.appRoot, 'runtime', 'environment', 'venv')
    const source: SolverInputSource = {
      kind: 'offline',
      dataRoot: config.dataRoot,
      repoRoot: join(config.appRoot, 'repo'),
      python:
        process.platform === 'win32'
          ? join(venv, 'Scripts', 'python.exe')
          : join(venv, 'bin', 'python'),
      stagedSourceRoot:
        candidate?.stagedSourceDir === staged ? join(config.appRoot, staged) : undefined,
    }
    if (this.revision !== revision) {
      const evidence = manifest.failureEvidence as { excludedVersions?: Record<string, string[]> }
      this.revision = revision
      this.excludedVersions = evidence.excludedVersions ?? {}
    }
    const attemptId = createCommandId()
    const request = {
      operationKind: kind,
      operationId: attemptId,
      target: {
        appVersion: target.appVersion,
        originAppVersion: target.originAppVersion ?? undefined,
        pythonVersion: target.pythonVersion ?? undefined,
        platform: target.platform ?? undefined,
        sdkVersion: target.sdkVersion ?? undefined,
        targetSourceCommit: target.targetSourceCommit ?? undefined,
        sourceChannel: target.sourceChannel ?? undefined,
      },
      excludedVersions: this.excludedVersions,
      sources: await readRepairSources(config.appRoot, operationId),
    }
    const initial = await readSolverInputPreview(source, request, signal)
    const choices =
      initial.status === 'ok'
        ? initial.plugins.filter(
            plugin => plugin.installedVersion !== null && plugin.effectiveSpecifier
          )
        : []
    const respond = (next: PluginConflictReport): OnlinePluginPreview => ({
      operationId,
      choices,
      report: { ...next, operationId },
    })
    const inputError = (code: string, message: string, queryIncomplete: boolean) =>
      respond({
        outcome: queryIncomplete ? 'query_incomplete' : 'failed',
        stage: 'candidate.input',
        code,
        message,
        retryable: queryIncomplete,
        conflicts: [],
      })
    if (!rerun) return respond(report)
    const chosen = [...new Set(uninstalls)]
    const allowed = new Set(choices.map(plugin => plugin.pluginName))
    if (chosen.some(name => !allowed.has(name))) {
      if (initial.status === 'error')
        return inputError(initial.code, initial.message, initial.queryIncomplete === true)
      return inputError('BASELINE_CHANGED', '已安装插件发生变化，请重新选择卸载项', true)
    }
    if (!config.runtimePath)
      return { operationId, choices: [] as const, availability: 'runtime_unsupported' as const }
    const client = createRuntimeClient({
      runtimePath: config.runtimePath,
      appRoot: config.appRoot,
      dataRoot: config.dataRoot,
    })
    const control = AbortSignal.any([signal, AbortSignal.timeout(210_000)])
    const stop = () => {
      void client.stop().catch(() => {})
    }
    control.throwIfAborted()
    control.addEventListener('abort', stop, { once: true })
    const check = async () => (await readStartupRepair(config.appRoot))?.revision === revision
    try {
      const version = await client.run(['version'])
      control.throwIfAborted()
      if (!version.success) throw new Error(version.result.message)
      if (!version.hello.capabilities.includes('candidate.solve.v1'))
        return { operationId, choices: [] as const, availability: 'runtime_unsupported' as const }
      const chosenRequest = { ...request, confirmedUninstalls: chosen }
      const preview = await readSolverInputPreview(
        { ...source, checkYanks: true },
        chosenRequest,
        control
      )
      if (preview.status === 'error') {
        if (preview.excludedVersions) this.excludedVersions = preview.excludedVersions
        return inputError(preview.code, preview.message, preview.queryIncomplete === true)
      }
      this.excludedVersions = preview.solverInput.excludedVersions ?? this.excludedVersions
      const verifyRequest = { ...chosenRequest, excludedVersions: this.excludedVersions }
      if (!(await check()))
        return inputError('REPAIR_CHANGED', '启动修复记录已变化，请重新打开应用', false)
      const run = await client.previewCandidate({
        operationId: attemptId,
        preview,
        baseline: {
          appVersion: baseline.appVersion,
          sdkVersion: baseline.sdkVersion,
          sourceCommit:
            typeof baseline.sourceCommit === 'string' ? baseline.sourceCommit : undefined,
          environmentDigest:
            typeof baseline.environmentDigest === 'string' ? baseline.environmentDigest : undefined,
          installedPluginsDigest:
            typeof baseline.installedPluginsDigest === 'string'
              ? baseline.installedPluginsDigest
              : undefined,
          revocationSnapshotDigest:
            typeof baseline.revocationSnapshotDigest === 'string'
              ? baseline.revocationSnapshotDigest
              : undefined,
        },
        stagedSourceDir: source.stagedSourceRoot ? staged : undefined,
      })
      control.throwIfAborted()
      const latest = await readSolverInputPreview(source, verifyRequest, control)
      if (!(await check()))
        return inputError('REPAIR_CHANGED', '启动修复记录已变化，请重新打开应用', false)
      if (latest.status === 'error')
        return inputError(latest.code, latest.message, latest.queryIncomplete === true)
      if (
        !preview.inputDigest ||
        latest.inputDigest !== preview.inputDigest ||
        !latest.readyToSolve
      )
        return inputError('BASELINE_CHANGED', '插件环境在求解期间发生变化，请重新预检', true)
      if (run.conflictReport) return respond(run.conflictReport)
      if (!run.success) throw new Error(run.result.message)
      const installed = new Map(
        preview.plugins.map(plugin => [
          canonicalPackage(plugin.packageName),
          plugin.installedVersion,
        ])
      )
      const wheels = run.result.details.wheels
      const resolved = Array.isArray(wheels)
        ? wheels.flatMap(wheel =>
            typeof wheel?.package === 'string' &&
            typeof wheel.version === 'string' &&
            installed.has(wheel.package) &&
            installed.get(wheel.package) !== wheel.version
              ? [{ packageName: wheel.package, version: wheel.version }]
              : []
          )
        : []
      return { operationId, choices, changes: { uninstalls: chosen, resolved } }
    } catch (error) {
      if (error instanceof PluginConflictError) {
        if (!(await check()))
          return inputError('REPAIR_CHANGED', '启动修复记录已变化，请重新打开应用', false)
        return respond(error.report)
      }
      throw error
    } finally {
      control.removeEventListener('abort', stop)
      await client.stop()
    }
  }
}
