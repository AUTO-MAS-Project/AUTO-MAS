import { createHash } from 'node:crypto'
import { mkdir, readFile, realpath } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { getLogger } from './logger'
import { compareVersions } from './updateVersion'
import * as solver from './runtime/solverInputPreview'
import {
  createCommandId,
  createRuntimeClient,
  readSolverInputPreview,
  readReleaseMetadata,
  resolveSolverPython,
  solvePluginPreview,
  type ReleaseMetadata,
  type RuntimeLaunchConfig,
  type RuntimeSolverInput,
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
}

type FullUpgradeTarget = UpgradePreviewTarget & {
  targetSourceCommit: string
  manifest: string
}

type PreviewTarget =
  | { kind: 'plugin'; plugin: PluginPreviewTarget }
  | { kind: 'upgrade'; upgrade: UpgradePreviewTarget }
  | { kind: 'full_upgrade'; upgrade: FullUpgradeTarget }

interface PreviewSession {
  operationId: string
  target: PreviewTarget
  choices: readonly ConflictPlugin[]
  release: ReleaseMetadata
  supportsSolve?: boolean
  uninstalls: string[]
  retryable: boolean
  discardSource?: () => Promise<void>
  retained?: {
    config: RuntimeLaunchConfig
    baseline: RuntimeSolverInput['baseline']
    excludedVersions: ReleaseMetadata['excludedVersions']
    lock: { sha256: string; sizeBytes: number; uvVersion: string }
    claim: () => void
    plugins: readonly ConflictPlugin[]
    dispose: () => Promise<void>
    verify: (signal: AbortSignal) => Promise<void>
  }
}

// 整包升级只使用宿主提供的操作锁。
export function hasOperationLease(
  client: ReturnType<typeof createRuntimeClient>
): client is ReturnType<typeof createRuntimeClient> & {
  withOperationLease(work: (assertHeld: () => void) => Promise<void>): Promise<void>
} {
  return 'withOperationLease' in client && typeof client.withOperationLease === 'function'
}

async function upgradeBaseline(
  client: ReturnType<typeof createRuntimeClient>,
  origin: string,
  config: RuntimeLaunchConfig,
  signal: AbortSignal
) {
  signal.throwIfAborted()
  if (!('readHotUpdateBaseline' in solver) || typeof solver.readHotUpdateBaseline !== 'function')
    throw new Error('当前应用缺少整包升级交接能力，请使用配套安装包')
  const current = await client.run(['workspace', 'check'])
  const { commit, version, healthy } = current.result.details
  if (
    !current.success ||
    !healthy ||
    typeof version !== 'string' ||
    compareVersions(version, origin) !== 0 ||
    typeof commit !== 'string' ||
    !/^[a-f0-9]{40}$/.test(commit)
  )
    throw new Error('当前后端与已安装版本不一致，请先完成启动修复')
  signal.throwIfAborted()
  const digest = await client.baselineDigest()
  const { environmentDigest } = digest.result.details
  if (
    !digest.success ||
    typeof environmentDigest !== 'string' ||
    !/^sha256:[a-f0-9]{64}$/.test(environmentDigest)
  )
    throw new Error('无法核实当前运行环境，请重新预检')
  const {
    installedPluginsDigest,
    sdkVersion,
  }: { installedPluginsDigest: string; sdkVersion: string } = await solver.readHotUpdateBaseline(
    resolveSolverPython(config),
    signal
  )
  return { sourceCommit: commit, environmentDigest, installedPluginsDigest, sdkVersion }
}

/** 求解后和安装前都要刷新选中版本的撤包状态。 */
export async function checkSelectedVersions(
  config: RuntimeLaunchConfig,
  metadata: ReleaseMetadata,
  selected: readonly Pick<PluginPreviewTarget, 'packageName' | 'version'>[],
  signal: AbortSignal
): Promise<Extract<SolverInputPreview, { status: 'error' }> | undefined> {
  metadata.yanksChecked = false
  const failure = await readReleaseMetadata(
    resolveSolverPython(config),
    metadata,
    { checkYanks: true, requestedInstalls: selected },
    signal
  )
  if (failure) return failure
  if (
    selected.some(({ packageName, version }) =>
      metadata.excludedVersions[packageName]?.includes(version)
    )
  )
    return {
      status: 'error',
      code: 'CANDIDATE_YANKED',
      message: '候选插件已撤包，请重新预检',
      retryable: true,
    }
}

// T07 在 solve 时就核对源码。重算沿用同一目录，正式记录接管前仅清理本次新建的目录。
async function stageRelease(
  client: ReturnType<typeof createRuntimeClient>,
  session: PreviewSession,
  target: FullUpgradeTarget,
  signal: AbortSignal
) {
  const { operationId } = session
  const stagedSourceDir = `runtime/candidates/${operationId}/repo`
  if (!session.discardSource) {
    const root = await realpath(client.appRoot)
    const parent = join(root, 'runtime', 'candidates')
    await mkdir(parent, { recursive: true })
    if (relative(parent, await realpath(parent))) throw new Error('候选目录指向其他位置')
    const remove = await solver.createPreviewDirectory(join(parent, operationId))
    session.discardSource = async () => {
      if (client.hasActiveSessions) throw new Error('候选源码仍在写入，已保留本次暂存目录')
      await remove()
    }
  }
  signal.throwIfAborted()
  const stage = await client.run([
    'workspace',
    'stage',
    '--version',
    target.appVersion,
    '--release-commit',
    target.targetSourceCommit,
    '--operation-id',
    operationId,
  ])
  signal.throwIfAborted()
  const details = stage.result.details
  if (
    !stage.success ||
    stage.protocolErrors.length ||
    stage.hello.operationId !== operationId ||
    stage.result.operationId !== operationId ||
    details.commit !== target.targetSourceCommit ||
    details.version !== target.appVersion ||
    details.stagedSourceDir !== stagedSourceDir
  )
    throw new Error('无法核验固定提交的候选源码，请检查配套 Runtime 和发行版本')
  return stagedSourceDir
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
    const session = this.session
    current?.controller.abort()
    this.session = undefined
    await current?.operation.catch(() => {})
    await session?.retained?.dispose()
    await session?.discardSource?.()
  }

  retainedUpgrade(operationId: string) {
    const session = this.session
    if (!session?.retained || session.operationId !== operationId || this.current)
      throw new Error('升级预检已失效，请重新检查')
    return session.retained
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

  openFullUpgrade(target: FullUpgradeTarget, signal: AbortSignal) {
    return this.start({ kind: 'full_upgrade', upgrade: target }, signal)
  }

  private start(target: PreviewTarget, signal?: AbortSignal) {
    if (this.current) throw new Error('已有插件预检正在进行')
    const session: PreviewSession = {
      operationId: createCommandId(),
      target,
      choices: [],
      release: { excludedVersions: Object.create(null) },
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
    const release = target.kind === 'full_upgrade' ? target.upgrade : undefined
    const source = { kind: 'online' as const, baseUrl: this.backendUrl() }
    // 整包确认要保留原生锁，插件中心仍使用可丢弃的尝试目录。
    const attemptId = release ? operationId : createCommandId()
    if (session.retained) {
      await session.retained.dispose()
      session.retained = undefined
      control.throwIfAborted()
    }
    if (release) session.release.yanksChecked = false
    const request = {
      operationKind: upgrade ? 'full_upgrade' : 'online_plugin_batch',
      operationId: attemptId,
      requestedInstalls: plugin ? [plugin] : [],
      target: upgrade && {
        appVersion: upgrade.appVersion,
        originAppVersion: upgrade.originAppVersion,
        sdkVersion: upgrade.sdkVersion,
        pythonVersion: upgrade.pythonVersion,
        ...(release && { targetSourceCommit: release.targetSourceCommit, platform: 'win32-x64' }),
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
    const runtime = {
      runtimePath: config.runtimePath,
      appRoot: config.appRoot,
      dataRoot: config.dataRoot,
    }
    const client = createRuntimeClient(runtime)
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
        session.supportsSolve =
          version.hello.capabilities.includes('candidate.solve.v1') &&
          (!release ||
            (hasOperationLease(client) &&
              version.hello.capabilities.includes('operation.coordinator.v1')))
      }
      if (!session.supportsSolve) return unsupported()

      const metadataError = await readReleaseMetadata(
        resolveSolverPython(config),
        session.release,
        {
          catalogTarget: release
            ? { ...request.target!, manifest: release.manifest }
            : request.target,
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
      const preview = await readSolverInputPreview(source, input, signal)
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
      if (
        release &&
        (appVersion !== release.appVersion ||
          sdkVersion !== release.sdkVersion ||
          preview.solverInput.target.platform !== 'win32-x64' ||
          preview.solverInput.target.pythonVersion !== release.pythonVersion ||
          preview.solverInput.target.targetSourceCommit !== release.targetSourceCommit)
      )
        throw new Error('求解输入与目标发行版本不一致')
      const origin = upgrade?.originAppVersion ?? appVersion
      const environment = release
        ? await upgradeBaseline(client, origin, config, signal)
        : undefined
      if (environment && environment.sdkVersion !== preview.baselineSdkVersion)
        throw new Error('已安装 SDK 版本发生变化，请重新预检')
      const { excludedVersions } = session.release
      const baseline = {
        appVersion: origin,
        sdkVersion: preview.baselineSdkVersion ?? sdkVersion,
        ...environment,
        ...(release && {
          revocationSnapshotDigest:
            'sha256:' +
            createHash('sha256')
              .update(
                JSON.stringify(
                  Object.keys(excludedVersions)
                    .sort()
                    .map(k => [k, excludedVersions[k]])
                )
              )
              .digest('hex'),
        }),
      }
      const stagedSourceDir =
        release && preview.readyToSolve && !preview.uninstallConflicts.length
          ? await stageRelease(client, session, release, signal)
          : undefined
      const result = await solvePluginPreview(client, preview, {
        operationId,
        attemptId,
        baseline,
        stagedSourceDir,
        retain: release
          ? (receipt, dispose, solverInput) => {
              const expected = JSON.parse(JSON.stringify(solverInput))
              const dir = join(config.appRoot, 'runtime-state', 'operations', operationId)
              session.retained = {
                config,
                baseline,
                excludedVersions: structuredClone(excludedVersions),
                lock: receipt,
                claim() {
                  session.discardSource = undefined
                  session.retained = undefined
                },
                plugins: preview.plugins,
                dispose,
                async verify(control) {
                  const check = createRuntimeClient(runtime)
                  const stopCheck = () => void check.stop()
                  control.addEventListener('abort', stopCheck, { once: true })
                  try {
                    if (
                      !isDeepStrictEqual(
                        await upgradeBaseline(check, origin, config, control),
                        environment
                      )
                    )
                      throw new Error('当前运行环境已变化，请重新预检')
                  } finally {
                    control.removeEventListener('abort', stopCheck)
                    await check.stop()
                  }
                  const [current, lock, solver] = await Promise.all([
                    readSolverInputPreview(source, input, control),
                    readFile(join(dir, 'native.uv.lock')),
                    readFile(join(dir, 'solver-input.json'), 'utf8'),
                  ])
                  if (
                    lock.length !== receipt.sizeBytes ||
                    createHash('sha256').update(lock).digest('hex') !== receipt.sha256 ||
                    !isDeepStrictEqual(JSON.parse(solver), expected) ||
                    !isDeepStrictEqual(current, preview)
                  )
                    throw new Error('预检锁或已安装插件发生变化，请重新预检')
                },
              }
            }
          : undefined,
        uninstalls,
        targetPackage: plugin && canonicalPackage(plugin.packageName),
        signal,
      })
      if ('report' in result) return respond(result.report)
      if (release && result.changes.resolved.length) {
        // 初始查询仅覆盖已装版本，求解后才知道本轮补装和升级的具体版本。
        const error = await checkSelectedVersions(
          config,
          session.release,
          result.changes.resolved,
          signal
        )
        if (error) return respondInputError(error)
      }
      return { ...result, choices: session.choices }
    } finally {
      signal.removeEventListener('abort', stop)
      await stop()
    }
  }
}
