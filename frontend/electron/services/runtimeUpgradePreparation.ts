import * as fs from 'node:fs/promises'
import * as path from 'node:path'
import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { compareVersions } from './updateVersion'
import { downloadAndCopy, DownloadWriterUnconfirmed } from './backendDownloadService'
import {
  alignRuntimeBinaryWithLatest,
  buildRuntimeBinarySources,
  checkRuntimeBinaryLatest,
  fetchTrustedRuntimeHash,
  hashFileSha256,
  runtimeAssetName,
  syncRuntimeBinary,
  type RuntimeBinaryAlignOptions,
  type RuntimeBinaryAlignResult,
} from './runtimeBinaryService'
import { resolveRuntimeReleaseChannel } from './runtimeReleaseService'
import {
  buildRuntimeEnv,
  createRuntimeClient,
  type RuntimeLaunchConfig,
  type RuntimeRunResult,
  type RuntimeSolverInput,
} from './runtime'
import { precheckAppVersion } from './appUpdateService'
import { UpdateMaterial } from './updateStaging'
import { isSkippedHotUpdate, OperationFailure } from './operationHandoffService'
import { getLogger } from './logger'

const hotUpdateLogger = getLogger('热更候选准备')

export interface PreparedRuntimeAlignment {
  apply(options: RuntimeBinaryAlignOptions): Promise<RuntimeBinaryAlignResult>
  dispose(): Promise<void>
}

/** 仍有后端时取得并复制 Runtime；替换阶段只读前端副本和本次可信校验信息。 */
export async function prepareRuntimeBinary(
  config: RuntimeLaunchConfig,
  baseUrl: string,
  version: string,
  signal?: AbortSignal
): Promise<PreparedRuntimeAlignment> {
  // 检查目标 Runtime 版本与可信来源，通过后端下载中心预取并复制二进制，返回停机后可执行的对齐入口。
  if (!config.runtimePath) throw new Error('找不到 Runtime 可执行文件')
  const channel = resolveRuntimeReleaseChannel(version)
  const check = await checkRuntimeBinaryLatest({
    runtimePath: config.runtimePath,
    appRoot: config.appRoot,
    channel,
  })
  if (check.status === 'skipped' || check.status === 'current') {
    return {
      async apply() {
        // 当前无需下载或已满足版本时直接返回检查结果，不创建材料目录。
        return check.status === 'skipped'
          ? { status: 'skipped' }
          : { status: 'current', target: check.target }
      },
      async dispose() {
        // 没有创建暂存文件，无需释放磁盘资源。
      },
    }
  }
  if (check.status === 'unavailable' || !check.target)
    throw new Error(check.error || '无法确定 Runtime 版本')
  const target = check.target
  const trusted = await fetchTrustedRuntimeHash(target.version)
  if (trusted.status !== 'found') throw new Error(trusted.error)
  let material: UpdateMaterial | undefined
  let prepared: string | undefined
  let lastError: unknown
  for (const source of buildRuntimeBinarySources(target.version)) {
    signal?.throwIfAborted()
    let attempt: UpdateMaterial | undefined
    try {
      attempt = await UpdateMaterial.create(config.dataRoot, 'runtime', target.version)
      const file = path.join(attempt.directory, runtimeAssetName(target.version))
      await downloadAndCopy(
        baseUrl,
        { url: source.url, rid: target.version, content_hash: trusted.hash },
        `${file}.part`,
        { signal }
      )
      if ((await hashFileSha256(`${file}.part`)) !== trusted.hash)
        throw new Error('Runtime 文件校验失败')
      signal?.throwIfAborted()
      await fs.rename(`${file}.part`, file)
      await attempt.setPhase('ready')
      signal?.throwIfAborted()
      material = attempt
      prepared = file
      break
    } catch (error) {
      if (error instanceof DownloadWriterUnconfirmed) throw error
      signal?.throwIfAborted()
      lastError = error
    } finally {
      // 每个来源有独立目录，校验失败、取消或收尾失败均释放前端副本。
      if (attempt !== material) await attempt?.dispose()
    }
  }
  if (!material || !prepared) throw lastError ?? new Error('Runtime 下载失败')
  const owned = material
  const file = prepared
  let active: Promise<RuntimeBinaryAlignResult> | undefined
  let disposed = false
  return {
    async apply(options) {
      // 会话持有完整材料；禁止释放后使用或并行对齐，并跟踪消费结束后再允许删除。
      if (disposed || active) throw new Error('Runtime 更新材料已释放或正在使用')
      active = alignRuntimeBinaryWithLatest({
        ...options,
        fetchLatest: async () => /* 向对齐流程返回准备阶段已经确认的目标版本和可信来源。 */ ({
          status: 'resolved',
          version: target.version,
          source: trusted.source,
        }),
        sync: syncOptions =>
          /* 使用准备好的摘要和本地文件执行 Runtime 二进制同步。 */ syncRuntimeBinary({
            ...syncOptions,
            fetchText: async () => /* 向同步校验提供可信来源中已确认的文件摘要与发行文件名。 */ ({
              kind: 'text',
              text: `${trusted.hash}  ${runtimeAssetName(target.version)}`,
            }),
            download: async (_url, destination) => {
              // 把前端暂存的 Runtime 二进制复制到同步流程指定的位置，不再次访问网络。
              await fs.copyFile(file, destination)
              return { success: true }
            },
          }),
      })
      try {
        return await active
      } finally {
        active = undefined
      }
    },
    async dispose() {
      // 重复释放安全；先阻止新消费，再等待正在执行的对齐和文件复制结束。
      disposed = true
      await active?.catch(() => {})
      await owned.dispose()
    },
  }
}

/** 前端在停止后端前预检目标依赖，再准备 Runtime 二进制。 */
export async function prepareCoreUpgrade(
  config: RuntimeLaunchConfig,
  baseUrl: string,
  version: string,
  signal?: AbortSignal
): Promise<PreparedRuntimeAlignment> {
  // 通过 Runtime 客户端读取目标 core 信息，调用后端兼容性预检并准备二进制对齐，结束时释放客户端。
  const client = createRuntimeClient({
    runtimePath: config.runtimePath!,
    appRoot: config.appRoot,
    dataRoot: config.dataRoot,
  })
  const stop = () => {
    // 收到取消时请求停止准备阶段使用的 Runtime 客户端。
    void client.stop()
  }
  signal?.addEventListener('abort', stop, { once: true })
  let prepared: PreparedRuntimeAlignment | undefined
  try {
    const current = await client.run(['workspace', 'check'])
    if (!current.success) throw new Error(current.result.message)
    const sameVersion =
      typeof current.result.details.version === 'string' &&
      compareVersions(current.result.details.version, version) === 0
    if (sameVersion) {
      // 同版本热更也可能改变依赖，必须检查远端候选提交，不能复用当前安装版本的依赖。
      const remote = await client.run(['workspace', 'check', '--remote'])
      if (!remote.success) throw new Error(remote.result.message)
      const commit = remote.result.details.remoteCommit
      if (typeof commit !== 'string' || !/^[a-f0-9]{40}$/i.test(commit))
        throw new Error('Runtime 未返回有效的更新提交，无法检查插件兼容性')
      if (isSkippedHotUpdate(config.appRoot, commit))
        throw new OperationFailure(
          'HOT_UPDATE_COMMIT_SKIPPED',
          'workspace.check',
          false,
          '该热更提交已回退，等待新的提交后再检查'
        )
      await precheckAppVersion(baseUrl, version, commit, signal)
      // TODO(plugin-migration): Runtime 支持固定目标提交后，对齐预检与实际更新对象。
    } else {
      await precheckAppVersion(baseUrl, version, undefined, signal)
    }
    signal?.throwIfAborted()
    prepared = await prepareRuntimeBinary(config, baseUrl, version, signal)
  } finally {
    signal?.removeEventListener('abort', stop)
    await client.stop().catch(async error => {
      // 客户端未能收尾或准备末尾收到取消时，材料不能脱离返回对象而泄漏。
      await prepared?.dispose()
      throw error
    })
    if (signal?.aborted) await prepared?.dispose()
  }
  signal?.throwIfAborted()
  return prepared
}

export interface PreparedHotUpdate {
  operationId: string
  target: RuntimeSolverInput['target']
  baseline: Required<RuntimeSolverInput['baseline']> & { capturedAt: string }
  lock: {
    path: string
    sha256: string
    sizeBytes: number
    uvVersion: string
    preservedVerbatim: true
    generatedAt: string
  }
  candidate: {
    venvDir: string
    stagedSourceDir: string
    candidateDigest: string
    verifiedAt: string
  }
  commitMessage?: string
}

export type HotUpdatePreparation =
  | { status: 'unsupported' }
  | { status: 'unchanged' | 'skipped' | 'requires_full_upgrade'; commit: string }
  | { status: 'prepared'; prepared: PreparedHotUpdate }

const HOT_UPDATE_CAPABILITIES = [
  'workspace.stage.candidate.v1',
  'candidate.solve.v1',
  'operation.handoff.v1',
] as const
const GIT_COMMIT = /^[a-f0-9]{40}$/
const SHA256 = /^[a-f0-9]{64}$/
const OPERATION_ID = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/

function checkedRuntimeResult(run: RuntimeRunResult, stage?: string, operationId?: string) {
  if (run.protocolErrors.length || run.result.operationId !== run.hello.operationId)
    throw new Error('Runtime 热更回执与当前操作不一致')
  if (!run.success || run.exitCode !== 0) throw new Error(run.result.message)
  if (
    (stage && run.result.stage !== stage) ||
    (operationId && run.result.details.operationId !== operationId)
  )
    throw new Error('Runtime 热更回执与当前操作不一致')
  return run.result.details
}

function readCurrentHostJson(
  config: RuntimeLaunchConfig,
  args: string[],
  signal: AbortSignal,
  stdin?: Record<string, unknown>
): Promise<Record<string, unknown>> {
  signal.throwIfAborted()
  const repo = path.join(config.appRoot, 'repo')
  const environment = path.join(config.appRoot, 'runtime', 'environment', 'venv')
  const python =
    process.platform === 'win32'
      ? path.join(environment, 'Scripts', 'python.exe')
      : path.join(environment, 'bin', 'python')
  return new Promise((resolve, reject) => {
    const child = execFile(
      python,
      ['-B', ...args],
      {
        cwd: repo,
        env: { ...process.env, ...buildRuntimeEnv(config.dataRoot) },
        encoding: 'utf8',
        windowsHide: true,
        signal,
        timeout: 70_000,
        maxBuffer: 4 * 1024 * 1024,
      },
      (error, stdout) => {
        if (signal.aborted) return reject(signal.reason)
        if (error && error.code !== 1) return reject(new Error('本地热更预检未能完成'))
        try {
          const result: unknown = JSON.parse(stdout)
          if (!result || typeof result !== 'object' || Array.isArray(result))
            throw new Error('本地热更预检未返回有效结果')
          resolve(result as Record<string, unknown>)
        } catch {
          reject(new Error('本地热更预检未返回有效结果'))
        }
      }
    )
    if (stdin) {
      child.stdin?.on('error', () => {})
      child.stdin?.end(JSON.stringify(stdin))
    }
  })
}

const CURRENT_PLUGIN_BASELINE = `
import json, site, sys
from pathlib import Path
from app.plugin.runtime.solver_input import read_registry_records_from_file, resolve_target_sdk

sdk = resolve_target_sdk(repo_root=Path.cwd(), host_site_dirs=tuple(map(Path, site.getsitepackages())))
records = read_registry_records_from_file(Path(sys.argv[1]))
plugins = sorted([
    (item.plugin_name, item.package_name, item.version, item.source, item.enabled,
     item.import_name, item.code_drift, sorted(item.requires_dist), sorted(item.requires), item.config_types)
    for item in records if item.source in ("installed", "local") and item.code_drift != "package_removed"
])
print(json.dumps({"sdkVersion": str(sdk.version), "plugins": plugins}))
`

function hotUpdateDigest(snapshot: unknown): string {
  return 'sha256:' + createHash('sha256').update(JSON.stringify(snapshot), 'utf8').digest('hex')
}

async function discardUnverifiedHotUpdate(appRoot: string, operationId: string) {
  const root = await fs.realpath(appRoot)
  const expected = path.join(root, 'runtime', 'candidates', operationId)
  try {
    const info = await fs.lstat(expected)
    if (!info.isDirectory() || path.relative(expected, await fs.realpath(expected)))
      throw new Error('不能确认热更候选目录的位置')
    await fs.rm(expected, { recursive: true, maxRetries: 3 })
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
}

/** 为下次启动接管准备独立候选。接管方核对基线并持有操作锁后，才发布活跃记录。 */
export async function prepareSameSdkHotUpdate(
  config: RuntimeLaunchConfig,
  appVersion: string,
  signal: AbortSignal
): Promise<HotUpdatePreparation> {
  if (config.mode !== 'managed' || !config.runtimePath) return { status: 'unsupported' }
  signal.throwIfAborted()
  const client = createRuntimeClient({
    runtimePath: config.runtimePath,
    appRoot: config.appRoot,
    dataRoot: config.dataRoot,
  })
  const stop = () => {
    void client.stop().catch(() => {})
  }
  signal.addEventListener('abort', stop, { once: true })
  let attempt: string | undefined
  let prepared = false
  let preparationFailed = false
  try {
    const capabilities = await client.run(['version'])
    checkedRuntimeResult(capabilities)
    if (!HOT_UPDATE_CAPABILITIES.every(cap => capabilities.hello.capabilities.includes(cap)))
      return { status: 'unsupported' }

    const current = checkedRuntimeResult(await client.run(['workspace', 'check']))
    if (
      current.healthy !== true ||
      typeof current.version !== 'string' ||
      typeof current.commit !== 'string' ||
      !GIT_COMMIT.test(current.commit)
    )
      throw new Error('无法确认当前受管源码提交')
    if (compareVersions(current.version, appVersion) !== 0)
      return { status: 'requires_full_upgrade', commit: current.commit }

    signal.throwIfAborted()
    const stage = await client.run(['workspace', 'stage', '--candidate', '--version', appVersion])
    const operationId = stage.result.operationId
    if (
      !OPERATION_ID.test(operationId) ||
      operationId !== stage.hello.operationId ||
      stage.protocolErrors.length
    )
      throw new Error('Runtime 热更操作编号无效')
    if (!stage.hello.capabilities.includes('workspace.stage.candidate.v1'))
      throw new Error('Runtime 未确认独立热更暂存能力')
    const stagedSourceDir = `runtime/candidates/${operationId}/repo`
    attempt = operationId
    const staged = checkedRuntimeResult(stage)
    if (
      typeof staged.commit !== 'string' ||
      !GIT_COMMIT.test(staged.commit) ||
      typeof staged.version !== 'string' ||
      compareVersions(staged.version, appVersion) !== 0 ||
      staged.baseCommit !== current.commit
    )
      throw new Error('Runtime 暂存目标与当前热更基线不一致')
    const commit = staged.commit
    if (staged.staged === false) {
      // Runtime 会清理明确拒绝或无需暂存的操作目录。
      attempt = undefined
      if (staged.needsFullUpgrade === true) return { status: 'requires_full_upgrade', commit }
      if (staged.skipped === true) return { status: 'skipped', commit }
      if (commit === current.commit) return { status: 'unchanged', commit }
    }
    if (staged.staged !== true || staged.stagedSourceDir !== stagedSourceDir)
      throw new Error('Runtime 未生成本次独立热更源码')
    const stagedRoot = path.join(config.appRoot, stagedSourceDir)
    const start = checkedRuntimeResult(await client.baselineDigest())
    if (
      typeof start.environmentDigest !== 'string' ||
      !/^sha256:[a-f0-9]{64}$/.test(start.environmentDigest)
    )
      throw new Error('Runtime 未返回当前受管环境摘要')
    const registryPath = path.join(config.dataRoot, 'config', 'plugin_registry.yaml')
    const readHostBaseline = () =>
      readCurrentHostJson(config, ['-c', CURRENT_PLUGIN_BASELINE, registryPath], signal)
    const installed = await readHostBaseline()
    if (
      typeof installed.sdkVersion !== 'string' ||
      !installed.sdkVersion ||
      !Array.isArray(installed.plugins)
    )
      throw new Error('无法读取当前环境的 SDK 及已装插件')
    const yanks = await readCurrentHostJson(
      config,
      ['-m', 'app.plugin.release_query', 'yanks', '--registry', registryPath],
      signal
    )
    const exclusions = yanks.excludedVersions
    if (
      (yanks.status !== 'ok' && yanks.status !== 'yanked') ||
      !exclusions ||
      typeof exclusions !== 'object' ||
      Array.isArray(exclusions) ||
      !Object.values(exclusions).every(
        versions =>
          Array.isArray(versions) && versions.every(version => typeof version === 'string')
      )
    )
      throw new OperationFailure(
        'YANK_QUERY_INCOMPLETE',
        'candidate.input',
        true,
        '未完成插件撤回状态查询，当前后端可以继续使用'
      )
    const byPackage = exclusions as Record<string, string[]>
    const revocations = Object.keys(byPackage)
      .sort()
      .map(name => [name, [...byPackage[name]].sort()])
    const capturedAt = new Date().toISOString()

    const preview = await readCurrentHostJson(
      config,
      [
        '-m',
        'app.plugin.solver_input',
        '--request',
        '-',
        '--data-root',
        config.dataRoot,
        '--repo-root',
        path.join(config.appRoot, 'repo'),
        '--staged-source',
        stagedRoot,
      ],
      signal,
      {
        operationKind: 'same_sdk_hot_update',
        operationId,
        target: {
          appVersion,
          targetSourceCommit: commit,
          sdkVersion: installed.sdkVersion,
        },
        excludedVersions: exclusions,
        confirmedUninstalls: [],
      }
    )
    if (preview.code === 'SDK_VERSION_MISMATCH' || preview.code === 'TARGET_APP_VERSION_MISMATCH')
      return { status: 'requires_full_upgrade', commit }
    if (preview.status !== 'ok' || preview.readyToSolve !== true)
      throw new Error('未能为该提交取得完整的插件联合求解输入')
    const solverInput = preview.solverInput as RuntimeSolverInput | undefined
    if (
      solverInput?.schemaVersion !== 1 ||
      solverInput.operationId !== operationId ||
      solverInput.target?.targetSourceCommit !== commit ||
      solverInput.target.sdkVersion !== installed.sdkVersion ||
      solverInput.target.appVersion !== appVersion ||
      !Array.isArray(solverInput.hostDependencies) ||
      !Array.isArray(solverInput.requirements)
    )
      throw new Error('插件求解输入与同 SDK 热更目标不匹配')
    const baseline = {
      appVersion,
      sdkVersion: installed.sdkVersion,
      sourceCommit: current.commit,
      environmentDigest: start.environmentDigest,
      installedPluginsDigest: hotUpdateDigest(installed.plugins),
      revocationSnapshotDigest: hotUpdateDigest(revocations),
    }

    signal.throwIfAborted()
    const lock = checkedRuntimeResult(
      await client.solveCandidate({
        operationId,
        solverInput: { ...solverInput, baseline, stagedSourceDir },
      }),
      'candidate.solve',
      operationId
    )
    const lockPath = `runtime-state/operations/${operationId}/native.uv.lock`
    if (
      lock.operationId !== operationId ||
      lock.lockPath !== lockPath ||
      typeof lock.lockSha256 !== 'string' ||
      !SHA256.test(lock.lockSha256) ||
      typeof lock.lockSizeBytes !== 'number' ||
      !Number.isSafeInteger(lock.lockSizeBytes) ||
      lock.lockSizeBytes < 1 ||
      typeof lock.uvVersion !== 'string' ||
      !lock.uvVersion
    )
      throw new Error('Runtime 未返回本次完整的候选原生锁')
    const evidencePath = `runtime-state/operations/${operationId}/evidence.json`
    if (lock.evidencePath !== evidencePath) throw new Error('原生锁与求解证据不一致')
    const evidenceFile = path.join(config.appRoot, evidencePath)
    const info = await fs.lstat(evidenceFile)
    if (!info.isFile() || info.size > 4 * 1024 * 1024) throw new Error('原生锁与求解证据不一致')
    const evidence = JSON.parse(await fs.readFile(evidenceFile, 'utf8'))
    if (
      evidence?.schemaVersion !== 1 ||
      evidence.operationId !== operationId ||
      evidence.outcome !== 'solved' ||
      evidence.lockSha256 !== lock.lockSha256 ||
      evidence.uvVersion !== lock.uvVersion ||
      typeof evidence.generatedAt !== 'string' ||
      !Number.isFinite(Date.parse(evidence.generatedAt))
    )
      throw new Error('原生锁与求解证据不一致')
    signal.throwIfAborted()
    const candidate = checkedRuntimeResult(
      await client.prepareCandidate({ operationId }),
      'candidate.prepare',
      operationId
    )
    const venvDir = `runtime/candidates/${operationId}/venv`
    if (
      candidate.operationId !== operationId ||
      candidate.venvDir !== venvDir ||
      candidate.stagedSourceDir !== stagedSourceDir ||
      candidate.lockSha256 !== lock.lockSha256 ||
      typeof candidate.candidateDigest !== 'string' ||
      !/^sha256:[a-f0-9]{64}$/.test(candidate.candidateDigest) ||
      typeof candidate.verifiedAt !== 'string' ||
      !Number.isFinite(Date.parse(candidate.verifiedAt))
    )
      throw new Error('Runtime 未返回本次热更的完整候选信息')
    signal.throwIfAborted()
    const verified = checkedRuntimeResult(
      await client.verifyCandidate({
        operationId,
        expectedDigest: candidate.candidateDigest,
      }),
      'candidate.verify',
      operationId
    )
    if (
      verified.operationId !== operationId ||
      verified.verified !== true ||
      verified.targetSourceCommit !== commit ||
      verified.stagedSourceDir !== stagedSourceDir ||
      verified.sdkVersion !== solverInput.target.sdkVersion ||
      verified.pythonVersion !== solverInput.target.pythonVersion ||
      verified.platform !== solverInput.target.platform ||
      verified.lockSha256 !== lock.lockSha256 ||
      verified.candidateDigest !== candidate.candidateDigest
    )
      throw new Error('热更候选复核与实际暂存提交不一致')
    const latestEnvironment = checkedRuntimeResult(await client.baselineDigest())
    const latestSource = checkedRuntimeResult(await client.run(['workspace', 'check']))
    const latestHost = await readHostBaseline()
    if (
      latestEnvironment.environmentDigest !== baseline.environmentDigest ||
      latestSource.healthy !== true ||
      latestSource.commit !== baseline.sourceCommit ||
      latestSource.version !== current.version ||
      latestHost.sdkVersion !== baseline.sdkVersion ||
      !Array.isArray(latestHost.plugins) ||
      hotUpdateDigest(latestHost.plugins) !== baseline.installedPluginsDigest
    )
      throw new Error('准备期间当前源码或插件环境已变化，请重新检查更新')
    signal.throwIfAborted()

    prepared = true
    return {
      status: 'prepared',
      prepared: {
        operationId,
        target: solverInput.target,
        baseline: { ...baseline, capturedAt },
        lock: {
          path: lockPath,
          sha256: lock.lockSha256,
          sizeBytes: lock.lockSizeBytes,
          uvVersion: lock.uvVersion,
          preservedVerbatim: true,
          generatedAt: evidence.generatedAt,
        },
        candidate: {
          venvDir,
          stagedSourceDir,
          candidateDigest: candidate.candidateDigest,
          verifiedAt: candidate.verifiedAt,
        },
        commitMessage: typeof staged.commitMessage === 'string' ? staged.commitMessage : undefined,
      },
    }
  } catch (error) {
    preparationFailed = true
    throw error
  } finally {
    signal.removeEventListener('abort', stop)
    let stopped = false
    try {
      await client.stop()
      stopped = true
    } catch (error) {
      const diagnostic = '无法确认 Runtime 已退出，暂时保留热更候选'
      if (!preparationFailed) throw new Error(diagnostic, { cause: error })
      hotUpdateLogger.warn(diagnostic, error)
    }
    if (stopped && attempt && (!prepared || signal.aborted)) {
      try {
        await discardUnverifiedHotUpdate(config.appRoot, attempt)
      } catch (error) {
        if (!preparationFailed) throw error
        hotUpdateLogger.warn('清理未通过验证的热更候选失败', error)
      }
    }
    if (!preparationFailed) signal.throwIfAborted()
  }
}
