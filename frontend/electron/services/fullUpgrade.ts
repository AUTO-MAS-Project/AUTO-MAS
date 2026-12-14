import { randomUUID } from 'node:crypto'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { parse } from 'smol-toml'
import { normalizeAppVersion, readUpgradeRelease } from './appUpdateService'
import { readDrain, taskCounts } from './upgradePreparation'
import type { AppUpdateSettings, UpgradeConfirmation, UpgradeReview } from './appUpdateTypes'
import type { PluginPreviewService } from './pluginPreviewService'
import { UpgradePreview } from './upgradePreview'
import type { BackendService } from './backendService'
import {
  canonicalPackage,
  PluginConflictError,
  upgradeConflictReport,
  type OnlinePluginPreview,
} from './runtime/pluginConflictReport'
import { compareVersions } from './updateVersion'

type Versions = { version: string; initializedVersion?: string }

function blocked(message: string) {
  return new PluginConflictError({
    outcome: 'failed',
    stage: 'preparing',
    message,
    retryable: false,
    conflicts: [],
  })
}

async function readTasks(base: string, signal: AbortSignal) {
  const data = await readDrain(base, signal)
  if (data.active !== false || data.exitReason || data.stoppingAll)
    throw new Error('后端正在退出或已有环境变更，请稍后重试')
  return taskCounts(data)
}

/** 只有主进程持有发行身份、求解材料和用户决定。窗口只回传本轮预览标识与任务策略。 */
export class FullUpgrade {
  private session?: {
    materials: UpgradePreview
    settings: AppUpdateSettings['settings']
    directory: string
    review?: UpgradeReview
  }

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
    const { identity, host } = await readUpgradeRelease(appVersion, settings, signal)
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
    signal.throwIfAborted()
    const directory = await mkdtemp(join(tmpdir(), 'auto-mas-catalog-'))
    const manifest = join(directory, 'version-plugins.json')
    const materials = new UpgradePreview(target, manifest)
    this.session = { materials, settings, directory }
    await writeFile(manifest, host.catalog)
    signal.throwIfAborted()
    const preview = await this.preview.openUpgrade(
      { ...target, materials, pyprojectToml: host.project, uvLock: host.lockfile },
      signal
    )
    return this.present(preview, signal)
  }

  async recalculate(
    operationId: string,
    uninstalls: readonly string[] | undefined,
    signal: AbortSignal
  ) {
    if (!this.session) throw new Error('升级预检已失效，请重新检查')
    this.session.review = undefined
    await this.session.materials.reset()
    signal.throwIfAborted()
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
    const session = this.session
    if (!session?.materials.proof) throw new Error('升级预检已失效，请重新检查')
    const { plugins } = session.materials.proof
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
    const { appVersion, originAppVersion, sdkVersion, pythonVersion } = session.materials.target
    const review = {
      operationId,
      revision: randomUUID(),
      appVersion,
      originAppVersion,
      sdkVersion,
      pythonVersion,
      tasks,
      changes,
    }
    session.review = review
    return { review, conflictPreview: preview }
  }

  // 同步消费本轮确认。迟到的确认不会清空新预检，也没有第二次取计划的窗口。
  confirm(input: UpgradeConfirmation) {
    const session = this.session
    const review = session?.review
    const proof = session?.materials.proof
    if (
      !review ||
      !proof ||
      input?.operationId !== review.operationId ||
      input.revision !== review.revision ||
      !['wait', 'stop'].includes(input.policy)
    )
      throw new Error('升级确认已失效，请重新预检')
    const {
      materials: { target },
      settings,
    } = session
    const base = this.backendUrl()
    session.review = undefined
    return {
      target,
      settings,
      base,
      proof,
      backend: this.backend(),
      review,
      decision: {
        confirmedAt: new Date().toISOString(),
        confirmedUninstalls: proof.uninstalls,
        inFlightTaskPolicy: input.policy,
      },
      checkBackend: async (signal: AbortSignal) => {
        const tasks = await readTasks(base, signal)
        if (
          this.origin(target.appVersion) !== target.originAppVersion ||
          tasks.instanceId !== review.tasks.instanceId ||
          (input.policy === 'stop' && !isDeepStrictEqual(tasks, review.tasks))
        )
          throw new Error('当前应用、后端或在途任务已变化，请重新预检')
      },
    }
  }

  async cancel() {
    const session = this.session
    this.session = undefined
    await this.preview.cancel()
    if (session)
      await Promise.all([
        session.materials.cancel(),
        rm(session.directory, { recursive: true, force: true }),
      ])
  }
}
