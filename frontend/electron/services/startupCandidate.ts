import { lstat } from 'node:fs/promises'
import { lstatSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { randomUUID } from 'node:crypto'
import { join } from 'node:path'
import {
  HEX64_PATTERN,
  OperationFailure,
  OperationHandoff,
  SHA256_DIGEST_PATTERN,
} from './operationHandoffService'
import { type RuntimeClient, type RuntimeRunResult } from './runtime/client'
import { type RuntimeLaunchConfig } from './runtime/launchConfig'
import { type StartupInstalledPreset } from './startupInstalledPreset'
import { resolveSolverPython } from './runtime/solverInputPreview'
import { canonicalPackage, type ConflictPlugin } from './runtime/pluginConflictReport'

import {
  ensureInstallerIdle,
  startupHandoffFailure,
  type StartupHandoffRuntime,
  type CheckpointSession,
  ownedOperationDirectory,
} from './startupCheckpoint'
export function writeInstalledPreset(
  directory: string,
  preset: StartupInstalledPreset,
  names: Iterable<string> = preset.files.keys()
) {
  for (const name of names) {
    const dest = join(directory, name)
    const temporary = dest + '.' + randomUUID() + '.tmp'
    try {
      writeFileSync(temporary, preset.files.get(name)!, { flag: 'wx', flush: true })
      renameSync(temporary, dest)
    } finally {
      rmSync(temporary, { force: true })
    }
  }
}

export async function pathExists(path: string) {
  try {
    await lstat(path)
    return true
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false
    throw error
  }
}

export type InstalledStartupRuntime = StartupHandoffRuntime &
  Pick<RuntimeClient, 'run' | 'prepareCandidate' | 'verifyCandidate'>

export function runtimeStartupFailure(result: RuntimeRunResult) {
  return new OperationFailure(
    result.code,
    result.result.stage,
    !result.protocolErrors.length && result.result.retryable,
    result.result.message
  )
}

export async function stageInstalledSource(
  runtime: Pick<RuntimeClient, 'run'>,
  preset: StartupInstalledPreset,
  operationId: string
) {
  const stagedSourceDir = `runtime/candidates/${operationId}/repo`
  const staged = await runtime.run([
    'workspace',
    'stage',
    '--version',
    preset.appVersion,
    '--release-commit',
    preset.sourceCommit,
    '--operation-id',
    operationId,
  ])
  if (!staged.success || staged.protocolErrors.length) throw runtimeStartupFailure(staged)
  if (
    staged.hello.operationId !== operationId ||
    staged.result.operationId !== operationId ||
    staged.result.details.stagedSourceDir !== stagedSourceDir ||
    staged.result.details.commit !== preset.sourceCommit ||
    staged.result.details.version !== preset.appVersion
  )
    throw startupHandoffFailure('STARTUP_PRESET_SOURCE_MISMATCH', '暂存源码与安装收据不一致。')
  return stagedSourceDir
}

export async function prepareInstalledCandidate(
  runtime: InstalledStartupRuntime,
  config: RuntimeLaunchConfig,
  preset: StartupInstalledPreset,
  handoff: OperationHandoff,
  session: CheckpointSession,
  signal: AbortSignal,
  assertHeld: () => void
) {
  const { operationId } = preset
  const source = resolveSolverPython(config)
  const checkWorkspace = () => runtime.run(['workspace', 'check'])
  const matchesTarget = (workspace: RuntimeRunResult) =>
    workspace.success &&
    !workspace.protocolErrors.length &&
    workspace.result.details.healthy === true &&
    workspace.result.details.version === preset.appVersion &&
    workspace.result.details.commit === preset.sourceCommit

  let workspace: RuntimeRunResult | undefined
  if (await pathExists(source.repoRoot)) {
    workspace = await checkWorkspace()
    if (!matchesTarget(workspace)) {
      const previousCommit =
        typeof workspace.result.details.commit === 'string' &&
        /^[a-f0-9]{40}$/i.test(workspace.result.details.commit)
          ? workspace.result.details.commit
          : undefined
      if (!previousCommit)
        throw startupHandoffFailure(
          'STARTUP_PRESET_SOURCE_MISMATCH',
          '无法确认已存在源码目录的提交，请重新安装后重试。'
        )
      session.update({ baseline: { sourceCommit: previousCommit } })
      await stageInstalledSource(runtime, preset, operationId)
      signal.throwIfAborted()
      await ensureInstallerIdle(config.appRoot)
      assertHeld()
      await handoff.seedFirstRunSource(preset.sourceCommit)
      workspace = undefined
    }
  } else {
    await stageInstalledSource(runtime, preset, operationId)
    signal.throwIfAborted()
    await ensureInstallerIdle(config.appRoot)
    assertHeld()
    await handoff.seedFirstRunSource(preset.sourceCommit)
  }
  workspace ??= await checkWorkspace()
  if (!matchesTarget(workspace))
    throw startupHandoffFailure(
      'STARTUP_PRESET_SOURCE_MISMATCH',
      '实际源码与预置发行清单指定的版本或提交不一致。'
    )
  signal.throwIfAborted()
  const environment = await runtime.run(['environment', 'ensure'])
  if (!environment.success || environment.protocolErrors.length)
    throw runtimeStartupFailure(environment)
  signal.throwIfAborted()
  assertHeld()
}

type CandidateTarget = Pick<
  StartupInstalledPreset,
  'sourceCommit' | 'sdkVersion' | 'platform' | 'pythonVersion'
>

export async function verifyStartupCandidate(
  runtime: InstalledStartupRuntime,
  preset: CandidateTarget,
  operationId: string,
  lockSha256: string,
  signal: AbortSignal,
  stagedSourceDir = ''
) {
  const venvDir = `runtime/candidates/${operationId}/venv`
  const prepared = await runtime.prepareCandidate({ operationId })
  if (!prepared.success || prepared.protocolErrors.length) throw runtimeStartupFailure(prepared)
  const details = prepared.result.details
  if (
    prepared.result.operationId !== operationId ||
    prepared.hello.operationId !== operationId ||
    details.operationId !== operationId ||
    details.venvDir !== venvDir ||
    typeof details.candidateDigest !== 'string'
  )
    throw startupHandoffFailure(
      'STARTUP_PRESET_CANDIDATE_INVALID',
      'Runtime 返回的候选环境身份不匹配。'
    )

  return verifyCandidateReceipt(
    runtime,
    preset,
    operationId,
    lockSha256,
    signal,
    stagedSourceDir,
    details.candidateDigest,
    'STARTUP_PRESET_CANDIDATE_INVALID'
  )
}

/** 热更和整包复用必须核对同一份已确认的源码、候选与原生锁，不能重建后冒充原方案。 */
export async function verifyConfirmedCandidate(
  runtime: Pick<RuntimeClient, 'verifyCandidate'>,
  session: CheckpointSession,
  target: CandidateTarget,
  signal: AbortSignal
) {
  const { operationId, manifest } = session
  const code =
    manifest.kind === 'same_sdk_hot_update'
      ? 'STARTUP_HOTUPDATE_CANDIDATE_INVALID'
      : 'STARTUP_PRESET_CANDIDATE_INVALID'
  const candidate = manifest.candidate as Record<string, unknown> | undefined
  const lock = manifest.lock as Record<string, unknown> | undefined
  const decisions = manifest.userDecisions as { confirmedAt?: string } | undefined
  if (
    !Number.isFinite(Date.parse(decisions?.confirmedAt ?? '')) ||
    lock?.path !== `runtime-state/operations/${operationId}/native.uv.lock` ||
    lock.preservedVerbatim !== true ||
    typeof lock.sha256 !== 'string' ||
    !HEX64_PATTERN.test(lock.sha256) ||
    candidate?.venvDir !== `runtime/candidates/${operationId}/venv` ||
    candidate.stagedSourceDir !== `runtime/candidates/${operationId}/repo` ||
    typeof candidate.candidateDigest !== 'string'
  )
    throw startupHandoffFailure(code, '确认记录、候选或原生锁不完整。')
  const stagedSourceDir = candidate.stagedSourceDir
  const verified = await verifyCandidateReceipt(
    runtime,
    target,
    operationId,
    lock.sha256,
    signal,
    stagedSourceDir,
    candidate.candidateDigest,
    code
  )
  return { candidate: verified, lockSha256: lock.sha256, stagedSourceDir }
}

async function verifyCandidateReceipt(
  runtime: Pick<RuntimeClient, 'verifyCandidate'>,
  preset: CandidateTarget,
  operationId: string,
  lockSha256: string,
  signal: AbortSignal,
  stagedSourceDir: string,
  candidateDigest: string,
  invalidCode: string
) {
  const venvDir = `runtime/candidates/${operationId}/venv`
  if (!SHA256_DIGEST_PATTERN.test(candidateDigest))
    throw startupHandoffFailure(invalidCode, '候选环境摘要无效。')
  signal.throwIfAborted()
  const verified = await runtime.verifyCandidate({ operationId, expectedDigest: candidateDigest })
  if (!verified.success || verified.exitCode !== 0 || verified.protocolErrors.length)
    throw runtimeStartupFailure(verified)
  const receipt = verified.result.details
  if (
    verified.hello.operationId !== operationId ||
    verified.result.operationId !== operationId ||
    receipt.operationId !== operationId ||
    receipt.verified !== true ||
    receipt.candidateDigest !== candidateDigest ||
    receipt.lockSha256 !== lockSha256 ||
    receipt.targetSourceCommit !== preset.sourceCommit ||
    receipt.stagedSourceDir !== stagedSourceDir ||
    receipt.platform !== preset.platform ||
    receipt.pythonVersion !== preset.pythonVersion ||
    receipt.sdkVersion !== preset.sdkVersion ||
    !Array.isArray(receipt.wheels)
  )
    throw startupHandoffFailure(invalidCode, '候选环境与已确认的锁或目标版本不一致。')
  return { venvDir, candidateDigest, wheels: receipt.wheels as unknown[] }
}

export function selectedPluginWheels(
  wheels: readonly unknown[],
  plugins: readonly Pick<ConflictPlugin, 'packageName' | 'pluginName'>[]
) {
  const names = new Map<string, string>()
  for (const plugin of plugins) names.set(canonicalPackage(plugin.packageName), plugin.pluginName)
  return wheels.flatMap(wheel => {
    const row = wheel as { package?: string; version?: string } | null
    if (
      typeof row?.package !== 'string' ||
      !row.package ||
      typeof row.version !== 'string' ||
      !row.version
    )
      throw startupHandoffFailure(
        'STARTUP_PRESET_CANDIDATE_INVALID',
        '候选环境的包版本信息不完整。'
      )
    const packageName = canonicalPackage(row.package)
    const pluginName = names.get(packageName)
    return pluginName ? [{ packageName, pluginName, version: row.version }] : []
  })
}

export function selectedUninstalls(record?: Record<string, unknown>): string[] {
  const decisions = record?.userDecisions as { confirmedUninstalls?: unknown } | undefined
  const names = decisions?.confirmedUninstalls ?? []
  if (!Array.isArray(names) || !names.every(name => typeof name === 'string' && name.length > 0))
    throw startupHandoffFailure('STARTUP_HANDOFF_RECORD_INVALID', '卸载确认记录无效。')
  return names
}

export function reviewPluginChanges(
  plugins: readonly ConflictPlugin[],
  selected: { packageName: string; version: string }[],
  uninstalls: string[]
) {
  const versions = new Map(selected.map(item => [item.packageName, item.version]))
  const changes: string[] = []
  for (const plugin of plugins) {
    const version = versions.get(canonicalPackage(plugin.packageName))
    const remove = uninstalls.includes(plugin.pluginName)
    if (!!version === remove)
      throw startupHandoffFailure(
        'STARTUP_PRESET_CANDIDATE_INVALID',
        '候选与保留或卸载的插件不一致。'
      )
    if (version === plugin.installedVersion && !remove) continue
    const data = plugin.affectedData
    changes.push(
      `${plugin.displayName || plugin.pluginName}  ${plugin.installedVersion ?? '未安装'} → ${version ?? '卸载'}` +
        (data ? `（脚本 ${data.scripts}，计划 ${data.plans}，游戏 ${data.games}）` : '')
    )
  }
  return changes
}

export async function confirmStartupChanges(version: string, changes: string[]) {
  const { dialog, app } = await import('electron')
  await app.whenReady()
  const { response } = await dialog.showMessageBox({
    type: 'question',
    title: 'AUTO-MAS',
    message: `确认应用 ${version} 的插件方案？`,
    detail: [...changes, '应用前将备份配置、数据和历史记录。'].join('\n'),
    buttons: ['确认并应用', '取消'],
    defaultId: 1,
    cancelId: 1,
    noLink: true,
  })
  return response === 0
}

export function handoffQuerySource(
  config: RuntimeLaunchConfig,
  operationId: string,
  receipt: { venvDir?: unknown; sourceDir?: unknown }
) {
  const { venvDir, sourceDir } = receipt
  const operation = `runtime/candidates/${operationId}`
  if (
    (venvDir !== 'runtime/environment/venv' && venvDir !== operation + '/venv') ||
    (sourceDir !== 'repo' && sourceDir !== operation + '/repo')
  )
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_QUERY_SOURCE_INVALID',
      'Runtime 未确认撤包查询所用的源码和环境。'
    )
  const venv = join(config.appRoot, venvDir)
  return {
    ...resolveSolverPython(config),
    repoRoot: join(config.appRoot, sourceDir),
    python:
      process.platform === 'win32'
        ? join(venv, 'Scripts', 'python.exe')
        : join(venv, 'bin', 'python'),
  }
}

// 早期记录没有单独保存插件名单，T06 的 requirements 只包含本轮保留和新增的插件。
function readBoundRequirements(appRoot: string, manifest: Record<string, unknown>) {
  const id = manifest.operationId as string
  const file = join(ownedOperationDirectory(appRoot, id), 'solver-input.json')
  const info = lstatSync(file)
  if (!info.isFile() || info.size > 4 * 1024 * 1024) return
  const input = JSON.parse(readFileSync(file, 'utf8'))
  if (
    input?.schemaVersion !== 1 ||
    input.operationId !== id ||
    !Array.isArray(input.requirements) ||
    input.target?.targetSourceCommit !==
      (manifest.target as Record<string, unknown>).targetSourceCommit
  )
    return
  return input.requirements.map((item: unknown) =>
    typeof item === 'string' ? /^[a-z0-9._-]+(?=[<>=!~]|$)/i.exec(item)?.[0] : undefined
  )
}

export function boundPluginReleases(
  appRoot: string,
  manifest: Record<string, unknown>,
  releases: unknown[],
  preset?: StartupInstalledPreset
) {
  const candidate = manifest.candidate as { pluginPackages?: unknown }
  const packages =
    candidate.pluginPackages ??
    (manifest.kind === 'first_run'
      ? preset?.requestedInstalls.map(item => item.packageName)
      : readBoundRequirements(appRoot, manifest))
  if (!Array.isArray(packages) || !packages.every(name => typeof name === 'string' && name.trim()))
    throw startupHandoffFailure(
      'STARTUP_HANDOFF_CANDIDATE_UNCONFIRMED',
      '无法核对换入前的插件名单。'
    )
  const names = new Set(packages.map(canonicalPackage))
  const selected = selectedPluginWheels(
    releases,
    [...names].map(packageName => ({ packageName, pluginName: packageName }))
  )
  for (const item of selected) {
    if (!names.delete(item.packageName))
      throw startupHandoffFailure(
        'STARTUP_HANDOFF_CANDIDATE_UNCONFIRMED',
        '候选锁中的插件版本不唯一。'
      )
  }
  if (names.size)
    throw startupHandoffFailure('STARTUP_HANDOFF_CANDIDATE_UNCONFIRMED', '候选锁缺少已绑定的插件。')
  return selected
}
