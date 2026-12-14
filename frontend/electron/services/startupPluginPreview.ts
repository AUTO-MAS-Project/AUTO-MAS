import { lstat, readFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { readUpdateTargetDependencies } from './appUpdateService'
import { readBackendDocument } from './backendConfig'
import { getLogger } from './logger'
import { activeManifest } from './operationHandoffService'
import {
  createCommandId,
  createRuntimeClient,
  readSolverInputPreview,
  readReleaseMetadata,
  resolveSolverPython,
  solvePluginPreview,
  type ReleaseMetadata,
  type RuntimeSolverInput,
  type RuntimeLaunchConfig,
  type RuntimeSolverSource,
} from './runtime'
import { confirmStartupRepair, readStartupRepair, restoredRepairTarget } from './startupCheckpoint'
import {
  type ConflictPlugin,
  type OnlinePluginPreview,
  type PluginConflictReport,
} from './runtime/pluginConflictReport'

const logger = getLogger('启动修复预检')

async function readPreviousSolverInput(appRoot: string, operationId: string) {
  const path = join(dirname(activeManifest(appRoot)), operationId, 'solver-input.json')
  try {
    const info = await lstat(path)
    if (!info.isFile() || info.size > 4 * 1024 * 1024) return
    const input = JSON.parse(await readFile(path, 'utf8'))
    if (input?.schemaVersion !== 1 || input.operationId !== operationId) return
    const strings = (value: unknown): value is string[] =>
      Array.isArray(value) && value.every(item => typeof item === 'string')
    return {
      sources:
        Array.isArray(input.sources) &&
        input.sources.every(
          (source: RuntimeSolverSource | null) =>
            typeof source?.key === 'string' && typeof source.simpleUrl === 'string'
        )
          ? (input.sources as RuntimeSolverSource[])
          : undefined,
      hostDependencies: strings(input.hostDependencies) ? input.hostDependencies : undefined,
      hostConstraints: strings(input.hostConstraints) ? input.hostConstraints : undefined,
    }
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
  private session?: {
    revision: string
    release: ReleaseMetadata
    choices: readonly ConflictPlugin[]
    report: PluginConflictReport
    approvedPreview?: { attemptId: string; operationId: string; uninstalls: readonly string[] }
    supportsSolve?: boolean
    host?: Awaited<ReturnType<typeof readUpdateTargetDependencies>>
  }

  constructor(private readonly launchConfig: () => RuntimeLaunchConfig) {}

  async confirm(operationId: string, attemptId: string) {
    const session = this.session
    const preview = session?.approvedPreview
    const config = this.launchConfig()
    if (
      this.current ||
      !session ||
      !preview ||
      preview.operationId !== operationId ||
      preview.attemptId !== attemptId ||
      config.mode !== 'managed' ||
      !config.runtimePath
    )
      throw new Error('修复预览已失效，请重新预检')
    session.approvedPreview = undefined
    const client = createRuntimeClient({
      runtimePath: config.runtimePath,
      appRoot: config.appRoot,
      dataRoot: config.dataRoot,
    })
    await confirmStartupRepair(
      client,
      config,
      { operationId, revision: session.revision },
      preview.uninstalls,
      session.release.excludedVersions
    )
  }

  async cancel() {
    const current = this.current
    current?.controller.abort()
    this.session = undefined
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
    if (requestedId !== undefined && requestedId !== operationId)
      throw new Error('启动修复记录已变化，请重新打开应用')
    const rerun = uninstalls !== undefined
    if (rerun && this.session?.revision !== revision)
      throw new Error('启动修复记录已变化，请重新打开应用')
    const evidence = manifest.failureEvidence as { excludedVersions?: Record<string, string[]> }
    const session: NonNullable<typeof this.session> =
      this.session?.revision === revision
        ? this.session
        : {
            revision,
            report,
            release: {
              excludedVersions: Object.assign(Object.create(null), evidence.excludedVersions),
            },
            choices: [],
          }
    this.session = session
    session.approvedPreview = undefined
    const chosen = [...new Set(uninstalls)]
    if (
      rerun &&
      (requestedId !== operationId ||
        !Array.isArray(uninstalls) ||
        (!chosen.length && session.report.outcome !== 'query_incomplete') ||
        chosen.some(name => !session.choices.some(choice => name === choice.pluginName)))
    )
      throw new Error('请为当前修复记录选择卸载项')

    const restored = restoredRepairTarget(manifest)
    const kind = restored ? 'existing_install_repair' : manifest.kind
    const target = (restored ?? manifest.target) as Record<string, unknown> | null
    const baseline = manifest.baseline as RuntimeSolverInput['baseline'] | null
    if (!restored && manifest.stage !== 'preparing') return
    if (
      (kind !== 'existing_install_repair' &&
        !(kind === 'online_plugin_batch' && Array.isArray(manifest.replanPackages)) &&
        kind !== 'first_run' &&
        kind !== 'full_upgrade' &&
        kind !== 'same_sdk_hot_update') ||
      typeof target?.appVersion !== 'string' ||
      typeof baseline?.appVersion !== 'string' ||
      typeof baseline.sdkVersion !== 'string'
    )
      return
    const respond = (next: PluginConflictReport): OnlinePluginPreview => {
      session.report = { recovery: report.recovery, ...next, operationId }
      return { operationId, choices: session.choices, report: session.report }
    }
    const inputError = (code: string, message: string, queryIncomplete: boolean) =>
      respond({
        outcome: queryIncomplete ? 'query_incomplete' : 'failed',
        stage: 'candidate.input',
        code,
        message,
        retryable: queryIncomplete,
        conflicts: [],
      })
    const unsupported = () =>
      ({ operationId, choices: [], availability: 'runtime_unsupported' }) as const
    if (rerun && !config.runtimePath) return unsupported()

    const python = resolveSolverPython(config)
    const candidate = manifest.candidate as Record<string, unknown> | null
    const staged = `runtime/candidates/${operationId}/repo`
    let stagedSourceRoot: string | undefined
    if (!restored && candidate?.stagedSourceDir === staged) {
      const path = join(config.appRoot, staged)
      const info = await lstat(path).catch((error: NodeJS.ErrnoException) => {
        // 退出修复可能已丢弃候选；仍以记录的目标提交取得预检输入。
        if (error.code !== 'ENOENT') throw error
      })
      if (info && !info.isDirectory())
        return inputError('REPAIR_STAGED_SOURCE_INVALID', '无法验证本次预检的暂存源码目录', false)
      if (info) stagedSourceRoot = path
    }
    const source = { ...python, stagedSourceRoot }
    const attemptId = createCommandId()
    const previous = restored
      ? undefined
      : await readPreviousSolverInput(config.appRoot, operationId)
    const origin = typeof target.originAppVersion === 'string' ? target.originAppVersion : undefined
    const catalogNeeded =
      kind === 'first_run' ||
      kind === 'full_upgrade' ||
      (kind === 'existing_install_repair' && !!origin)
    const current = AbortSignal.any([signal, AbortSignal.timeout(210_000)])
    const client =
      rerun && config.runtimePath
        ? createRuntimeClient({
            runtimePath: config.runtimePath,
            appRoot: config.appRoot,
            dataRoot: config.dataRoot,
          })
        : undefined
    const stop = () =>
      client?.stop().catch(error => logger.warn(`停止启动修复预检 Runtime 失败：${String(error)}`))
    current.throwIfAborted()
    current.addEventListener('abort', stop, { once: true })
    const check = async () => (await readStartupRepair(config.appRoot))?.revision === revision
    try {
      if (client && session.supportsSolve === undefined) {
        const version = await client.run(['version'])
        current.throwIfAborted()
        if (!version.success) throw new Error(version.result.message)
        session.supportsSolve = version.hello.capabilities.includes('candidate.solve.v1')
      }
      if (session.supportsSolve === false) return unsupported()

      if (rerun) session.release.yanksChecked = false
      const metadataError = await readReleaseMetadata(
        stagedSourceRoot ? { ...source, repoRoot: stagedSourceRoot } : source,
        session.release,
        {
          catalogTarget: catalogNeeded
            ? {
                appVersion: target.appVersion,
                originAppVersion: origin,
                manifest: join(
                  source.stagedSourceRoot ?? source.repoRoot,
                  'res',
                  'version-plugins.json'
                ),
              }
            : undefined,
          checkYanks: rerun,
        },
        current
      )
      if (metadataError) return inputError(metadataError.code, metadataError.message, true)
      if (
        !session.host &&
        !source.stagedSourceRoot &&
        !previous?.hostDependencies &&
        (target.appVersion !== baseline.appVersion ||
          (target.targetSourceCommit && target.targetSourceCommit !== baseline.sourceCommit))
      ) {
        const settings = readBackendDocument(config.dataRoot, 'setting.yaml', 'Config.json') as
          | { Update?: { Source?: string; ProxyAddress?: string } }
          | undefined
        try {
          session.host = await readUpdateTargetDependencies(
            typeof target.targetSourceCommit === 'string'
              ? target.targetSourceCommit
              : target.appVersion,
            target.appVersion.slice(1).replace(/-beta\.(\d+)$/, 'b$1'),
            settings?.Update ?? {},
            current
          )
        } catch {
          current.throwIfAborted()
          return inputError(
            'TARGET_HOST_METADATA_MISSING',
            '未能取得目标版本的宿主依赖，请重试',
            true
          )
        }
      }
      const preview = await readSolverInputPreview(
        source,
        {
          operationKind: kind,
          requestedInstalls: kind === 'online_plugin_batch' ? manifest.replanPackages : undefined,
          operationId: attemptId,
          target: {
            appVersion: target.appVersion,
            originAppVersion: origin,
            pythonVersion: target.pythonVersion ?? session.host?.python_version,
            platform: target.platform,
            sdkVersion: target.sdkVersion,
            targetSourceCommit: target.targetSourceCommit,
            sourceChannel: target.sourceChannel,
          },
          ...previous,
          catalog: session.release.catalog,
          excludedVersions: session.release.excludedVersions,
          pyprojectToml: session.host?.project,
          uvLock: session.host?.lockfile,
          confirmedUninstalls: chosen,
        },
        current,
        stagedSourceRoot
      )
      if (!(await check()))
        return inputError('REPAIR_CHANGED', '启动修复记录已变化，请重新打开应用', false)
      if (preview.status === 'error')
        return inputError(preview.code, preview.message, preview.queryIncomplete === true)
      session.choices = preview.plugins.filter(plugin => plugin.installedVersion !== null)
      if (!client) return respond(report)
      const result = await solvePluginPreview(client, preview, {
        operationId,
        attemptId,
        baseline: {
          appVersion: baseline.appVersion,
          sdkVersion: baseline.sdkVersion,
          sourceCommit: baseline.sourceCommit,
          environmentDigest: baseline.environmentDigest,
          installedPluginsDigest: baseline.installedPluginsDigest,
          revocationSnapshotDigest: baseline.revocationSnapshotDigest,
        },
        uninstalls: chosen,
        signal: current,
      })
      if (!(await check()))
        return inputError('REPAIR_CHANGED', '启动修复记录已变化，请重新打开应用', false)
      if ('report' in result) return respond(result.report)
      session.report = { ...report, outcome: 'failed', retryable: false }
      if (
        kind === 'existing_install_repair' ||
        kind === 'full_upgrade' ||
        kind === 'online_plugin_batch'
      ) {
        session.approvedPreview = { attemptId, operationId, uninstalls: chosen }
        return { ...result, attemptId, choices: session.choices }
      }
      return { ...result, choices: session.choices }
    } finally {
      current.removeEventListener('abort', stop)
      await stop()
    }
  }
}
