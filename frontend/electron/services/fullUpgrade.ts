import { randomUUID } from 'node:crypto'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { parse } from 'smol-toml'
import {
  normalizeAppVersion,
  projectVersion,
  readUpdateTargetDependencies,
  releaseIdentity,
} from './appUpdateRelease'
import type {
  AppUpdateSettings,
  UpgradeConfirmation,
  UpgradeReview,
  UpgradeTasks,
} from './appUpdateTypes'
import type { PluginPreviewService } from './pluginPreviewService'
import type { BackendService } from './backendService'
import {
  canonicalPackage,
  PluginConflictError,
  upgradeConflictReport,
  type OnlinePluginPreview,
} from './runtime/pluginConflictReport'
import { compareVersions } from './updateVersion'

type Versions = { version: string; initializedVersion?: string }
type Release = Pick<
  UpgradeReview,
  'appVersion' | 'originAppVersion' | 'sdkVersion' | 'pythonVersion'
> & {
  targetSourceCommit: string
  archiveSha256: string
}

function blocked(message: string) {
  return new PluginConflictError({
    outcome: 'failed',
    stage: 'preparing',
    message,
    retryable: false,
    conflicts: [],
  })
}

export async function readDrain(base: string, signal?: AbortSignal) {
  const res = await fetch(new URL('/api/core/change-drain', base), {
    redirect: 'error',
    signal: signal
      ? AbortSignal.any([signal, AbortSignal.timeout(10000)])
      : AbortSignal.timeout(10000),
  })
  if (!res.ok) throw new Error('无法读取在途任务，请重试')
  return res.json()
}

export function taskCounts(data: UpgradeTasks): UpgradeTasks {
  const {
    instanceId,
    creatingCount,
    runningCount,
    finishingCount,
    activeTriggerCount,
    activeCommunitySignCount,
  } = data
  const counts = {
    creatingCount,
    runningCount,
    finishingCount,
    activeTriggerCount,
    activeCommunitySignCount,
  }
  if (!Object.values(counts).every(n => Number.isSafeInteger(n) && n >= 0))
    throw new Error('在途任务状态不完整')
  if (typeof instanceId !== 'string' || !instanceId) throw new Error('后端没有返回实例标识')
  return { instanceId, ...counts }
}

async function readTasks(base: string, signal: AbortSignal) {
  const data = await readDrain(base, signal)
  if (data.active !== false || data.exitReason || data.stoppingAll)
    throw new Error('后端正在退出或已有环境变更，请稍后重试')
  return taskCounts(data)
}

/** 只有主进程持有发行身份、求解材料和用户决定。窗口只回传本轮预览标识与任务策略。 */
export class FullUpgrade {
  private target?: Release
  private directory?: string
  private review?: UpgradeReview
  private confirming = false
  private decision?: {
    confirmedAt: string
    confirmedUninstalls: readonly string[]
    inFlightTaskPolicy: UpgradeConfirmation['policy']
  }
  private uninstalls: readonly string[] = []

  constructor(
    private preview: PluginPreviewService,
    private backendUrl: () => string,
    private versions: () => Versions,
    private backend: () => Pick<
      BackendService,
      'requestHandoffControl' | 'reserveUpgradeShutdown' | 'startBackend' | 'getRuntimeApiEndpoints'
    >,
    readonly quitAfterHandoff: () => Promise<void>
  ) {}

  private origin(version: string) {
    const current = this.versions()
    const origin = normalizeAppVersion(current.version)
    if (compareVersions(version, origin) <= 0) throw blocked('目标版本必须高于当前版本')
    if (!current.initializedVersion || normalizeAppVersion(current.initializedVersion) !== origin)
      throw blocked('当前版本尚未成功初始化，请先完成启动修复')
    return origin
  }

  async open(version: string, settings: AppUpdateSettings['settings'], signal: AbortSignal) {
    const appVersion = normalizeAppVersion(version)
    const originAppVersion = this.origin(appVersion)
    const identity = await releaseIdentity(appVersion, settings, signal)
    const host = await readUpdateTargetDependencies(
      identity.targetSourceCommit,
      projectVersion(appVersion),
      settings,
      signal,
      true
    )
    const core = parse(host.core ?? '').project as { name?: string; version?: string } | undefined
    if (
      !core?.name ||
      canonicalPackage(core.name) !== 'auto-mas-core' ||
      !core.version ||
      !host.catalog
    )
      throw new Error('目标版本缺少 Core 声明或插件发行表')
    const target = {
      appVersion,
      originAppVersion,
      ...identity,
      sdkVersion: core.version,
      pythonVersion: host.python_version,
    }
    this.target = target
    signal.throwIfAborted()
    this.directory = await mkdtemp(join(tmpdir(), 'auto-mas-catalog-'))
    const manifest = join(this.directory, 'version-plugins.json')
    await writeFile(manifest, host.catalog)
    signal.throwIfAborted()
    const preview = await this.preview.openFullUpgrade(
      { ...target, manifest, pyprojectToml: host.project, uvLock: host.lockfile },
      signal
    )
    return this.present(preview, signal)
  }

  async recalculate(
    operationId: string,
    uninstalls: readonly string[] | undefined,
    signal: AbortSignal
  ) {
    if (this.decision || this.confirming) throw new Error('升级方案已经确认')
    this.review = undefined
    const preview = await this.preview.solve(operationId, uninstalls, signal)
    return this.present(preview, signal)
  }

  private async present(preview: OnlinePluginPreview, signal: AbortSignal) {
    signal.throwIfAborted()
    if ('availability' in preview)
      throw blocked('当前 Runtime 不支持整包联合预检，请使用配套安装包')
    if (!('changes' in preview))
      throw new PluginConflictError(preview.report ?? upgradeConflictReport(null), preview)
    const {
      operationId,
      changes: { resolved, uninstalls },
    } = preview
    const { plugins } = this.preview.retainedUpgrade(operationId)
    const changes: UpgradeReview['changes'] = []
    const packages = new Map(resolved.map(w => [canonicalPackage(w.packageName), w.version]))
    for (const item of plugins) {
      const remove = uninstalls.includes(item.pluginName)
      const version = remove ? null : packages.get(canonicalPackage(item.packageName))
      if (version === undefined) continue
      const { packageName, displayName, installedVersion, affectedData } = item
      changes.push({ packageName, displayName, installedVersion, version, affectedData })
    }
    const tasks = await readTasks(this.backendUrl(), signal)
    signal.throwIfAborted()
    const { appVersion, originAppVersion, sdkVersion, pythonVersion } = this.target!
    this.uninstalls = uninstalls
    this.review = {
      operationId,
      revision: randomUUID(),
      appVersion,
      originAppVersion,
      sdkVersion,
      pythonVersion,
      tasks,
      changes,
    }
    return { review: this.review, conflictPreview: preview }
  }

  checkConfirmation(input: UpgradeConfirmation) {
    const review = this.review
    if (
      !review ||
      this.confirming ||
      this.decision ||
      input?.operationId !== review.operationId ||
      input.revision !== review.revision ||
      !['wait', 'stop'].includes(input.policy)
    )
      throw new Error('升级确认已失效，请重新预检')
    return review
  }

  async confirm(input: UpgradeConfirmation, signal: AbortSignal = new AbortController().signal) {
    const review = this.checkConfirmation(input)
    this.confirming = true
    try {
      const proof = this.preview.retainedUpgrade(review.operationId)
      await proof.verify(signal)
      const tasks = await readTasks(this.backendUrl(), signal)
      signal.throwIfAborted()
      if (
        this.review !== review ||
        this.origin(review.appVersion) !== review.originAppVersion ||
        tasks.instanceId !== review.tasks.instanceId ||
        (input.policy === 'stop' && !isDeepStrictEqual(tasks, review.tasks))
      )
        throw new Error('当前应用、后端或在途任务已变化，请重新预检')
      this.decision = {
        confirmedAt: new Date().toISOString(),
        confirmedUninstalls: this.uninstalls,
        inFlightTaskPolicy: input.policy,
      }
      this.review = { ...review, tasks, policy: input.policy }
      return this.review
    } finally {
      this.confirming = false
    }
  }

  confirmed() {
    if (!this.target || !this.review || !this.decision) throw new Error('没有可执行的升级确认')
    return {
      target: this.target,
      review: this.review,
      decision: this.decision,
      proof: this.preview.retainedUpgrade(this.review.operationId),
      backend: this.backend(),
      base: this.backendUrl(),
    }
  }

  async cancel() {
    this.review = undefined
    this.decision = undefined
    this.target = undefined
    const directory = this.directory
    this.directory = undefined
    await this.preview.cancel()
    if (directory) await rm(directory, { recursive: true, force: true })
  }
}
