import {
  startupStep,
  preparationFailure,
  temporaryQuery,
  type StartupRetries,
} from './startupRetry'
import { nextRemoval } from './runtime/pluginCascade'
import { readFile } from 'node:fs/promises'
import { parse } from 'smol-toml'
import { readReleaseRegistry } from './runtime/releaseRegistry'
import { localPluginEntries } from './runtime/releaseCatalog'
import { hostInputDigest, readLocalPackages } from './runtime/startupPreview'
import { existsSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { sha256, type InstalledRelease } from './installedRelease'
import { OperationFailure } from './operationHandoffService'
import {
  readReleaseMetadata,
  readSolverInputPreview,
  localReleaseSource,
  type LocalSource as Source,
  type RuntimeClient,
  type RuntimeProgressEvent,
  type RuntimeLaunchConfig,
  type RuntimeRunResult,
  type ReleaseMetadata,
  type RuntimeSolverInput,
} from './runtime'
import {
  canonicalPackage,
  uninstallConflictReport,
  type ConflictPlugin,
  type StartupPlan,
  type PluginPreviewTarget,
} from './runtime/pluginConflictReport'
import {
  checkpoint,
  commitPattern,
  digest,
  readJson,
  validCandidate,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'

export type ConfirmPlan = (plan: StartupPlan, signal: AbortSignal) => Promise<boolean>

/** 预检只读目录。启动、接管和失败恢复都不执行任何一套待检查的 Python。 */
export function startupSource(config: RuntimeLaunchConfig, operationId: string): Source {
  const source: Source = localReleaseSource(config)
  const staged = join(config.appRoot, 'runtime/candidates', operationId, 'repo')
  if (operationId && existsSync(staged)) source.stagedSourceRoot = staged
  return source
}

// 只取消正在执行的源码命令，交接锁和后续修复仍由启动流程持有。
export async function runSourceCommand(
  client: RuntimeClient,
  args: string[],
  signal?: AbortSignal
) {
  signal?.throwIfAborted()
  let cancel: (() => void) | undefined
  try {
    const result = await client.run(args, {
      onStarted(control) {
        cancel = () => control.cancel()
        if (signal?.aborted) cancel()
        else signal?.addEventListener('abort', cancel, { once: true })
      },
    })
    signal?.throwIfAborted()
    return result
  } finally {
    if (cancel) signal?.removeEventListener('abort', cancel)
  }
}

// 空安装目录尚无固定版本 uv。这里只准备求解器，受管解释器由候选命令按目标版本准备。
async function ensureReleaseSolver(
  client: RuntimeClient,
  signal: AbortSignal,
  retries?: StartupRetries
) {
  checked(
    await startupStep(
      retries,
      signal,
      'environment.ensure',
      () => runSourceCommand(client, ['environment', 'ensure'], signal),
      preparationFailure
    ),
    'environment.ensure'
  )
}

async function stageSource(
  client: RuntimeClient,
  op: StartupOperation,
  signal: AbortSignal,
  retries?: StartupRetries
) {
  const { operationId, target } = op
  const path = join(client.appRoot, 'runtime/candidates', operationId, 'repo')
  return checked(
    await startupStep(
      retries,
      signal,
      'workspace.stage',
      () =>
        runSourceCommand(
          client,
          [
            'workspace',
            'stage',
            ...(existsSync(path) ? ['--verify-existing'] : []),
            '--operation-id',
            operationId,
            '--version',
            target.appVersion,
            '--release-commit',
            target.targetSourceCommit!,
          ],
          signal
        ),
      preparationFailure
    ),
    'workspace.stage'
  )
}

export type StartupProgress = (message: string, transfer?: RuntimeProgressEvent) => void

function transferProgress(progress: StartupProgress) {
  return (event: RuntimeProgressEvent) => {
    // 求解尝试也有 current/total，只有带 item 的事件才代表下载字节。
    if (event.item) progress(event.message, event)
  }
}

type Pins = { packageName: string; version: string }[]

export function pluginsDigest(pins: Pins) {
  return digest(pins.map(p => [canonicalPackage(p.packageName), p.version]).sort())
}

type WorkspaceDetails = Record<string, unknown>

export async function environmentDigest(
  client: RuntimeClient,
  signal: AbortSignal,
  retries?: StartupRetries,
  publishWorkspace?: (workspace: WorkspaceDetails) => void
) {
  let published = false
  const run = await startupStep(
    retries,
    signal,
    'baseline-digest',
    () =>
      client.baselineDigest({
        onState({ stage, details }) {
          const workspace = details.workspace
          if (
            stage === 'workspace.check' &&
            workspace &&
            typeof workspace === 'object' &&
            !Array.isArray(workspace)
          ) {
            published = !!publishWorkspace
            publishWorkspace?.(workspace as WorkspaceDetails)
          }
        },
      }),
    result => (published ? undefined : preparationFailure(result))
  )
  const { environmentDigest } = checked(run, 'baseline-digest')
  if (typeof environmentDigest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(environmentDigest))
    throw new Error('Runtime 未返回有效的现役环境摘要')
  return environmentDigest
}

export function checked(run: RuntimeRunResult, stage: string, id?: string) {
  if (run.protocolErrors.length || !run.success || run.exitCode !== 0)
    throw new OperationFailure(run.code, stage, run.result.retryable, run.result.message)
  if (
    id &&
    (run.result.details.operationId !== id ||
      !run.hello.capabilities.includes('candidate.solve.v1'))
  )
    throw new OperationFailure('CANDIDATE_INVALID', stage, false, 'Runtime 返回的候选身份不匹配')
  return run.result.details
}

/** T02 会把本次已确认的撤包合入 excludedVersions，查询不完整也要随故障记录保留。 */
export async function queryStartupRelease(
  source: Source,
  op: StartupOperation,
  signal: AbortSignal,
  options: {
    catalogTarget?: Parameters<typeof readReleaseMetadata>[2]['catalogTarget']
    requestedInstalls?: Pins
    pinsOnly?: boolean
    checkYanks?: boolean
    retries?: StartupRetries
  } = {}
) {
  const {
    catalogTarget,
    requestedInstalls,
    pinsOnly = !!requestedInstalls?.length,
    checkYanks = true,
    retries,
  } = options
  const evidence = op.failureEvidence
  const release: ReleaseMetadata = { excludedVersions: evidence.excludedVersions }
  const confirmed = new Map<string, 'ok' | 'yanked'>()
  const error = await startupStep(
    retries,
    signal,
    catalogTarget ? 'catalog/yanks' : 'yanks',
    index =>
      readReleaseMetadata(
        source,
        release,
        {
          catalogTarget,
          requestedInstalls,
          checkYanks,
          pinsOnly,
          retry: retries
            ? { confirmed, timeoutMs: index ? retries.remaining() : undefined }
            : undefined,
        },
        signal
      ),
    failure => temporaryQuery(failure?.queryIssues)
  )
  if (checkYanks) evidence.t02YanksStatus = release.yanksStatus ?? 'incomplete'
  if (error || (checkYanks && !release.yanksChecked)) {
    evidence.outcome = 'query_incomplete'
    throw new OperationFailure(
      error?.code ?? 'YANK_QUERY_INCOMPLETE',
      error?.code === 'RELEASE_CATALOG_UNAVAILABLE' ? 'catalog' : 'yanks',
      true,
      error?.message ?? '未能查清撤包状态，请重试',
      false,
      error?.queryIssues
    )
  }
  if (
    catalogTarget &&
    (!release.catalog ||
      release.catalog.targetVersion !== catalogTarget.appVersion ||
      (release.catalog.originVersion ?? undefined) !== catalogTarget.originAppVersion ||
      !Array.isArray(release.catalog.presets) ||
      !release.catalog.presets.length ||
      !Array.isArray(release.catalog.adapters) ||
      !Array.isArray(release.catalog.companions) ||
      !release.catalog.migrations ||
      typeof release.catalog.migrations !== 'object' ||
      Array.isArray(release.catalog.migrations))
  ) {
    evidence.outcome = 'query_incomplete'
    throw new OperationFailure(
      'RELEASE_CATALOG_INCOMPLETE',
      'catalog',
      true,
      '目标版本的预置或补装清单不完整'
    )
  }
  return release
}

/** T15 的三个检查点使用同一现役注册表，T02 可在一次 yanks 调用取注册表和锁定版本的并集。 */
export function queryOnlineBatchYanks(
  source: Source,
  op: StartupOperation,
  signal: AbortSignal,
  pins: Pins = []
) {
  return queryStartupRelease(source, op, signal, { requestedInstalls: pins, pinsOnly: false })
}

function wheelVersions(wheels: unknown) {
  if (!Array.isArray(wheels)) throw new Error('候选缺少发行包清单')
  const resolved = new Map<string, string>()
  for (const wheel of wheels) {
    if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string')
      throw new Error('候选发行包信息无效')
    resolved.set(canonicalPackage(wheel.package), wheel.version)
  }
  return resolved
}

function pluginPins(
  resolved: ReadonlyMap<string, string>,
  plugins: readonly ConflictPlugin[]
): Pins {
  return plugins
    .filter(p => p.action !== 'uninstall')
    .map(p => {
      const packageName = canonicalPackage(p.packageName)
      const version = resolved.get(packageName)
      if (!version) throw new Error('候选缺少插件 ' + p.packageName)
      return { packageName, version }
    })
}

// 只规范对象键和不参与选择顺序的集合，不改变镜像优先级。
function semanticDigest(value: unknown) {
  const normalize = (v: unknown, key = ''): unknown => {
    if (Array.isArray(v)) {
      const items = v.map(item => normalize(item))
      return key === 'sources'
        ? items
        : items.sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)))
    }
    if (v && typeof v === 'object')
      return Object.fromEntries(
        Object.entries(v)
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([k, x]) => [k, normalize(x, k)])
      )
    return v
  }
  return digest(normalize(value))
}
function inputFingerprint(input: RuntimeSolverInput) {
  const { stagedSourceDir: _staged, operationId: _id, ...values } = input
  return semanticDigest(values)
}

async function confirmChanges(
  op: StartupOperation,
  plugins: readonly ConflictPlugin[],
  resolved: Pins,
  installed: Record<string, string>,
  signal: AbortSignal,
  confirm: ConfirmPlan,
  prior?: string
) {
  const uninstalls = op.userDecisions.confirmedUninstalls
  const versions = new Map(Object.entries(installed))
  for (const p of plugins)
    if (p.installedVersion) versions.set(canonicalPackage(p.packageName), p.installedVersion)
  const targetPackages = new Map(resolved.map(p => [p.packageName, p.version]))
  // 在线预览可按 SDK 或最低版本预判升级，启动预览只知道是否保留。
  // 求解后按实际锁定版本说明已装插件的变更，确认摘要与用户看到的方案一致。
  const choices = plugins.map(p => {
    if (!p.installedVersion || (p.action !== 'keep' && p.action !== 'upgrade')) return p
    const version = targetPackages.get(canonicalPackage(p.packageName))
    if (!version) return p
    return { ...p, action: version === p.installedVersion ? 'keep' : 'upgrade' }
  })
  const uninstallPackages = new Set(
    plugins.filter(p => p.action === 'uninstall').map(p => canonicalPackage(p.packageName))
  )
  const changes = {
    ...(op.userDecisions.explicitUninstalls?.length && {
      explicitUninstalls: op.userDecisions.explicitUninstalls,
    }),
    uninstalls,
    resolved: resolved
      .filter(p => versions.get(p.packageName) !== p.version)
      .map(p => ({ ...p, installedVersion: versions.get(p.packageName) })),
    removed: [...versions]
      .filter(([name]) => !targetPackages.has(name) && !uninstallPackages.has(name))
      .map(([packageName, version]) => ({ packageName, version })),
    sourceCommit: op.target.targetSourceCommit,
    lockSha256: op.lock!.sha256,
  }
  const { capturedAt: _capturedAt, ...baseline } = op.baseline
  const plan = semanticDigest({
    baseline,
    target: op.target,
    // 目录文案、类型归属或已被有效约束覆盖的下限变化，不应重复询问同一个方案。
    plugins: choices.map(p => ({
      pluginName: p.pluginName,
      packageName: p.packageName,
      action: p.action,
      installedVersion: p.installedVersion,
      enabled: p.enabled,
      effectiveSpecifier: p.effectiveSpecifier,
      dependents: p.dependents,
      affectedData: p.affectedData && {
        scripts: p.affectedData.scripts,
        plans: p.affectedData.plans,
        games: p.affectedData.games,
        tools: p.affectedData.tools ?? 0,
      },
    })),
    changes,
    excluded: op.failureEvidence.excludedVersions,
  })
  if (prior === plan) return plan
  const accepted = await confirm(
    {
      operationId: op.operationId,
      appVersion: op.target.appVersion,
      originAppVersion: op.target.originAppVersion,
      choices,
      changes,
    },
    signal
  )
  signal.throwIfAborted()
  if (!accepted)
    throw new OperationFailure(
      'OPERATION_CANCELLED',
      'candidate.confirm',
      true,
      '已取消变更，原环境已保留'
    )
  return plan
}

async function verify(
  client: RuntimeClient,
  op: StartupOperation,
  signal: AbortSignal,
  retries?: StartupRetries,
  staged?: string
) {
  const { operationId, candidate, lock, target } = op
  const path = 'runtime-state/operations/' + operationId + '/native.uv.lock'
  if (
    !candidate ||
    !lock ||
    !validCandidate(op) ||
    (candidate.stagedSourceDir || undefined) !== staged ||
    (await startupStep(retries, signal, 'candidate.lock', () =>
      sha256(join(client.appRoot, path))
    )) !== lock.sha256
  )
    throw new OperationFailure(
      'CANDIDATE_INVALID',
      'candidate.verify',
      true,
      '候选位置或原生锁与记录不一致'
    )
  const data = checked(
    await startupStep(
      retries,
      signal,
      'candidate.verify',
      () => client.verifyCandidate({ operationId, expectedDigest: candidate.candidateDigest }),
      preparationFailure
    ),
    'candidate.verify',
    operationId
  )
  if (
    data.verified !== true ||
    data.candidateDigest !== candidate.candidateDigest ||
    data.lockSha256 !== lock.sha256 ||
    data.targetSourceCommit !== target.targetSourceCommit ||
    (data.stagedSourceDir || undefined) !== staged ||
    data.sdkVersion !== target.sdkVersion ||
    data.pythonVersion !== target.pythonVersion ||
    data.platform !== target.platform
  )
    throw new OperationFailure(
      'CANDIDATE_INVALID',
      'candidate.verify',
      true,
      '候选与实际目标不匹配，请重新准备'
    )
  return data.wheels
}

// 首装业务启动失败会转为修复，首次成功前仍要包含全部预置插件。
export function startupReleasePlan(
  kind: StartupOperation['kind'],
  target: Pick<
    StartupOperation['target'],
    'appVersion' | 'originAppVersion' | 'lastSuccessfulAppVersion'
  >
) {
  const first = kind === 'first_run'
  const originAppVersion = target.originAppVersion ?? target.lastSuccessfulAppVersion ?? undefined
  const upgrade =
    kind === 'full_upgrade' || (!!originAppVersion && originAppVersion !== target.appVersion)
  const includePresets = first || !originAppVersion
  const catalogTarget = { appVersion: target.appVersion, originAppVersion }
  return { first, upgrade, includePresets, catalogTarget }
}

// 随包求解输入只提供目标宿主元数据。本轮仍按最新目录、安装状态和排除集合重解。
export function releaseMaterials(
  config: RuntimeLaunchConfig,
  target: Pick<StartupOperation['target'], 'targetSourceCommit' | 'appVersion' | 'sdkVersion'>
) {
  const dir = join(config.appRoot, 'resources/preset')
  const input = readJson<RuntimeSolverInput>(join(dir, 'solver-input.json'))
  if (
    !input ||
    input.target?.targetSourceCommit !== target.targetSourceCommit ||
    input.target.appVersion !== target.appVersion ||
    input.target.sdkVersion !== target.sdkVersion ||
    !Array.isArray(input.hostDependencies) ||
    !Array.isArray(input.hostConstraints)
  )
    throw new OperationFailure(
      'TARGET_HOST_METADATA_MISSING',
      'catalog',
      true,
      '随包宿主约束与目标发行版本不一致'
    )
  const source: Source = { ...localReleaseSource(config), releaseInput: input }
  return {
    source,
    input,
    host: { hostDependencies: input.hostDependencies, hostConstraints: input.hostConstraints },
  }
}

function verifySourceCapabilities(source: Source, online = false) {
  const caps = readJson<Record<string, number>>(
    join(source.stagedSourceRoot ?? source.repoRoot, 'res/runtime-capabilities.json')
  )
  if (
    (online && caps?.solverInput !== 1) ||
    caps?.businessReadinessStages !== 1 ||
    caps.deferredBusinessStart !== 1
  )
    throw new OperationFailure(
      'HANDOFF_UNSUPPORTED',
      'workspace.check',
      true,
      '目标后端缺少启动检查能力，请更新完整安装包'
    )
}

// workspace.stage 钉住提交并读取实际 SDK。在查撤包、读取业务状态或求解之前完成分流。
export function checkHotStage(staged: Record<string, unknown>, op: StartupOperation) {
  if (staged.staged !== true || staged.commit !== op.target.targetSourceCommit)
    throw new OperationFailure(
      'STAGED_SOURCE_MISMATCH',
      'workspace.stage',
      true,
      '暂存的源码提交与远端检查不一致'
    )
  if (typeof staged.sdkVersion !== 'string' || !staged.sdkVersion || !op.baseline.sdkVersion)
    throw new OperationFailure(
      'SDK_VERSION_UNKNOWN',
      'workspace.stage',
      true,
      '无法确认现役或暂存 SDK，请重新检查安装'
    )
  if (staged.sdkVersion !== op.baseline.sdkVersion)
    throw new OperationFailure(
      'SDK_VERSION_MISMATCH',
      'workspace.stage',
      false,
      '目标后端的插件 SDK 已变化，请使用完整安装包升级'
    )
  if (
    !Array.isArray(staged.hostDependencies) ||
    !staged.hostDependencies.length ||
    !staged.hostDependencies.every(dep => typeof dep === 'string' && dep.trim())
  )
    throw new OperationFailure(
      'TARGET_HOST_METADATA_MISSING',
      'workspace.stage',
      true,
      '暂存回执缺少宿主依赖声明'
    )
  op.target.sdkVersion = staged.sdkVersion
  return staged.hostDependencies as string[]
}

type OnlinePlan = { baseUrl: string } & (
  | { pyprojectToml: string; uvLock: string }
  | { hostDependencies: string[] }
  | {
      requestedInstalls: readonly (PluginPreviewTarget & { uid: string })[]
      revalidate: (check: () => Promise<void>) => void
    }
)

async function inspectStartupSource(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  release: InstalledRelease | undefined,
  signal: AbortSignal,
  progress: (message: string) => void,
  workspace: Promise<WorkspaceDetails | undefined>,
  online?: OnlinePlan,
  retries?: StartupRetries
) {
  const { target, kind, operationId } = op
  const { first, upgrade, includePresets, catalogTarget } = startupReleasePlan(kind, target)
  const hot = kind === 'same_sdk_hot_update'
  const dir = 'runtime/candidates/' + operationId
  const checkWorkspace = () =>
    startupStep(
      retries,
      signal,
      'workspace.check',
      () => client.run(['workspace', 'check']),
      preparationFailure
    )
  let current = await workspace
  signal.throwIfAborted()
  // 仅丢失依赖环境时复用已核实的发行源码。没有旧环境可回退，不覆盖其他提交。
  if (first && op.rebuildFromRegistry && existsSync(join(config.appRoot, 'repo'))) {
    const workspaceResult = await checkWorkspace()
    const info = workspaceResult.result.details
    if (
      !workspaceResult.success ||
      workspaceResult.exitCode !== 0 ||
      workspaceResult.protocolErrors.length ||
      !info.healthy ||
      info.version !== target.appVersion ||
      info.commit !== target.targetSourceCommit
    )
      throw new OperationFailure(
        'SOURCE_MISMATCH',
        'workspace.check',
        true,
        '保留的源码与发行版本不一致，请从备份恢复原安装目录后重试'
      )
    current = info
  }
  if (!first && current === undefined) current = checked(await checkWorkspace(), 'workspace.check')
  signal.throwIfAborted()
  if (
    current &&
    (!current.healthy ||
      typeof current.commit !== 'string' ||
      !commitPattern.test(current.commit) ||
      (current.version !== op.baseline.appVersion && current.version !== target.appVersion))
  )
    throw new OperationFailure(
      'SOURCE_MISMATCH',
      'workspace.check',
      true,
      '当前源码与启动版本不匹配'
    )
  if (!first && !upgrade && !hot) target.targetSourceCommit = String(current?.commit)
  const staged = current?.commit !== target.targetSourceCommit ? dir + '/repo' : undefined
  if (
    !target.targetSourceCommit ||
    !commitPattern.test(target.targetSourceCommit) ||
    (hot && !staged)
  )
    throw new Error('无法确认目标源码提交')
  const materials =
    (first || upgrade) && release
      ? await startupStep(retries, signal, 'catalog', () => releaseMaterials(config, target))
      : undefined
  const source = materials?.source ?? startupSource(config, operationId)
  if (first && materials) {
    source.retained = []
    if (op.rebuildFromRegistry) {
      source.retained = await startupStep(retries, signal, 'registry', () =>
        readReleaseRegistry(config.dataRoot)
      )
      if (!source.retained || pluginsDigest(source.retained) !== op.rebuildFromRegistry)
        throw new Error('原插件登记已变化，请核对安装备份后重试')
    }
  }
  let host: Record<string, unknown> | undefined =
    online && 'pyprojectToml' in online
      ? { pyprojectToml: online.pyprojectToml, uvLock: online.uvLock }
      : materials?.host
  if (hot) {
    let dependencies = online && 'hostDependencies' in online ? online.hostDependencies : undefined
    if (!dependencies) {
      const result = await stageSource(client, op, signal, retries)
      dependencies = checkHotStage(result, op)
      source.stagedSourceRoot = join(config.appRoot, dir, 'repo')
    }
    if (dependencies) {
      const [project, lock] = await Promise.all(
        ['pyproject.toml', 'uv.lock'].map(name =>
          startupStep(retries, signal, 'workspace.check', () =>
            readFile(join(source.stagedSourceRoot!, name), 'utf8')
          )
        )
      )
      const declared = (parse(project).project as { dependencies?: unknown })?.dependencies
      if (!lock.trim() || digest(declared ?? null) !== digest(dependencies))
        throw new OperationFailure(
          'TARGET_HOST_METADATA_MISMATCH',
          'workspace.stage',
          true,
          '暂存源码与宿主依赖声明不一致'
        )
      host = { hostDependencies: dependencies, pyprojectToml: project, uvLock: lock }
    }
  }
  if (!materials || !staged)
    await startupStep(retries, signal, 'workspace.check', () =>
      verifySourceCapabilities(source, !!online)
    )
  if (op.previousParked) source.hostSite = parkedSite(config.appRoot, operationId)
  // 在线预览和启动接管共用相同目录。在线撤包检查要等后端提供本轮真实安装快照。
  progress(online ? '正在核对发行清单' : '正在核对发行清单和插件撤包状态')
  const metadata = await queryStartupRelease(source, op, signal, {
    catalogTarget,
    checkYanks: !online,
    retries,
  })
  return { source, current, staged, metadata, includePresets, first, upgrade, hot, host }
}

// 换入或恢复后，注册表和磁盘安装版本可能来自不同时间点。只读取本地快照，
// 不重新查发行清单、不求解，也不采用上次候选目录里的插件作为当前选项。
export async function readRepairChoices(
  config: RuntimeLaunchConfig,
  op: StartupOperation,
  signal: AbortSignal
) {
  const source = startupSource(config, op.operationId)
  if (op.previousParked) source.hostSite = parkedSite(config.appRoot, op.operationId)
  const { installed } = await readLocalPackages(source, signal)
  return localPluginEntries(installed, config.dataRoot).plugins
}

function parkedSite(appRoot: string, id: string) {
  return join(
    appRoot,
    'runtime/previous',
    id,
    'venv',
    process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages'
  )
}

/** 同一份求解、预览及候选核验。启动时直接执行，在线升级必须等安装包验证通过。 */
export async function planCandidate(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  release: InstalledRelease | undefined,
  saved: StartupConfig['initializedEnvironment'],
  signal: AbortSignal,
  progress: StartupProgress,
  confirm: ConfirmPlan,
  online?: OnlinePlan,
  retries?: StartupRetries
): Promise<false | (() => Promise<boolean>)> {
  const { appRoot } = config
  const { target, kind, userDecisions, failureEvidence } = op
  delete failureEvidence.diagnostics
  let { operationId } = op
  const batch = online && 'requestedInstalls' in online ? online : undefined
  // 摘要失败时中止并行的只读预检和撤包查询，等它们退出后再向上报告原始故障。
  const abortSource = new AbortController()
  const sourceSignal = AbortSignal.any([signal, abortSource.signal])
  // 新 Runtime 在计算摘要前先返回源码检查，撤包查询仍与哈希并行。
  // 旧版没有该事件，或原环境已隔离时，仍走独立 workspace check。
  let publishWorkspace!: (workspace: WorkspaceDetails | undefined) => void
  const workspace = new Promise<WorkspaceDetails | undefined>(resolve => {
    publishWorkspace = resolve
  })
  const baselineCheck = async () => {
    try {
      if (kind === 'first_run') return
      if (op.previousParked) return op.baseline.environmentDigest
      return await environmentDigest(client, signal, retries, publishWorkspace)
    } catch (error) {
      abortSource.abort(error)
      throw error
    } finally {
      publishWorkspace(undefined)
    }
  }
  const [inspection, environment] = await Promise.allSettled([
    inspectStartupSource(
      config,
      client,
      op,
      release,
      sourceSignal,
      progress,
      workspace,
      online,
      retries
    ),
    baselineCheck(),
  ])
  if (environment.status === 'rejected') throw environment.reason
  if (inspection.status === 'rejected') throw inspection.reason
  const { source, current, staged, metadata, includePresets, first, upgrade, hot } =
    inspection.value
  if (
    op.previousParked &&
    (!environment.value || !existsSync(join(appRoot, 'runtime/previous', operationId, 'venv')))
  )
    throw new Error('未找到已隔离的原环境，不能重新求解')
  const currentDigest = environment.value
  // 仅在当前节点新增要求时补装。成功后才记账，用户随后主动卸载的插件不会被重复装回。
  const catalog = metadata.catalog
  const applied = saved?.appVersion === target.appVersion ? (saved.appliedNode ?? []) : []
  const node = (catalog?.currentNode as string[] | undefined) ?? []
  op.appliedNode = [...new Set([...applied, ...node])]
  const additions = node.filter(name => !applied.includes(name))
  if (catalog) {
    delete catalog.currentNode
    if ((!first || op.rebuildFromRegistry) && !upgrade && additions.length)
      catalog.migrations = { [target.appVersion]: additions }
  }
  const catalogDigest = metadata.catalog
    ? digest([metadata.catalog?.presets, metadata.catalog?.adapters, metadata.catalog?.companions])
    : saved?.catalogDigest
  op.catalogDigest = catalogDigest
  const currentSdk =
    saved &&
    saved.appVersion === target.appVersion &&
    saved.sourceCommit === current?.commit &&
    saved.environmentDigest === currentDigest &&
    (!target.sdkVersion || saved.sdkVersion === target.sdkVersion)
      ? saved.sdkVersion
      : undefined
  // 在线批次仍需完整求解；仅在现役基线一致时传入已初始化的 SDK，供后端按提交复核。
  if (batch && currentSdk) target.sdkVersion = currentSdk
  const matchesBaseline =
    !first &&
    !batch &&
    !op.previousParked &&
    !upgrade &&
    !userDecisions.confirmedUninstalls.length &&
    saved &&
    !additions.length &&
    saved.catalogDigest === catalogDigest &&
    currentSdk &&
    metadata.yanksStatus === 'ok' &&
    metadata.packages &&
    saved.installedPluginsDigest === pluginsDigest(metadata.packages) &&
    !metadata.packages.some(p =>
      metadata.excludedVersions[canonicalPackage(p.packageName)]?.includes(p.version)
    ) &&
    existsSync(join(appRoot, 'runtime/environment/venv/auto-mas-managed-plugins.marker'))
  if (!hot && !op.candidate && matchesBaseline && saved) {
    // 回退或失败重试可能已有操作号，结案时仍要写入本次核验过的完整基线。
    op.target.sdkVersion = saved.sdkVersion
    Object.assign(op.baseline, {
      sdkVersion: saved.sdkVersion,
      sourceCommit: saved.sourceCommit,
      installedPluginsDigest: saved.installedPluginsDigest,
      environmentDigest: currentDigest,
    })
    return false
  }
  if (!operationId) {
    await startupStep(retries, signal, 'operation.checkpoint', () => checkpoint(appRoot, op))
    operationId = op.operationId
  }
  if (!online) {
    source.baselineSdkVersion = op.baseline.sdkVersion || saved?.sdkVersion
    source.hostOperationId = hot ? operationId : (saved?.hostOperationId ?? saved?.operationId)
    source.hostDigest = hot ? op.hostDigest : saved?.hostDigest
    if (hot && !op.hostDigest && op.lock) {
      // 旧交接记录没有独立宿主摘要。让 Runtime 先用求解证据核对原输入和原生锁。
      const original = readJson<RuntimeSolverInput>(
        join(appRoot, 'runtime-state/operations', operationId, 'solver-input.json')
      )
      if (original?.operationId === operationId) {
        await verifyRecordedLock(client, op, signal, retries)
        source.hostDigest = hostInputDigest(original)
      }
    }
  }
  const missing = new Map<string, string>()
  await startupStep(retries, signal, 'registry', () =>
    readReleaseRegistry(config.dataRoot, missing)
  )
  // 补装节点只能新增未登记项。已临时移出的插件须由用户回到市场明确选择。
  if (missing.size && catalog?.migrations) {
    const migrations = catalog.migrations as Record<string, string[]>
    catalog.migrations = Object.fromEntries(
      Object.entries(migrations).map(([version, names]) => [
        version,
        names.filter(name => !missing.has(name)),
      ])
    )
  }
  const inputSource = online ? { kind: 'online' as const, baseUrl: online.baseUrl } : source
  const request = {
    operationId,
    operationKind: kind,
    includePresets: op.rebuildFromRegistry ? !target.lastSuccessfulAppVersion : includePresets,
    ...inspection.value.host,
    target: {
      appVersion: target.appVersion,
      originAppVersion: target.originAppVersion ?? target.lastSuccessfulAppVersion,
      sdkVersion: target.sdkVersion || undefined,
      platform: target.platform,
      pythonVersion: target.pythonVersion || undefined,
      targetSourceCommit: target.targetSourceCommit,
      sourceChannel: target.sourceChannel,
    },
    catalog: metadata.catalog,
    excludedVersions: metadata.excludedVersions,
    confirmedUninstalls: userDecisions.confirmedUninstalls,
    ...(batch && {
      requestedInstalls: batch.requestedInstalls.map(({ uid, ...item }) => ({
        ...item,
        catalogUid: uid,
      })),
      onlineBatchApply: true,
    }),
  }
  const preview = await startupStep(retries, signal, 'candidate.input', () =>
    readSolverInputPreview(inputSource, request, signal)
  )
  if (preview.status === 'error') {
    if (preview.queryIncomplete) failureEvidence.outcome = 'query_incomplete'
    // 热更目标的 SDK 与现役不同时，重试同一提交也不会改变结论。
    const settled = hot && preview.code === 'SDK_VERSION_MISMATCH'
    throw new OperationFailure(preview.code, 'candidate.input', !settled, preview.message)
  }
  const { solverInput, plugins } = preview
  const installedPlugins = plugins.flatMap(p =>
    p.installedVersion ? [{ packageName: p.packageName, version: p.installedVersion }] : []
  )
  if (online) {
    progress('正在核对已装插件的撤包状态')
    source.onlinePlugins = installedPlugins
    const checked = await queryStartupRelease(source, op, signal)
    metadata.yanksStatus = checked.yanksStatus
    if (Object.keys(checked.excludedVersions).length)
      solverInput.excludedVersions = checked.excludedVersions
  }
  op.rollbackPins = installedPlugins
  failureEvidence.choices = plugins.filter(item => item.installedVersion != null)
  op.replacedRevoked =
    !!op.previousParked ||
    metadata.yanksStatus === 'yanked' ||
    plugins.some(
      p =>
        p.installedVersion &&
        metadata.excludedVersions[canonicalPackage(p.packageName)]?.includes(p.installedVersion)
    )
  if (
    (online && !preview.baselineSdkVersion) ||
    solverInput.operationId !== operationId ||
    solverInput.target.appVersion !== target.appVersion ||
    solverInput.target.targetSourceCommit !== target.targetSourceCommit ||
    solverInput.target.platform !== target.platform
  )
    throw new Error('目标源码或 SDK 与交接不匹配，请使用完整安装包')
  const sdkChanged =
    (!!target.sdkVersion && solverInput.target.sdkVersion !== target.sdkVersion) ||
    ((hot || batch) && solverInput.target.sdkVersion !== preview.baselineSdkVersion)
  // 按版本规则，SDK 契约变更必然递增 SDK 版本（含 .devM 开发修订），热更只接受与现役完全相同的版本。
  if (hot && sdkChanged)
    throw new OperationFailure(
      'SDK_VERSION_MISMATCH',
      'candidate.input',
      false,
      '目标后端的插件 SDK 已变化，无法热更，请使用完整安装包升级'
    )
  if (
    sdkChanged ||
    (target.pythonVersion && solverInput.target.pythonVersion !== target.pythonVersion)
  )
    throw new Error('目标源码或 SDK 与交接不匹配，请使用完整安装包')
  Object.assign(target, solverInput.target)
  const rejectUninstalls = (
    conflicts: typeof preview.uninstallConflicts,
    stage: 'candidate.input' | 'candidate.solve'
  ) => {
    const report = uninstallConflictReport(operationId, conflicts, plugins)
    failureEvidence.outcome = 'unsolvable'
    failureEvidence.conflicts = report.conflicts
    throw new OperationFailure(
      'UNINSTALL_BLOCKED',
      stage,
      false,
      stage === 'candidate.solve'
        ? '联合求解的锁仍包含选中的卸载项，请调整后重新预览'
        : report.message
    )
  }
  if (!preview.readyToSolve || preview.uninstallConflicts.length)
    rejectUninstalls(preview.uninstallConflicts, 'candidate.input')
  if (
    userDecisions.confirmedUninstalls.some(
      name => !plugins.some(p => p.pluginName === name && p.action === 'uninstall')
    )
  )
    throw new Error('卸载选择与当前已装插件不匹配，需要重新确认')
  const baseline = {
    appVersion: op.baseline.appVersion,
    sdkVersion: preview.baselineSdkVersion ?? target.sdkVersion,
    sourceCommit: current?.commit as string | undefined,
    environmentDigest: currentDigest,
    installedPluginsDigest: pluginsDigest(installedPlugins),
    revocationSnapshotDigest: digest(metadata.excludedVersions),
  }
  const input: RuntimeSolverInput = { ...solverInput, baseline, stagedSourceDir: staged }
  for (const [name, pkg] of missing) {
    if (
      batch?.requestedInstalls.some(
        p => p.pluginName === name && canonicalPackage(p.packageName) === pkg
      )
    )
      missing.delete(name)
    else if (plugins.some(p => p.pluginName === name && p.action !== 'uninstall'))
      throw new OperationFailure(
        'MISSING_PLUGIN_REQUIRED',
        'candidate.input',
        false,
        name + ' 环境缺失，请在插件市场手动补装'
      )
  }
  const forbidden = [
    ...new Set([
      ...missing.values(),
      ...plugins.filter(p => p.action === 'uninstall').map(p => canonicalPackage(p.packageName)),
    ]),
  ].sort()
  if (forbidden.length) input.excludedPackages = forbidden
  const unchanged = Object.entries(baseline).every(
    ([key, value]) => op.baseline[key as keyof typeof baseline] === value
  )
  op.baseline = { ...baseline, capturedAt: new Date().toISOString() }
  const previous =
    op.candidate &&
    readJson<RuntimeSolverInput>(
      join(appRoot, 'runtime-state/operations', operationId, 'solver-input.json')
    )
  // 随包的默认 PyPI 是构建预置锁时的源。整包接管沿用本轮已核验的在线选源，
  // 包括留空让 Runtime 规划元数据与制品顺序。宿主约束、插件和撤包结论仍以本轮重读为准。
  const presetSource =
    input.sources?.length === 1 &&
    input.sources[0].key === 'pypi' &&
    input.sources[0].simpleUrl === 'https://pypi.org/simple/'
  if (presetSource) delete input.sources
  if (
    !online &&
    kind === 'full_upgrade' &&
    !input.sources?.length &&
    previous?.operationId === operationId &&
    previous.target?.targetSourceCommit === target.targetSourceCommit &&
    op.hostDigest === hostInputDigest(previous)
  )
    input.sources = previous.sources
  op.hostDigest = hostInputDigest(input)
  const reusable =
    unchanged && op.candidate && previous && inputFingerprint(previous) === inputFingerprint(input)
      ? { candidate: op.candidate, sha: op.lock?.sha256 }
      : undefined
  const prior = userDecisions.confirmedAt ? userDecisions.confirmedPlan : undefined
  // 查询或求解的瞬时失败不作废已确认材料，待取到新锁后才比较和替换。
  progress('正在联合检查插件依赖')
  // 在线预检时旧后端仍持锁，候选命令会自行核对 uv，不能修改现役环境。
  if (!online && (first || upgrade)) await ensureReleaseSolver(client, signal, retries)
  let pins: Pins
  let resolved: Pins
  for (;;) {
    const previousExclusions = digest(input.excludedVersions ?? {})
    const run = await startupStep(
      retries,
      signal,
      'candidate.solve',
      () =>
        client.solveCandidate({
          operationId,
          solverInput: input,
          plugins,
          onProgress: transferProgress(progress),
        }),
      preparationFailure
    )
    if (run.conflictReport) {
      const report = run.conflictReport
      if (
        report.outcome === 'unsolvable' &&
        !userDecisions.confirmedAt &&
        userDecisions.allowedCascade?.length
      ) {
        const next = nextRemoval(
          plugins,
          report.conflicts,
          userDecisions.confirmedUninstalls,
          userDecisions.allowedCascade,
          batch?.requestedInstalls.map(item => item.pluginName) ?? []
        )
        if (next) {
          userDecisions.confirmedUninstalls = [...userDecisions.confirmedUninstalls, next]
          return planCandidate(
            config,
            client,
            op,
            release,
            saved,
            signal,
            progress,
            confirm,
            online,
            retries
          )
        }
      }
      failureEvidence.outcome =
        report.outcome === 'uninstall_blocked'
          ? 'unsolvable'
          : report.outcome === 'failed'
            ? 'prepare_failed'
            : report.outcome
      failureEvidence.diagnostics = report.diagnostics
      failureEvidence.conflicts = report.conflicts
      if (report.outcome === 'unsolvable') {
        const requiredMissing = [...missing].flatMap(([name, pkg]) => {
          const conflict = report.conflicts.find(row => canonicalPackage(row.packageName) === pkg)
          if (!conflict) return []
          return [conflict.dependents.length ? conflict.dependents.join('、') + ' → ' + name : name]
        })
        if (requiredMissing.length)
          throw new OperationFailure(
            'MISSING_PLUGIN_REQUIRED',
            report.stage,
            false,
            '依赖的插件环境缺失，请先到插件市场手动补装兼容版本：' + requiredMissing.join('、')
          )
      }
      failureEvidence.evidencePath = 'runtime-state/operations/' + operationId + '/evidence.json'
      throw new OperationFailure(
        report.code ?? run.code,
        report.stage,
        report.retryable,
        report.message
      )
    }
    const solved = checked(run, 'candidate.solve', operationId)
    const path = 'runtime-state/operations/' + operationId + '/native.uv.lock'
    if (
      solved.outcome !== 'solved' ||
      solved.lockPath !== path ||
      typeof solved.lockSha256 !== 'string' ||
      solved.lockSha256 !==
        (await startupStep(retries, signal, 'candidate.lock', () => sha256(join(appRoot, path)))) ||
      typeof solved.lockSizeBytes !== 'number' ||
      solved.lockSizeBytes !== statSync(join(appRoot, path)).size ||
      typeof solved.uvVersion !== 'string'
    )
      throw new Error('联合求解未返回有效的原生锁')
    const lock = {
      path,
      sha256: solved.lockSha256,
      sizeBytes: solved.lockSizeBytes,
      uvVersion: solved.uvVersion,
      preservedVerbatim: true as const,
      generatedAt: new Date().toISOString(),
    }
    const versions = wheelVersions(solved.wheels)
    for (const [name, pkg] of missing)
      if (versions.has(pkg)) throw new Error(name + ' 环境缺失，请在插件市场手动补装')
    // 移除根要求不保证包消失：目标宿主或新版本插件仍可能把它拉回原生锁。
    const stillRequired = plugins
      .filter(p => p.action === 'uninstall' && versions.has(canonicalPackage(p.packageName)))
      .map(p => ({ pluginName: p.pluginName, packageName: p.packageName, dependents: [] }))
    if (stillRequired.length) rejectUninstalls(stillRequired, 'candidate.solve')
    pins = pluginPins(versions, plugins)
    const checkedPins = pins.length
      ? await queryStartupRelease(source, op, signal, { requestedInstalls: pins, retries })
      : metadata
    if (!pins.some(p => checkedPins.excludedVersions[p.packageName]?.includes(p.version))) {
      op.lock = lock
      resolved = Array.from(versions, ([packageName, version]) => ({ packageName, version }))
      break
    }
    input.excludedVersions = checkedPins.excludedVersions
    op.baseline.revocationSnapshotDigest = baseline.revocationSnapshotDigest = digest(
      input.excludedVersions
    )
    if (!online || hot)
      await startupStep(retries, signal, 'operation.checkpoint', () => checkpoint(appRoot, op))
    if (previousExclusions === baseline.revocationSnapshotDigest)
      throw new OperationFailure('VERSION_REVOKED', 'yanks', true, '求解仍选中了已撤回版本')
  }
  if (batch) {
    // 本轮输入和实际锁一起签在确认上。重复读取不改环境，也不创建第二份锁。
    const fingerprint = (value: typeof preview) => {
      const { excludedVersions: _excluded, ...input } = value.solverInput
      const plugins = value.plugins.map(
        ({
          displayName: _name,
          displayNameI18n: _names,
          descriptionI18n: _desc,
          tagsI18n: _tags,
          ...facts
        }) => facts
      )
      return semanticDigest([
        input,
        plugins,
        value.uninstallConflicts,
        value.baselineSdkVersion,
        value.installedPackages,
      ])
    }
    const snapshot = fingerprint(preview)
    const wrongBaseline = () =>
      new OperationFailure(
        'BASELINE_CHANGED',
        'candidate.confirm',
        true,
        '插件或配置已变化，请重新预览'
      )
    batch.revalidate(async () => {
      signal.throwIfAborted()
      const latest = await readSolverInputPreview(inputSource, request, signal)
      if (latest.status === 'error') {
        if (latest.queryIncomplete) failureEvidence.outcome = 'query_incomplete'
        throw new OperationFailure(latest.code, 'candidate.input', true, latest.message)
      }
      if (
        !latest.readyToSolve ||
        fingerprint(latest) !== snapshot ||
        (await environmentDigest(client, signal)) !== currentDigest ||
        (await sha256(join(appRoot, op.lock!.path))) !== op.lock!.sha256
      )
        throw wrongBaseline()
      await queryOnlineBatchYanks(source, op, signal, pins)
      if (digest(op.failureEvidence.excludedVersions) !== baseline.revocationSnapshotDigest)
        throw wrongBaseline()
    })
  }
  delete userDecisions.confirmedPlan
  userDecisions.confirmedAt = null
  op.candidate = null
  userDecisions.confirmedPlan = await confirmChanges(
    op,
    plugins,
    resolved,
    preview.installedPackages ?? {},
    signal,
    confirm,
    prior
  )
  signal.throwIfAborted()
  userDecisions.confirmedAt = new Date().toISOString()
  if (!online || hot)
    await startupStep(retries, signal, 'operation.checkpoint', () => checkpoint(appRoot, op))
  return async () => {
    signal.throwIfAborted()
    const staging = join(appRoot, 'runtime/candidates', operationId)
    if (staged && !existsSync(join(staging, 'repo'))) {
      signal.throwIfAborted()
      if (!target.targetSourceCommit) throw new Error('目标源码提交缺失')
      progress('正在准备目标版本源码')
      const actual = await stageSource(client, op, signal, retries)
      if (hot) {
        checkHotStage(actual, op)
        // 已确认后源码消失，不能拿新的暂存回执替代原来的求解输入。
        delete op.userDecisions.confirmedPlan
        op.userDecisions.confirmedAt = null
        throw new OperationFailure(
          'STAGED_SOURCE_CHANGED',
          'workspace.stage',
          true,
          '暂存源码已重新获取，请重新核对变更方案'
        )
      }
      if (actual.commit !== target.targetSourceCommit || actual.staged !== true)
        throw new Error('下载的源码提交与发行清单不一致')
    }
    if (staged)
      await startupStep(retries, signal, 'workspace.check', () =>
        verifySourceCapabilities(startupSource(config, operationId), !!online)
      )
    if (reusable && reusable.sha === op.lock?.sha256) {
      op.candidate = { ...reusable.candidate, stagedSourceDir: staged ?? null }
      progress('正在复核本轮同锁的交接候选')
      const actual = pluginPins(
        wheelVersions(await verify(client, op, signal, retries, staged)),
        plugins
      )
      if (pluginsDigest(actual) !== pluginsDigest(pins))
        throw new OperationFailure(
          'CANDIDATE_INVALID',
          'candidate.verify',
          true,
          '交接候选与本轮锁定插件不一致'
        )
      op.candidate.pluginPins = pins
      return true
    }
    progress('正在准备并核验候选环境')
    const wheels = await prepareConfirmed(client, op, progress, signal, retries, staged, pins)
    if (online && pluginsDigest(pluginPins(wheelVersions(wheels), plugins)) !== pluginsDigest(pins))
      throw new Error('准备的候选与已确认的插件版本不一致')
    return true
  }
}

async function prepareConfirmed(
  client: RuntimeClient,
  op: StartupOperation,
  progress: StartupProgress,
  signal: AbortSignal,
  retries?: StartupRetries,
  staged?: string,
  pins?: Pins
) {
  const { operationId } = op
  if (!op.lock || !op.userDecisions.confirmedAt) throw new Error('缺少已确认的原生锁')
  const prepared = checked(
    await startupStep(
      retries,
      signal,
      'candidate.prepare',
      () => client.prepareCandidate({ operationId, onProgress: transferProgress(progress) }),
      preparationFailure
    ),
    'candidate.prepare',
    operationId
  )
  if (
    prepared.lockSha256 !== op.lock.sha256 ||
    typeof prepared.candidateDigest !== 'string' ||
    typeof prepared.venvDir !== 'string' ||
    typeof prepared.verifiedAt !== 'string' ||
    (prepared.stagedSourceDir || undefined) !== staged
  )
    throw new Error('候选准备结果与原生锁或源码不一致')
  op.candidate = {
    venvDir: prepared.venvDir,
    stagedSourceDir: staged ?? null,
    candidateDigest: prepared.candidateDigest,
    verifiedAt: prepared.verifiedAt,
    pluginPins: pins,
  }
  if (!validCandidate(op))
    throw new OperationFailure(
      'CANDIDATE_INVALID',
      'candidate.prepare',
      true,
      '候选路径或摘要与操作不匹配'
    )
  return prepared.wheels
}

async function verifyRecordedLock(
  client: RuntimeClient,
  op: StartupOperation,
  signal: AbortSignal,
  retries?: StartupRetries
) {
  const { operationId } = op
  const lock = checked(
    await startupStep(
      retries,
      signal,
      'candidate.verify',
      () => client.verifyCandidate({ operationId, lockOnly: true }),
      preparationFailure
    ),
    'candidate.verify',
    operationId
  )
  if (!op.lock || lock.lockVerified !== true || lock.lockSha256 !== op.lock.sha256)
    throw new OperationFailure(
      'CANDIDATE_INVALID',
      'candidate.verify',
      true,
      '原生锁与已确认操作不一致'
    )
  return lock
}

// 在线交接可只有原生锁和求解输入。只查询其中的插件根依赖，不将宿主的全部间接依赖提交给 T02。
export async function resumeCandidate(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  signal: AbortSignal,
  progress: StartupProgress,
  retries?: StartupRetries
) {
  const { operationId, baseline } = op
  const source = startupSource(config, operationId)
  const current = await queryStartupRelease(source, op, signal, { retries })
  if (
    (op.kind !== 'first_run' &&
      (await environmentDigest(client, signal, retries)) !== baseline.environmentDigest) ||
    (current.packages &&
      baseline.installedPluginsDigest &&
      pluginsDigest(current.packages) !== baseline.installedPluginsDigest)
  ) {
    op.stage = 'preparing'
    op.userDecisions.confirmedAt = null
    throw new OperationFailure(
      'BASELINE_CHANGED',
      'candidate.verify',
      true,
      '现役环境已变化，请重新准备'
    )
  }
  let wheels: unknown
  if (op.candidate) {
    wheels = await verify(client, op, signal, retries, op.candidate.stagedSourceDir ?? undefined)
  } else {
    // 在线批次在排空阶段中断时只有锁。先由 Runtime 按求解证据核验锁，再检查锁定版本。
    const lock = await verifyRecordedLock(client, op, signal, retries)
    wheels = lock.wheels
  }
  const input = readJson<RuntimeSolverInput>(
    join(config.appRoot, 'runtime-state/operations', operationId, 'solver-input.json')
  )
  if (!input || input.operationId !== operationId || !Array.isArray(wheels))
    throw new Error('无法核对原批次求解输入')
  const roots = new Set(
    input.requirements.map(s => canonicalPackage(s.match(/^[\w.-]+/)?.[0] ?? ''))
  )
  for (const pin of op.candidate?.pluginPins ?? []) roots.add(canonicalPackage(pin.packageName))
  const pins: Pins = wheels.flatMap(w =>
    typeof w?.package === 'string' &&
    typeof w.version === 'string' &&
    roots.has(canonicalPackage(w.package))
      ? [{ packageName: canonicalPackage(w.package), version: w.version }]
      : []
  )
  if (pins.length) {
    const result = await queryStartupRelease(source, op, signal, {
      requestedInstalls: pins,
      retries,
    })
    if (pins.some(p => result.excludedVersions[p.packageName]?.includes(p.version)))
      throw new OperationFailure('VERSION_REVOKED', 'yanks', true, '候选包含撤回版本，请重新求解')
  }
  if (op.candidate) op.candidate.pluginPins = pins
  else await prepareConfirmed(client, op, progress, signal, retries, undefined, pins)
}
