import { createHash } from 'node:crypto'
import { mkdir, readFile, realpath } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { compareVersions } from './updateVersion'
import * as solver from './runtime/solverInputPreview'
import {
  type RuntimeClient,
  type RuntimeRunResult,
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
  type PluginPreviewTarget,
} from './runtime/pluginConflictReport'
import type { UpgradeReview } from './appUpdateTypes'
type Selected = readonly Pick<PluginPreviewTarget, 'packageName' | 'version'>[]

type Release = Pick<
  UpgradeReview,
  'appVersion' | 'originAppVersion' | 'sdkVersion' | 'pythonVersion'
> & {
  targetSourceCommit: string
  archiveSha256: string
}

// 整包升级只使用宿主提供的操作锁。
export function hasOperationLease(client: RuntimeClient): client is RuntimeClient & {
  withOperationLease(work: (assertHeld: () => void) => Promise<void>): Promise<void>
} {
  return 'withOperationLease' in client && typeof client.withOperationLease === 'function'
}

async function upgradeBaseline(
  client: RuntimeClient,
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
async function checkSelectedVersions(
  config: RuntimeLaunchConfig,
  metadata: ReleaseMetadata,
  selected: Selected,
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

function checkReceipt(
  run: RuntimeRunResult,
  operationId: string,
  plugins: readonly ConflictPlugin[],
  uninstalls: readonly string[]
) {
  if (run.protocolErrors.length) throw new Error(run.result.message)
  const { lockSha256, lockSizeBytes, uvVersion, wheels } = run.result.details
  // 帧编号标识进程会话，只有 details 中的操作号标识求解目录。
  if (
    run.hello.operationId !== run.result.operationId ||
    run.result.details.operationId !== operationId ||
    typeof lockSha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(lockSha256) ||
    !Array.isArray(wheels)
  )
    throw new Error('求解结果与整包升级记录不匹配')
  const selected = new Set<string>()
  for (const wheel of wheels) {
    if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string' || !wheel.version)
      throw new Error('候选包信息不完整')
    selected.add(canonicalPackage(wheel.package))
  }
  if (
    plugins.some(
      p => selected.has(canonicalPackage(p.packageName)) === uninstalls.includes(p.pluginName)
    )
  )
    throw new Error('求解结果与保留、卸载的插件不一致，请重新预检')
  if (
    typeof lockSizeBytes !== 'number' ||
    !Number.isSafeInteger(lockSizeBytes) ||
    lockSizeBytes <= 0 ||
    typeof uvVersion !== 'string' ||
    !uvVersion
  )
    throw new Error('缺少原生锁大小或 uv 版本')
  return { sha256: lockSha256, sizeBytes: lockSizeBytes, uvVersion }
}

/** 整包预检拥有候选源码和原生锁，写入正式记录后交由操作清理。 */
export class UpgradePreview {
  readonly metadata: ReleaseMetadata = { excludedVersions: Object.create(null) }
  private source?: { writer: RuntimeClient; remove: () => Promise<void> }
  proof?: {
    config: RuntimeLaunchConfig
    baseline: RuntimeSolverInput['baseline']
    excludedVersions: ReleaseMetadata['excludedVersions']
    lock: ReturnType<typeof checkReceipt>
    plugins: readonly ConflictPlugin[]
    uninstalls: readonly string[]
    claim: () => void
    dispose: () => Promise<void>
    verify: (client: RuntimeClient, signal: AbortSignal, selected?: Selected) => Promise<void>
  }

  constructor(
    readonly target: Release,
    readonly manifest: string
  ) {}

  get identity() {
    return { targetSourceCommit: this.target.targetSourceCommit, platform: 'win32-x64' }
  }

  get catalogTarget() {
    return { ...this.target, manifest: this.manifest }
  }

  supports(client: RuntimeClient, capabilities: readonly string[]) {
    return hasOperationLease(client) && capabilities.includes('operation.coordinator.v1')
  }

  /** 先撤销旧确认。停写未确认时保留目录和写入方，禁止复用或删除。 */
  async reset() {
    await this.proof?.dispose()
    this.proof = undefined
    this.metadata.yanksChecked = false
    if (this.source?.writer.hasActiveSessions)
      throw new Error('候选源码仍在写入，已保留本次暂存目录')
  }

  async cancel() {
    await this.reset()
    await this.source?.remove()
  }

  private async stage(client: RuntimeClient, operationId: string, signal: AbortSignal) {
    const { target } = this
    const stagedSourceDir = `runtime/candidates/${operationId}/repo`
    // 安装版各轮客户端使用同一 installRoot，重算只更新写入方，保留首次创建时的目录校验。
    if (this.source) this.source.writer = client
    else {
      const root = await realpath(client.appRoot)
      const parent = join(root, 'runtime', 'candidates')
      await mkdir(parent, { recursive: true })
      if (relative(parent, await realpath(parent))) throw new Error('候选目录指向其他位置')
      const remove = await solver.createPreviewDirectory(join(parent, operationId))
      this.source = { writer: client, remove }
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

  async solve(
    client: RuntimeClient,
    preview: Extract<SolverInputPreview, { status: 'ok' }>,
    options: Parameters<typeof solvePluginPreview>[2],
    config: RuntimeLaunchConfig,
    readInput: (signal: AbortSignal) => Promise<SolverInputPreview>
  ) {
    const { operationId, signal, uninstalls } = options
    const { target, metadata } = this
    const actual = preview.solverInput.target
    if (
      actual.appVersion !== target.appVersion ||
      actual.sdkVersion !== target.sdkVersion ||
      actual.platform !== this.identity.platform ||
      actual.pythonVersion !== target.pythonVersion ||
      actual.targetSourceCommit !== target.targetSourceCommit
    )
      throw new Error('求解输入与目标发行版本不一致')
    const origin = target.originAppVersion
    const environment = await upgradeBaseline(client, origin, config, signal)
    if (environment.sdkVersion !== preview.baselineSdkVersion)
      throw new Error('已安装 SDK 版本发生变化，请重新预检')
    const { excludedVersions } = metadata
    const revocations = Object.keys(excludedVersions)
      .sort()
      .map(k => [k, excludedVersions[k]])
    const baseline = {
      ...options.baseline,
      ...environment,
      revocationSnapshotDigest:
        'sha256:' + createHash('sha256').update(JSON.stringify(revocations)).digest('hex'),
    }
    const stagedSourceDir =
      preview.readyToSolve && !preview.uninstallConflicts.length
        ? await this.stage(client, operationId, signal)
        : undefined
    const result = await solvePluginPreview(client, preview, {
      ...options,
      baseline,
      stagedSourceDir,
      retain: (run, solverInput, dispose) => {
        const receipt = checkReceipt(run, operationId, preview.plugins, uninstalls)
        const expected = JSON.parse(JSON.stringify(solverInput))
        const dir = join(config.appRoot, 'runtime-state', 'operations', operationId)
        this.proof = {
          config,
          baseline,
          excludedVersions: structuredClone(excludedVersions),
          lock: receipt,
          plugins: preview.plugins,
          uninstalls,
          claim: () => {
            this.source = undefined
            this.proof = undefined
          },
          dispose,
          async verify(check, control, selected) {
            if (selected) {
              const latest = { excludedVersions: structuredClone(excludedVersions) }
              const failure = await checkSelectedVersions(config, latest, selected, control)
              if (failure) throw new Error(failure.message)
            }
            if (
              !isDeepStrictEqual(await upgradeBaseline(check, origin, config, control), environment)
            )
              throw new Error('当前运行环境已变化，请重新预检')
            const [current, lock, solver] = await Promise.all([
              readInput(control),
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
      },
    })
    if ('changes' in result && result.changes.resolved.length) {
      const failure = await checkSelectedVersions(config, metadata, result.changes.resolved, signal)
      if (failure) return failure
    }
    return result
  }
}
