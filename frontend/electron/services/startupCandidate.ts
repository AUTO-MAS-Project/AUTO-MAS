import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { sha256, type InstalledRelease } from './installedRelease'
import { OperationFailure } from './operationHandoffService'
import {
  readReleaseMetadata,
  readSolverInputPreview,
  resolveSolverPython,
  type RuntimeClient,
  type RuntimeLaunchConfig,
  type RuntimeRunResult,
  type ReleaseMetadata,
  type RuntimeSolverInput,
} from './runtime'
import {
  canonicalPackage,
  uninstallConflictReport,
  type ConflictPlugin,
  type StartupRetry,
  type StartupPlan,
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

type Source = ReturnType<typeof resolveSolverPython> & {
  stagedSourceRoot?: string
  baselineRoot?: string
  hostSite?: string
}
export type ConfirmPlan = (plan: StartupPlan, signal: AbortSignal) => Promise<boolean>

/** 预检代码来自目标版本，旧安装仅作为基线读取。目录换入中断时也遵循相同规则。 */
export function startupSource(
  config: RuntimeLaunchConfig,
  operationId: string,
  kind: string
): Source {
  const source: Source = resolveSolverPython(config)
  if (!operationId) return source
  const candidate = join(config.appRoot, 'runtime/candidates', operationId)
  const previous = join(config.appRoot, 'runtime/previous', operationId)
  const staged = join(candidate, 'repo')
  const python = process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'
  if (existsSync(staged)) source.stagedSourceRoot = staged
  if (kind === 'first_run' || kind === 'full_upgrade') {
    if (source.stagedSourceRoot) {
      if (kind === 'full_upgrade' && existsSync(source.repoRoot)) {
        source.baselineRoot = source.repoRoot
        const site = join(
          config.appRoot,
          'runtime/environment/venv',
          process.platform === 'win32' ? 'Lib/site-packages' : 'lib/python3.12/site-packages'
        )
        if (existsSync(site)) source.hostSite = site
      }
      source.repoRoot = staged
    }
    const tools = join(candidate, 'tools', python)
    if (source.stagedSourceRoot || existsSync(tools)) source.python = tools
  } else if (!existsSync(source.repoRoot) && existsSync(join(previous, 'repo')))
    source.repoRoot = join(previous, 'repo')
  if (
    !existsSync(source.python) &&
    !source.stagedSourceRoot &&
    existsSync(join(candidate, 'venv', python))
  )
    source.python = join(candidate, 'venv', python)
  if (
    !existsSync(source.python) &&
    kind !== 'full_upgrade' &&
    kind !== 'first_run' &&
    existsSync(join(previous, 'venv', python))
  )
    source.python = join(previous, 'venv', python)
  return source
}

// 只取消正在执行的源码命令，交接锁和后续修复仍由启动流程持有。
async function runSourceCommand(client: RuntimeClient, args: string[], signal?: AbortSignal) {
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

// 直接覆盖、外部交接及换入续做使用同一份目标工具。已经换入源码时不再访问候选仓库。
export async function prepareSource(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  signal?: AbortSignal
) {
  const source = startupSource(config, op.operationId, op.kind)
  if (
    source.stagedSourceRoot &&
    (op.kind === 'first_run' || op.kind === 'full_upgrade') &&
    (op.stage === 'preparing' || !existsSync(source.python))
  ) {
    const commit = op.target.targetSourceCommit
    if (!commit || !commitPattern.test(commit)) throw new Error('无法确认目标源码提交')
    checked(
      await runSourceCommand(
        client,
        ['environment', 'ensure', '--tools-for', op.operationId, '--release-commit', commit],
        signal
      ),
      'environment.ensure'
    )
  }
  return source
}

type Pins = { packageName: string; version: string }[]

export function pluginsDigest(pins: Pins) {
  return digest(pins.map(p => [canonicalPackage(p.packageName), p.version]).sort())
}

// 整包升级在旧进程求解，新进程会按同一份 T06 输入重验。两端必须生成相同的基线。
export function candidateBaseline(
  current: RuntimeSolverInput['baseline'],
  plugins: readonly ConflictPlugin[],
  excludedVersions: ReleaseMetadata['excludedVersions']
): RuntimeSolverInput['baseline'] {
  return {
    ...current,
    installedPluginsDigest: pluginsDigest(
      plugins.flatMap(p =>
        p.installedVersion ? [{ packageName: p.packageName, version: p.installedVersion }] : []
      )
    ),
    revocationSnapshotDigest: digest(excludedVersions),
  }
}

export async function environmentDigest(client: RuntimeClient) {
  const run = await client.baselineDigest()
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
  catalogTarget?: Parameters<typeof readReleaseMetadata>[2]['catalogTarget'],
  requestedInstalls?: Pins
) {
  const evidence = op.failureEvidence
  const release: ReleaseMetadata = { excludedVersions: evidence.excludedVersions }
  const error = await readReleaseMetadata(
    source,
    release,
    { catalogTarget, requestedInstalls, checkYanks: true, pinsOnly: !!requestedInstalls?.length },
    signal
  )
  evidence.t02YanksStatus = release.yanksStatus ?? 'incomplete'
  if (error || !release.yanksChecked) {
    evidence.outcome = 'query_incomplete'
    throw new OperationFailure(
      error?.code ?? 'YANK_QUERY_INCOMPLETE',
      error?.code === 'RELEASE_CATALOG_UNAVAILABLE' ? 'catalog' : 'yanks',
      true,
      error?.message ?? '未能查清撤包状态，请重试'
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

function pluginPins(wheels: unknown, plugins: readonly ConflictPlugin[]): Pins {
  if (!Array.isArray(wheels)) throw new Error('候选缺少发行包清单')
  const resolved = new Map<string, string>()
  for (const wheel of wheels) {
    if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string')
      throw new Error('候选发行包信息无效')
    resolved.set(canonicalPackage(wheel.package), wheel.version)
  }
  return plugins
    .filter(p => p.action !== 'uninstall')
    .map(p => {
      const packageName = canonicalPackage(p.packageName)
      const version = resolved.get(packageName)
      if (!version) throw new Error('候选缺少插件 ' + p.packageName)
      return { packageName, version }
    })
}

async function confirmChanges(
  op: StartupOperation,
  plugins: readonly ConflictPlugin[],
  pins: Pins,
  signal: AbortSignal,
  confirm: ConfirmPlan,
  retry?: StartupRetry
) {
  const uninstalls = op.userDecisions.confirmedUninstalls
  const resolved = pins.filter(
    p =>
      plugins.find(item => canonicalPackage(item.packageName) === p.packageName)
        ?.installedVersion !== p.version
  )
  if (!uninstalls.length && !resolved.length) return
  if (
    retry?.resolved &&
    isDeepStrictEqual(uninstalls, retry.uninstalls) &&
    pluginsDigest(retry.resolved) === pluginsDigest(resolved)
  )
    return
  const accepted = await confirm(
    { operationId: op.operationId, choices: plugins, changes: { uninstalls, resolved } },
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
}

async function verify(client: RuntimeClient, op: StartupOperation, staged?: string) {
  const { operationId, candidate, lock, target } = op
  const path = 'runtime-state/operations/' + operationId + '/native.uv.lock'
  if (
    !candidate ||
    !lock ||
    !validCandidate(op) ||
    (candidate.stagedSourceDir || undefined) !== staged ||
    (await sha256(join(client.appRoot, path))) !== lock.sha256
  )
    throw new OperationFailure(
      'CANDIDATE_INVALID',
      'candidate.verify',
      true,
      '候选位置或原生锁与记录不一致'
    )
  const data = checked(
    await client.verifyCandidate({ operationId, expectedDigest: candidate.candidateDigest }),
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
  >,
  appRoot?: string
) {
  const first = kind === 'first_run'
  const originAppVersion = target.originAppVersion ?? undefined
  const upgrade =
    kind === 'full_upgrade' || (!!originAppVersion && originAppVersion !== target.appVersion)
  const includePresets = first || (!target.lastSuccessfulAppVersion && !originAppVersion)
  const catalogTarget =
    includePresets || upgrade
      ? {
          appVersion: target.appVersion,
          originAppVersion,
          manifest: appRoot ? join(appRoot, 'resources/preset/version-plugins.json') : undefined,
        }
      : undefined
  return { first, upgrade, includePresets, catalogTarget }
}

async function inspectStartupSource(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  release: InstalledRelease | undefined,
  signal: AbortSignal,
  progress: (message: string) => void
) {
  const { appRoot } = config
  const { target, kind, operationId } = op
  const { first, upgrade, includePresets, catalogTarget } = startupReleasePlan(
    kind,
    target,
    release ? appRoot : undefined
  )
  const hot = kind === 'same_sdk_hot_update'
  const dir = 'runtime/candidates/' + operationId
  const staging = join(appRoot, dir)
  const current = first
    ? undefined
    : checked(await client.run(['workspace', 'check']), 'workspace.check')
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
  const staged = current?.commit !== target.targetSourceCommit || first ? dir + '/repo' : undefined
  if (
    !target.targetSourceCommit ||
    !commitPattern.test(target.targetSourceCommit) ||
    (hot && !staged)
  )
    throw new Error('无法确认目标源码提交')
  if (staged && !existsSync(join(staging, 'repo'))) {
    signal.throwIfAborted()
    progress('正在准备目标版本源码')
    const actual = checked(
      await runSourceCommand(
        client,
        [
          'workspace',
          'stage',
          '--operation-id',
          operationId,
          '--version',
          target.appVersion,
          '--release-commit',
          target.targetSourceCommit,
        ],
        signal
      ),
      'workspace.stage'
    )
    if (actual.commit !== target.targetSourceCommit || actual.staged !== true)
      throw new Error('下载的源码提交与发行清单不一致')
  }
  const source = await prepareSource(config, client, op, signal)
  signal.throwIfAborted()
  const caps = readJson<Record<string, number>>(
    join(source.stagedSourceRoot ?? source.repoRoot, 'res/runtime-capabilities.json')
  )
  if (
    caps?.solverInput !== 1 ||
    caps.businessReadinessStages !== 1 ||
    caps.deferredBusinessStart !== 1
  )
    throw new OperationFailure(
      'HANDOFF_UNSUPPORTED',
      'workspace.check',
      true,
      '目标后端缺少启动检查能力，请更新完整安装包'
    )
  progress('正在核对发行清单和插件撤包状态')
  const metadata = await queryStartupRelease(source, op, signal, catalogTarget)
  return { source, current, staged, metadata, includePresets, first, upgrade, hot }
}

export async function prepareStartupCandidate(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  release: InstalledRelease | undefined,
  saved: StartupConfig['initializedEnvironment'],
  signal: AbortSignal,
  progress: (message: string) => void,
  confirm: ConfirmPlan,
  retry?: StartupRetry
) {
  const { appRoot } = config
  const { target, kind, userDecisions, failureEvidence } = op
  let { operationId } = op
  // 摘要失败时中止并行的源码准备和撤包查询，等它们退出后再向上报告原始故障。
  const abortSource = new AbortController()
  const sourceSignal = AbortSignal.any([signal, abortSource.signal])
  const [inspection, environment] = await Promise.allSettled([
    inspectStartupSource(config, client, op, release, sourceSignal, progress),
    kind === 'first_run'
      ? undefined
      : environmentDigest(client).catch(error => {
          abortSource.abort(error)
          throw error
        }),
  ])
  if (environment.status === 'rejected') throw environment.reason
  if (inspection.status === 'rejected') throw inspection.reason
  const { source, current, staged, metadata, includePresets, first, upgrade, hot } =
    inspection.value
  const currentDigest = environment.value
  // T02 已读取全部现装发行插件。健康复用不需要构造 T06 输入或分配操作号。
  const matchesBaseline =
    !first &&
    !upgrade &&
    !userDecisions.confirmedUninstalls.length &&
    saved &&
    saved.appVersion === target.appVersion &&
    saved.sourceCommit === current?.commit &&
    saved.environmentDigest === currentDigest &&
    saved.sdkVersion &&
    (!target.sdkVersion || saved.sdkVersion === target.sdkVersion) &&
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
    checkpoint(appRoot, op)
    operationId = op.operationId
  }
  const compareActive = hot && staged && matchesBaseline && !op.lock
  const [preview, active] = await Promise.all([
    readSolverInputPreview(
      source,
      {
        operationId,
        operationKind: kind,
        includePresets,
        target: {
          appVersion: target.appVersion,
          originAppVersion: target.originAppVersion,
          sdkVersion: target.sdkVersion || undefined,
          platform: target.platform,
          pythonVersion: target.pythonVersion || undefined,
          targetSourceCommit: target.targetSourceCommit,
          sourceChannel: target.sourceChannel,
        },
        catalog: metadata.catalog,
        excludedVersions: metadata.excludedVersions,
        confirmedUninstalls: userDecisions.confirmedUninstalls,
      },
      signal
    ),
    compareActive
      ? readSolverInputPreview(
          resolveSolverPython(config),
          {
            operationId,
            operationKind: 'existing_install_repair',
            includePresets: false,
            target: {
              appVersion: target.appVersion,
              sdkVersion: target.sdkVersion || undefined,
              platform: target.platform,
              pythonVersion: target.pythonVersion || undefined,
              targetSourceCommit: current?.commit as string,
            },
            excludedVersions: metadata.excludedVersions,
            confirmedUninstalls: [],
          },
          signal
        )
      : undefined,
  ])
  if (preview.status === 'error') {
    if (preview.queryIncomplete) failureEvidence.outcome = 'query_incomplete'
    throw new OperationFailure(preview.code, 'candidate.input', true, preview.message)
  }
  const { solverInput, plugins } = preview
  if (
    solverInput.operationId !== operationId ||
    solverInput.target.appVersion !== target.appVersion ||
    solverInput.target.targetSourceCommit !== target.targetSourceCommit ||
    solverInput.target.platform !== target.platform ||
    (target.pythonVersion && solverInput.target.pythonVersion !== target.pythonVersion) ||
    (target.sdkVersion && solverInput.target.sdkVersion !== target.sdkVersion) ||
    (hot && solverInput.target.sdkVersion !== preview.baselineSdkVersion)
  )
    throw new Error('目标源码或 SDK 与交接不匹配，请使用完整安装包')
  Object.assign(target, solverInput.target)
  if (!preview.readyToSolve || preview.uninstallConflicts.length) {
    const report = uninstallConflictReport(operationId, preview.uninstallConflicts, plugins)
    failureEvidence.outcome = 'unsolvable'
    failureEvidence.conflicts = report.conflicts
    throw new OperationFailure('UNINSTALL_BLOCKED', report.stage, false, report.message)
  }
  if (
    userDecisions.confirmedUninstalls.some(
      name => !plugins.some(p => p.pluginName === name && p.action === 'uninstall')
    )
  )
    throw new Error('卸载选择与当前已装插件不匹配，需要重新确认')
  const baseline = candidateBaseline(
    {
      appVersion: op.baseline.appVersion,
      sdkVersion: preview.baselineSdkVersion ?? target.sdkVersion,
      sourceCommit: current?.commit as string | undefined,
      environmentDigest: currentDigest,
    },
    plugins,
    metadata.excludedVersions
  )
  const input: RuntimeSolverInput = { ...solverInput, baseline, stagedSourceDir: staged }
  const unchanged = Object.entries(baseline).every(
    ([key, value]) => op.baseline[key as keyof typeof baseline] === value
  )
  op.baseline = { ...baseline, capturedAt: new Date().toISOString() }
  // 同 SDK 不代表依赖不变。让现役源码和目标源码分别生成 T06 输入，只有两边一致才只换源码。
  if (
    active?.status === 'ok' &&
    staged &&
    currentDigest &&
    metadata.packages &&
    saved?.sdkVersion === target.sdkVersion &&
    saved.installedPluginsDigest === baseline.installedPluginsDigest &&
    plugins.every(p => p.action === 'keep' && p.installedVersion) &&
    active.readyToSolve &&
    !active.uninstallConflicts.length &&
    active.solverInput.operationId === operationId &&
    active.solverInput.target.targetSourceCommit === baseline.sourceCommit &&
    active.solverInput.target.appVersion === target.appVersion &&
    active.solverInput.target.sdkVersion === target.sdkVersion &&
    active.solverInput.target.pythonVersion === target.pythonVersion &&
    active.solverInput.target.platform === target.platform &&
    Array.isArray(input.hostDependencies) &&
    Array.isArray(input.requirements) &&
    (['hostDependencies', 'hostConstraints', 'requirements', 'sdkPinnedPackages'] as const).every(
      key => isDeepStrictEqual(active.solverInput[key], input[key])
    )
  ) {
    op.candidate = {
      reuseActiveVenv: true,
      venvDir: null,
      stagedSourceDir: staged,
      candidateDigest: currentDigest,
      verifiedAt: new Date().toISOString(),
      pluginPins: metadata.packages,
    }
    return true
  }
  const previous =
    op.candidate &&
    readJson<RuntimeSolverInput>(
      join(appRoot, 'runtime-state/operations', operationId, 'solver-input.json')
    )
  const reuse =
    op.candidate &&
    unchanged &&
    userDecisions.confirmedAt &&
    isDeepStrictEqual(previous, JSON.parse(JSON.stringify(input)))
  checkpoint(appRoot, op, 'preparing')
  if (reuse && op.candidate) {
    progress('正在复核交接候选')
    const wheels = await verify(client, op, staged)
    const pins = pluginPins(wheels, plugins)
    if (pins.length) await queryStartupRelease(source, op, signal, undefined, pins)
    if (!pins.some(p => metadata.excludedVersions[p.packageName]?.includes(p.version))) {
      op.candidate.pluginPins = pins
      return true
    }
    input.excludedVersions = metadata.excludedVersions
    op.baseline.revocationSnapshotDigest = baseline.revocationSnapshotDigest = digest(
      metadata.excludedVersions
    )
  }
  op.candidate = null
  op.lock = null
  userDecisions.confirmedAt = null
  checkpoint(appRoot, op)
  progress('正在联合检查插件依赖')
  let pins: Pins
  for (;;) {
    const prior = digest(input.excludedVersions ?? {})
    const run = await client.solveCandidate({ operationId, solverInput: input, plugins })
    if (run.conflictReport) {
      const report = run.conflictReport
      failureEvidence.outcome =
        report.outcome === 'uninstall_blocked'
          ? 'unsolvable'
          : report.outcome === 'failed'
            ? 'prepare_failed'
            : report.outcome
      failureEvidence.conflicts = report.conflicts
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
      solved.lockSha256 !== (await sha256(join(appRoot, path))) ||
      typeof solved.lockSizeBytes !== 'number' ||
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
    pins = pluginPins(solved.wheels, plugins)
    const checkedPins = pins.length
      ? await queryStartupRelease(source, op, signal, undefined, pins)
      : metadata
    if (!pins.some(p => checkedPins.excludedVersions[p.packageName]?.includes(p.version))) {
      op.lock = lock
      break
    }
    input.excludedVersions = checkedPins.excludedVersions
    op.baseline.revocationSnapshotDigest = baseline.revocationSnapshotDigest = digest(
      input.excludedVersions
    )
    checkpoint(appRoot, op)
    if (prior === baseline.revocationSnapshotDigest)
      throw new OperationFailure('VERSION_REVOKED', 'yanks', true, '求解仍选中了已撤回版本')
  }
  await confirmChanges(op, plugins, pins, signal, confirm, retry)
  signal.throwIfAborted()
  userDecisions.confirmedAt = new Date().toISOString()
  checkpoint(appRoot, op)
  progress('正在准备并核验候选环境')
  await prepareConfirmed(client, op, staged, pins)
  return true
}

async function prepareConfirmed(
  client: RuntimeClient,
  op: StartupOperation,
  staged?: string,
  pins?: Pins
) {
  const { operationId } = op
  if (!op.lock || !op.userDecisions.confirmedAt) throw new Error('缺少已确认的原生锁')
  const prepared = checked(
    await client.prepareCandidate({ operationId }),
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

// 在线交接可只有原生锁和求解输入。只查询其中的插件根依赖，不将宿主的全部间接依赖提交给 T02。
export async function resumeCandidate(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  op: StartupOperation,
  signal: AbortSignal
) {
  const { operationId, baseline } = op
  const source = await prepareSource(config, client, op)
  const current = await queryStartupRelease(source, op, signal)
  if (
    (op.kind !== 'first_run' && (await environmentDigest(client)) !== baseline.environmentDigest) ||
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
    wheels = await verify(client, op, op.candidate.stagedSourceDir ?? undefined)
  } else {
    // 在线批次在排空阶段中断时只有锁。先由 Runtime 按求解证据核验锁，再检查锁定版本。
    const lock = checked(
      await client.verifyCandidate({ operationId, lockOnly: true }),
      'candidate.verify',
      operationId
    )
    if (!op.lock || lock.lockVerified !== true || lock.lockSha256 !== op.lock.sha256)
      throw new OperationFailure(
        'CANDIDATE_INVALID',
        'candidate.verify',
        true,
        '原生锁与已确认批次不一致'
      )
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
    const result = await queryStartupRelease(source, op, signal, undefined, pins)
    if (pins.some(p => result.excludedVersions[p.packageName]?.includes(p.version)))
      throw new OperationFailure('VERSION_REVOKED', 'yanks', true, '候选包含撤回版本，请重新求解')
  }
  if (op.candidate) op.candidate.pluginPins = pins
  else await prepareConfirmed(client, op, undefined, pins)
}
