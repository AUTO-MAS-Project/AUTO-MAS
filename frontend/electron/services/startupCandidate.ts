import { dialog } from 'electron'
import { existsSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { sha256, type InstalledRelease } from './installedRelease'
import { OperationFailure, OperationHandoff } from './operationHandoffService'
import {
  createRuntimeClient,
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
} from './runtime/pluginConflictReport'
import {
  checkpoint,
  commitPattern,
  digest,
  readJson,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'

type Source = ReturnType<typeof resolveSolverPython> & { stagedSourceRoot?: string }
type Pins = { packageName: string; version: string }[]

export function pluginsDigest(pins: Pins) {
  return digest(pins.map(p => [canonicalPackage(p.packageName), p.version]).sort())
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
    { catalogTarget, requestedInstalls, checkYanks: true },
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
  signal: AbortSignal
) {
  const lines = plugins.flatMap(p => {
    const version = pins.find(pin => pin.packageName === canonicalPackage(p.packageName))?.version
    if (version && p.installedVersion === version) return []
    const data = p.affectedData
    return [
      p.displayName +
        '  ' +
        (p.installedVersion ?? '未安装') +
        ' → ' +
        (version ?? '卸载') +
        '（脚本 ' +
        data.scripts +
        '，计划 ' +
        data.plans +
        '，游戏 ' +
        data.games +
        '）',
    ]
  })
  const { response } = await dialog.showMessageBox({
    type: 'question',
    title: 'AUTO-MAS',
    message: '确认准备 ' + op.target.appVersion + ' 的启动环境？',
    detail: [...lines, '换入前会备份已有的配置、数据和历史记录。'].join('\n'),
    buttons: ['确认并继续', '取消'],
    defaultId: 1,
    cancelId: 1,
    signal,
  })
  if (response !== 0)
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
    candidate.venvDir !== 'runtime/candidates/' + operationId + '/venv' ||
    (candidate.stagedSourceDir || undefined) !== staged ||
    !/^sha256:[a-f0-9]{64}$/.test(candidate.candidateDigest) ||
    !lock?.preservedVerbatim ||
    lock.path !== path ||
    !/^[a-f0-9]{64}$/.test(lock.sha256) ||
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

export async function prepareStartupCandidate(
  config: RuntimeLaunchConfig,
  client: RuntimeClient,
  handoff: OperationHandoff,
  op: StartupOperation,
  release: InstalledRelease | undefined,
  saved: StartupConfig['initializedEnvironment'],
  signal: AbortSignal,
  progress: (message: string) => void
) {
  const { appRoot, dataRoot } = config
  const { target, kind, operationId, userDecisions, failureEvidence } = op
  const first = kind === 'first_run'
  const hot = kind === 'same_sdk_hot_update'
  const upgrade =
    kind === 'full_upgrade' ||
    (!!target.originAppVersion && target.originAppVersion !== target.appVersion)
  const dir = 'runtime/candidates/' + operationId
  const staging = join(appRoot, dir)
  const current = first
    ? undefined
    : checked(await client.run(['workspace', 'check']), 'workspace.check')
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
  let source: Source = resolveSolverPython(config)
  // 首次安装没有可运行只读 CLI 的 Python。只在本次候选目录准备工具，不执行旧环境的 bootstrap。
  if (staged) {
    if (
      !existsSync(join(staging, 'repo')) ||
      (first && !existsSync(resolveSolverPython({ ...config, appRoot: staging }).python))
    ) {
      progress('正在准备目标版本源码')
      mkdirSync(staging, { recursive: true })
      const tools = createRuntimeClient({
        appRoot: staging,
        dataRoot,
        runtimePath: client.runtimePath,
      })
      const stop = () => void tools.stop().catch(() => {})
      signal.throwIfAborted()
      signal.addEventListener('abort', stop, { once: true })
      try {
        const command = first ? ['bootstrap'] : ['workspace', 'sync']
        const actual = checked(
          await tools.run([...command, '--version', target.appVersion]),
          'workspace.sync'
        )
        if (actual.commit !== target.targetSourceCommit)
          throw new Error('下载的源码提交与发行清单不一致')
      } finally {
        signal.removeEventListener('abort', stop)
        await tools.stop()
      }
    }
    if (first) source = resolveSolverPython({ ...config, appRoot: staging })
    source.stagedSourceRoot = join(staging, 'repo')
  }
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
  const needPresets = first || (!target.lastSuccessfulAppVersion && !target.originAppVersion)
  const metadata = await queryStartupRelease(
    source,
    op,
    signal,
    needPresets || upgrade
      ? {
          appVersion: target.appVersion,
          originAppVersion: target.originAppVersion ?? undefined,
          manifest: release ? join(appRoot, 'resources/preset/version-plugins.json') : undefined,
        }
      : undefined
  )
  const preview = await readSolverInputPreview(
    source,
    {
      operationId,
      operationKind: kind,
      includePresets: needPresets,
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
  )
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
  const baseline = {
    appVersion: op.baseline.appVersion,
    sdkVersion: preview.baselineSdkVersion ?? target.sdkVersion,
    sourceCommit: current?.commit as string | undefined,
    environmentDigest: first ? undefined : await environmentDigest(client),
    installedPluginsDigest: pluginsDigest(
      plugins.flatMap(p =>
        p.installedVersion ? [{ packageName: p.packageName, version: p.installedVersion }] : []
      )
    ),
    revocationSnapshotDigest: digest(metadata.excludedVersions),
  }
  const input: RuntimeSolverInput = { ...solverInput, baseline, stagedSourceDir: staged }
  const unchanged = Object.entries(baseline).every(
    ([key, value]) => op.baseline[key as keyof typeof baseline] === value
  )
  op.baseline = { ...baseline, capturedAt: new Date().toISOString() }
  if (
    !first &&
    !upgrade &&
    !hot &&
    !op.candidate &&
    !userDecisions.confirmedUninstalls.length &&
    saved?.appVersion === target.appVersion &&
    saved.sourceCommit === target.targetSourceCommit &&
    saved.environmentDigest === baseline.environmentDigest &&
    saved.sdkVersion === target.sdkVersion &&
    saved.installedPluginsDigest === baseline.installedPluginsDigest &&
    metadata.yanksStatus === 'ok' &&
    preview.baselineSdkVersion === target.sdkVersion &&
    preview.plugins.every(
      p =>
        p.action === 'keep' &&
        !!p.installedVersion &&
        !metadata.excludedVersions[canonicalPackage(p.packageName)]?.includes(p.installedVersion)
    ) &&
    existsSync(join(appRoot, 'runtime/environment/venv/auto-mas-managed-plugins.marker'))
  ) {
    await handoff.verifyTakeover()
    return false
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
    await queryStartupRelease(source, op, signal, undefined, pins)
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
  if (first) checked(await client.run(['environment', 'ensure']), 'environment.ensure')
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
  op.lock = {
    path,
    sha256: solved.lockSha256,
    sizeBytes: solved.lockSizeBytes,
    uvVersion: solved.uvVersion,
    preservedVerbatim: true,
    generatedAt: new Date().toISOString(),
  }
  const pins = pluginPins(solved.wheels, plugins)
  await queryStartupRelease(source, op, signal, undefined, pins)
  if (pins.some(p => metadata.excludedVersions[p.packageName]?.includes(p.version)))
    throw new OperationFailure(
      'VERSION_REVOKED',
      'yanks',
      true,
      '所选版本已撤回，请重新求解替代版本'
    )
  await confirmChanges(op, plugins, pins, signal)
  signal.throwIfAborted()
  userDecisions.confirmedAt = new Date().toISOString()
  checkpoint(appRoot, op)
  progress('正在准备并核验候选环境')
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
  await verify(client, op, staged)
  return true
}
