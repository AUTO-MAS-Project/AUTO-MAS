import * as fs from 'node:fs/promises'
import * as path from 'node:path'
import { createHash, randomUUID } from 'node:crypto'
import { session } from 'electron'
import AdmZip from 'adm-zip'
import { parse } from 'smol-toml'
import type {
  AppUpdateCheck,
  AppUpdateSettings,
  AppUpdateSnapshot,
  AppUpdateEvent,
  UpgradeConfirmation,
  UpgradePreparationState,
  UpgradeTasks,
} from './appUpdateTypes'
import type { CoreUpgradePrecheckOut } from './backendDownloadService'
import { compareVersions } from './updateVersion'
import {
  backendRequest,
  downloadAndCopy,
  DownloadWriterUnconfirmed,
} from './backendDownloadService'
import type { BackendService } from './backendService'
import { UpdateMaterial } from './updateStaging'
import { PluginConflictError, upgradeConflictReport } from './runtime/pluginConflictReport'
import type { OnlinePluginPreview } from './runtime/pluginConflictReport'
import type { PluginPreviewService, UpgradePreviewTarget } from './pluginPreviewService'
import { getLogger } from './logger'
import { startInstaller } from './upgradeArtifacts'
import type { FullUpgrade } from './fullUpgrade'
import { UpgradePreparation, RecoveryUnconfirmed } from './upgradePreparation'

type ChangelogData = Record<string, Record<string, string[]>>

const SWITCH_SOURCE = Symbol('switch-source')

const VERSION = /^v?\d+\.\d+\.\d+(?:-beta\.\d+)?$/
export function normalizeAppVersion(value: string): string {
  // 校验正式或 beta 应用版本号，并统一补齐 v 前缀用于发行资源定位。
  if (!VERSION.test(value)) throw new Error('无效的应用版本号')
  return value.startsWith('v') ? value : `v${value}`
}
export function parseUpdateNotes(value: unknown, current: string): ChangelogData {
  // 读取公告首行的结构化更新日志，只保留高于当前版本且内容有效的条目，并按版本倒序返回。
  if (typeof value !== 'string') return {}
  try {
    const parsed: unknown = JSON.parse(
      value.split(/\r?\n/)[0].replace(/^<!--\s*(.*?)\s*-->$/, '$1')
    )
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    return Object.fromEntries(
      Object.entries(parsed)
        .filter(
          ([version, section]) =>
            /* 筛选合法版本及分类文本列表，排除当前版本以前和结构异常的公告条目。 */ VERSION.test(
              version
            ) &&
            compareVersions(version, current) > 0 &&
            section &&
            typeof section === 'object' &&
            !Array.isArray(section) &&
            Object.values(section).every(
              notes =>
                /* 确认某个公告分类是仅包含文本的列表。 */ Array.isArray(notes) &&
                notes.every(
                  note =>
                    /* 确认公告单条内容为文本，避免无效结构进入界面。 */ typeof note === 'string'
                )
            )
        )
        .sort(([left], [right]) =>
          /* 按版本从新到旧排列筛选后的公告段落。 */ compareVersions(right, left)
        )
    )
  } catch {
    return {}
  }
}

const projectVersion = (version: string) =>
  normalizeAppVersion(version)
    .slice(1)
    .replace(/-beta\.(\d+)$/, 'b$1')
const archiveName = (version: string) => `AUTO-MAS-Setup-${version}-x64.zip`

async function releaseSession(settings: Pick<AppUpdateSettings['settings'], 'ProxyAddress'>) {
  const network = session.fromPartition(`app-update:${randomUUID()}`)
  if (settings.ProxyAddress) await network.setProxy({ proxyRules: settings.ProxyAddress })
  return network
}

async function queryRelease(
  input: AppUpdateSettings,
  purpose: 'check' | 'download'
): Promise<Record<string, unknown>> {
  // 按当前更新来源、渠道和凭据查询发行服务，校验响应并返回发行数据。
  const url = new URL('https://mirrorchyan.com/api/resources/AUTO_MAS/latest')
  const settings = input.settings
  for (const [key, value] of Object.entries({
    user_agent: 'AutoMasGui',
    os: 'win',
    arch: 'x64',
    current_version: input.currentVersion,
    channel: settings.Channel ?? 'stable',
  }))
    url.searchParams.set(key, value)
  if (purpose === 'download' && settings.Source === 'MirrorChyan' && settings.MirrorChyanCDK) {
    url.searchParams.set('cdk', settings.MirrorChyanCDK)
  }
  const network = await releaseSession(settings)
  const response = await network.fetch(url.toString(), { signal: AbortSignal.timeout(15_000) })
  const payload = (await response.json()) as {
    code?: unknown
    data?: Record<string, unknown>
    msg?: unknown
  }
  if (!response.ok || payload.code !== 0 || !payload.data)
    throw new Error(`查询应用发行版本失败 (${response.status}, ${String(payload.code)})`)
  return payload.data
}

let checkCache: { key: string; response: AppUpdateCheck; checkedAt: number } | null = null

export async function checkAppUpdate(input: AppUpdateSettings): Promise<AppUpdateCheck> {
  // 复用相同设置下的短期检查缓存，或查询发行版本、比较新旧并整理可用版本与公告。
  const key = createHash('sha256')
    .update(JSON.stringify([input.currentVersion, input.settings]))
    .digest('hex')
  if (!input.forceCheck && checkCache?.key === key && Date.now() - checkCache.checkedAt < 3_600_000)
    return structuredClone(checkCache.response)
  const data = await queryRelease(input, 'check')
  if (typeof data.version_name !== 'string') throw new Error('发行版本信息不完整')
  const latest = normalizeAppVersion(data.version_name)
  const available = compareVersions(latest, input.currentVersion) > 0
  const response = {
    code: 200,
    message: '',
    if_need_update: available,
    latest_version: available ? latest : input.currentVersion,
    update_info: available ? parseUpdateNotes(data.release_note, input.currentVersion) : {},
  }
  checkCache = { key, response, checkedAt: Date.now() }
  return structuredClone(response)
}

export async function precheckAppVersion(
  baseUrl: string,
  version: string,
  commit?: string,
  signal?: AbortSignal,
  preview?: {
    originVersion: string
    solve: (target: UpgradePreviewTarget, signal?: AbortSignal) => Promise<OnlinePluginPreview>
  }
): Promise<void> {
  // 读取目标版本依赖并执行兼容性预检；取消信号贯通网络请求和后端解析进程。
  signal?.throwIfAborted()
  const revision = commit && /^[a-f0-9]{40}$/i.test(commit) ? commit : normalizeAppVersion(version)
  const expectedCoreVersion = projectVersion(version)
  try {
    await checkTargetDependencies(baseUrl, version, revision, expectedCoreVersion, signal, preview)
  } catch (error) {
    signal?.throwIfAborted()
    if (error instanceof PluginConflictError) throw error
    throw new PluginConflictError(
      upgradeConflictReport(null, error instanceof Error ? error.message : undefined)
    )
  }
}

async function checkTargetDependencies(
  baseUrl: string,
  version: string,
  revision: string,
  expectedCoreVersion: string,
  signal?: AbortSignal,
  preview?: Parameters<typeof precheckAppVersion>[4]
): Promise<void> {
  const settings = await backendRequest<{
    data: { Update: { ProxyAddress?: string | null; Source?: string | null } }
  }>(baseUrl, '/api/setting/get', {}, signal)
  const target = await readUpdateTargetDependencies(
    revision,
    expectedCoreVersion,
    settings.data.Update,
    signal
  )
  if (preview) {
    const originAppVersion = normalizeAppVersion(preview.originVersion)
    const result = await preview.solve(
      {
        appVersion: normalizeAppVersion(version),
        originAppVersion,
        sdkVersion: expectedCoreVersion,
        pythonVersion: target.python_version,
        pyprojectToml: target.project,
        uvLock: target.lockfile,
      },
      signal
    )
    if (!('availability' in result)) {
      if ('report' in result && result.report) throw new PluginConflictError(result.report, result)
      return
    }
  }
  const result = await backendRequest<CoreUpgradePrecheckOut>(
    baseUrl,
    '/api/update/precheck',
    { version, ...target },
    signal
  )
  if (result.compatible !== true)
    throw new PluginConflictError(
      upgradeConflictReport(result.compatible, result.message, result.conflicts)
    )
}

export async function readUpdateTargetDependencies(
  revision: string,
  expectedAppVersion: string,
  settings: { ProxyAddress?: string | null; Source?: string | null },
  signal?: AbortSignal,
  includeRelease = false
) {
  if (!/^[a-f0-9]{40}$/i.test(revision)) revision = normalizeAppVersion(revision)
  const network = session.fromPartition(`app-update-precheck:${randomUUID()}`)
  if (settings.ProxyAddress) await network.setProxy({ proxyRules: settings.ProxyAddress })
  const sources = [
    `https://cnb.cool/AUTO-MAS-Project/AUTO-MAS/-/git/raw/${revision}/`,
    `https://raw.githubusercontent.com/AUTO-MAS-Project/AUTO-MAS/${revision}/`,
  ]
  if (settings.Source === 'GitHub') sources.reverse()
  let lastError: unknown
  for (const url of sources) {
    try {
      signal?.throwIfAborted()
      const timeout = AbortSignal.timeout(20_000)
      const files = ['pyproject.toml', 'uv.lock', '.python-version']
      if (includeRelease)
        files.push('plugins/auto_mas_core/pyproject.toml', 'res/version-plugins.json')
      const responses = await Promise.all(
        files.map(file =>
          network.fetch(`${url}${file}`, {
            signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
          })
        )
      )
      for (const response of responses)
        if (!response.ok) throw new Error(`读取目标版本依赖失败 (${response.status})`)
      const [projectText, lockfile, pythonText, core, catalog] = await Promise.all(
        responses.map(response => response.text())
      )
      const document = parse(projectText)
      const project = document.project as { dependencies?: unknown; version?: unknown } | undefined
      if (
        !project ||
        project.version !== expectedAppVersion ||
        !Array.isArray(project.dependencies) ||
        !project.dependencies.length ||
        !project.dependencies.every(
          item =>
            /* 校验目标项目依赖列表的每个条目都是可交给后端解析的字符串。 */ typeof item ===
            'string'
        )
      )
        throw new Error('目标版本依赖声明无效')
      const python_version = pythonText.trim()
      if (!/^\d+\.\d+\.\d+$/.test(python_version)) throw new Error('目标 Python 版本声明无效')
      parse(lockfile)
      signal?.throwIfAborted()
      return {
        project: projectText,
        lockfile,
        python_version,
        ...(includeRelease ? { core, catalog } : {}),
      }
    } catch (error) {
      signal?.throwIfAborted()
      lastError = error
    }
  }
  signal?.throwIfAborted()
  throw lastError ?? new Error('无法读取目标版本依赖')
}

export async function readUpgradeRelease(
  version: string,
  settings: AppUpdateSettings['settings'],
  signal: AbortSignal
) {
  const net = await releaseSession(settings)
  const get = async (path: string) => {
    const res = await net.fetch('https://api.github.com/repos/AUTO-MAS-Project/AUTO-MAS/' + path, {
      signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]),
    })
    if (!res.ok) throw new Error(`未取得目标发行信息 (${res.status})`)
    return res.json()
  }
  const [commit, release] = await Promise.all([
    get('commits/' + version),
    get('releases/tags/' + version),
  ])
  const name = archiveName(version)
  const asset = release.assets?.find((item: { name: string }) => item.name === name)
  if (
    release.tag_name !== version ||
    !/^[a-f0-9]{40}$/.test(commit.sha) ||
    !/^sha256:[a-f0-9]{64}$/.test(asset?.digest)
  )
    throw new Error('发行提交或安装包摘要不完整，请重新检查更新')
  const targetSourceCommit: string = commit.sha
  const archiveSha256: string = asset.digest
  const host = await readUpdateTargetDependencies(
    targetSourceCommit,
    projectVersion(version),
    settings,
    signal,
    true
  )
  return { identity: { targetSourceCommit, archiveSha256 }, host }
}

const initial = (): AppUpdateSnapshot => /* 创建独立的空更新快照，作为更新服务初始状态。 */ ({
  status: 'idle',
  version: null,
  source: null,
  downloaded_size: 0,
  file_size: 0,
  speed: 0,
  file: null,
  message: null,
})
export class AppUpdateService {
  snapshot = initial()
  private abort: AbortController | null = null
  private downloadAbort: AbortController | null = null
  private running: Promise<void> | null = null
  private downloader: 'builtin' | 'fluxdown' | undefined
  private material: UpdateMaterial | null = null
  private installing = false
  private installation: Promise<void> | null = null
  private closing = false
  private originVersion?: string
  private request?: AppUpdateSettings
  private preparation?: UpgradePreparation
  constructor(
    private root: string,
    private backendUrl: () => string,
    private publish: (event: AppUpdateEvent) => void,
    private readonly upgradePreview?: Pick<
      PluginPreviewService,
      'openUpgrade' | 'solve' | 'cancel'
    >,
    private readonly fullUpgrade?: FullUpgrade
  ) {}

  private precheck(version: string, signal?: AbortSignal) {
    const controller = this.upgradePreview
    return precheckAppVersion(
      this.backendUrl(),
      version,
      undefined,
      signal,
      controller && this.originVersion
        ? {
            originVersion: this.originVersion,
            solve: (target, control) => controller.openUpgrade(target, control),
          }
        : undefined
    )
  }

  private async runPreview(
    work: (signal: AbortSignal) => Promise<Pick<AppUpdateSnapshot, 'review' | 'conflictPreview'>>,
    confirmed = false
  ) {
    if (this.closing || this.running || this.installing) throw new Error('已有更新操作正在执行')
    this.abort = new AbortController()
    const { signal } = this.abort
    this.running = (async () => {
      try {
        const result = await work(signal)
        signal.throwIfAborted()
        this.snapshot = {
          ...this.snapshot,
          ...result,
          status: confirmed ? 'confirmed' : 'awaiting_confirmation',
          conflictReport: undefined,
          message: null,
        }
        this.emit('preview')
      } catch (error) {
        if (signal.aborted) return
        if (!(error instanceof PluginConflictError && error.preview))
          await this.fullUpgrade?.cancel()
        if (signal.aborted) return
        const message = error instanceof Error ? error.message : String(error)
        this.snapshot = {
          ...this.snapshot,
          status: 'failed',
          review: undefined,
          message,
          conflictReport:
            error instanceof PluginConflictError
              ? error.report
              : upgradeConflictReport(null, message),
          conflictPreview: error instanceof PluginConflictError ? error.preview : undefined,
        }
        this.emit('preview')
      }
    })().finally(() => {
      this.running = null
      this.abort = null
    })
    await this.running
    return this.snapshot
  }

  async confirm(input: UpgradeConfirmation) {
    // 在进入预检错误处理前拒绝迟到的确认，保留当前可用的方案。
    const upgrade = this.fullUpgrade
    if (!upgrade) throw new Error('未启用整包升级交接')
    upgrade.checkConfirmation(input)
    const snapshot = await this.runPreview(
      async signal => ({ review: await upgrade.confirm(input, signal) }),
      true
    )
    if (snapshot.status === 'confirmed' && snapshot === this.snapshot && !this.closing)
      this.prepare(upgrade)
    return this.snapshot
  }

  private progress(patch: Partial<UpgradePreparationState>, tasks?: UpgradeTasks) {
    const { preparation, review } = this.snapshot
    if (!preparation || !review) return
    this.snapshot = {
      ...this.snapshot,
      preparation: { ...preparation, ...patch },
      review: { ...review, tasks: tasks ?? review.tasks },
    }
    this.emit('preview')
  }

  stopTasks(operationId: string) {
    const { review, preparation } = this.snapshot
    if (
      !this.preparation ||
      !review ||
      operationId !== review.operationId ||
      review.policy !== 'wait' ||
      preparation?.phase !== 'preparing' ||
      preparation.drained ||
      preparation.stopping
    )
      throw new Error('本次升级已不在等待任务')
    this.preparation.stopTasks()
  }

  private prepare(upgrade: FullUpgrade) {
    const plan = upgrade.confirmed()
    const input = { ...this.request!, currentVersion: plan.target.originAppVersion }
    this.request = undefined
    const job = (this.preparation = new UpgradePreparation(plan, (patch, tasks) =>
      this.progress(patch, tasks)
    ))
    this.abort = new AbortController()
    const { signal } = this.abort
    this.snapshot = {
      ...this.snapshot,
      preparation: {
        phase: 'sealing',
        download: 'pending',
        environmentReady: false,
        drained: false,
        stopping: plan.review.policy === 'stop',
      },
    }
    this.emit('preview')
    this.running = (async () => {
      try {
        await job.run(control => this.download(plan.target.appVersion, input, control), signal)
      } catch (error) {
        if (job.launched) {
          getLogger('AppUpdate').warn('安装器已启动，交接收尾异常', error)
          return
        }
        const unconfirmed =
          error instanceof RecoveryUnconfirmed || error instanceof DownloadWriterUnconfirmed
        if (signal.aborted && !unconfirmed) {
          this.snapshot = { ...initial(), status: 'cancelled' }
          this.emit('cancelled')
        } else {
          this.upgradeFailed(
            plan.target.appVersion,
            error instanceof Error ? error.message : '升级准备失败',
            !unconfirmed
          )
        }
      } finally {
        const results = await Promise.allSettled([this.material?.dispose(), upgrade.cancel()])
        for (const result of results)
          if (result.status === 'rejected')
            getLogger('AppUpdate').warn('升级临时材料清理失败', result.reason)
        this.material = null
      }
    })().finally(async () => {
      this.running = null
      this.preparation = undefined
      this.abort = this.downloadAbort = null
      if (!job.launched) return
      // 协调退出会回调 shutdown()，须先解除本次任务对自身的等待。
      this.installing = true
      try {
        await upgrade.quitAfterHandoff()
      } catch (error) {
        getLogger('AppUpdate').warn('安装器已启动，应用未能自动退出', error)
        this.upgradeFailed(plan.target.appVersion, '安装器已启动，请手动退出应用以继续安装', false)
      }
    })
  }

  private upgradeFailed(version: string, message: string, retryable: boolean) {
    const phase = this.snapshot.preparation?.phase
    this.snapshot = {
      ...initial(),
      status: 'failed',
      version,
      source: this.snapshot.source,
      message,
      conflictReport: {
        outcome: 'failed',
        stage: phase === 'launching' || phase === 'closing' ? 'handoff_pending' : 'preparing',
        message,
        conflicts: [],
        retryable,
      },
    }
    this.emit('preview')
  }

  async recalculate(operationId: string, uninstalls?: readonly string[]) {
    const snapshot = this.snapshot
    const upgrade = this.fullUpgrade
    if (upgrade) {
      if (
        !operationId ||
        snapshot.conflictPreview?.operationId !== operationId ||
        !['awaiting_confirmation', 'failed'].includes(snapshot.status)
      )
        throw new Error('升级预检已失效，请重新检查')
      return this.runPreview(signal => upgrade.recalculate(operationId, uninstalls, signal))
    }
    if (
      !this.upgradePreview ||
      this.running ||
      this.installing ||
      snapshot.status !== 'failed' ||
      snapshot.conflictPreview?.operationId !== operationId
    )
      throw new Error('升级预检已失效，请重新检查')
    const preview = await this.upgradePreview.solve(operationId, uninstalls)
    if (this.snapshot === snapshot) {
      this.snapshot = {
        ...snapshot,
        conflictPreview: preview,
        conflictReport:
          'report' in preview
            ? (preview.report ?? snapshot.conflictReport)
            : snapshot.conflictReport,
      }
    }
    return this.snapshot
  }
  async cancelPreview(operationId: string): Promise<void> {
    const snapshot = this.snapshot
    if (this.fullUpgrade) {
      if (operationId && this.snapshot.conflictPreview?.operationId === operationId)
        await this.cancel()
      return
    }
    if (snapshot.status !== 'failed' || snapshot.conflictPreview?.operationId !== operationId)
      return
    this.snapshot = { ...snapshot, conflictPreview: undefined }
    await this.upgradePreview?.cancel()
  }

  private emit(type: AppUpdateEvent['type']): void {
    // 复制当前更新快照并发布指定类型事件，避免外部修改服务内部状态。
    this.publish({ type, snapshot: { ...this.snapshot } })
  }
  async start(
    version: string,
    input: AppUpdateSettings,
    downloader?: 'builtin' | 'fluxdown'
  ): Promise<void> {
    // 拒绝并行更新，冻结本次版本与设置，建立取消信号并等待下载流程结束。
    if (this.closing || this.running || this.installing) throw new Error('已有更新操作正在执行')
    const target = normalizeAppVersion(version)
    this.originVersion = input.currentVersion
    this.downloader = downloader
    const upgrade = this.fullUpgrade
    this.snapshot = {
      ...initial(),
      status: upgrade ? 'prechecking' : 'downloading',
      version: target,
      source: input.settings.Source ?? 'CNB',
    }
    if (upgrade) {
      this.request = input
      this.emit('preview')
      await this.runPreview(async signal => {
        await upgrade.cancel()
        signal.throwIfAborted()
        return upgrade.open(target, input.settings, signal)
      })
      return
    }

    this.abort = new AbortController()
    const signal = this.abort.signal
    this.running = (async () => {
      await this.upgradePreview?.cancel()
      // 旧会话的完整材料不再复用时先释放，再进入本次下载。
      await this.material?.dispose()
      this.material = null
      await this.download(target, input, signal)
    })().finally(() => {
      // 下载流程结束后释放在途任务和取消控制器，允许下一次更新操作。
      this.running = null
      this.abort = null
      this.downloadAbort = null
    })
    await this.running
  }
  private async download(
    version: string,
    input: AppUpdateSettings,
    signal: AbortSignal
  ): Promise<string> {
    // 同一次更新持有整体取消信号；换源只中断当前下载，收尾后在原流程内继续。
    let current = input
    try {
      while (true) {
        signal.throwIfAborted()
        const download = new AbortController()
        this.downloadAbort = download
        const currentSignal = AbortSignal.any([signal, download.signal])
        let material: UpdateMaterial | null = null
        try {
          if (
            this.snapshot.status === 'switchingSource' ||
            this.snapshot.preparation?.download === 'switchingSource'
          ) {
            await backendRequest(
              this.backendUrl(),
              '/api/setting/update',
              {
                data: { Update: { Source: 'CNB' } },
              },
              currentSignal
            )
            current = { ...current, settings: { ...current.settings, Source: 'CNB' } }
            Object.assign(this.snapshot, {
              source: 'CNB',
              downloaded_size: 0,
              file_size: 0,
              speed: 0,
            })
            if (!this.fullUpgrade) this.emit('progress')
          }
          // 整包已按锁求解，换源只更换下载地址。
          if (!this.fullUpgrade) await this.precheck(version, currentSignal)
          currentSignal.throwIfAborted()
          const source = current.settings.Source ?? 'CNB'
          if (this.fullUpgrade) this.progress({ download: 'downloading' })
          else {
            this.snapshot.status = 'downloading'
            this.emit('progress')
          }
          const asset = archiveName(version)
          let url =
            source === 'GitHub'
              ? `https://github.com/AUTO-MAS-Project/AUTO-MAS/releases/download/${version}/${asset}`
              : source === 'CNB'
                ? `https://cnb.cool/AUTO-MAS-Project/AUTO-MAS/-/releases/download/${version}/${asset}`
                : `https://data.auto-mas.top/api/v1/files/auto-mas/Release/${version.includes('beta') ? 'beta' : 'stable'}/download`
          if (source === 'MirrorChyan') {
            const release = await queryRelease(current, 'download')
            if (
              typeof release.version_name !== 'string' ||
              normalizeAppVersion(release.version_name) !== version
            )
              throw new Error('所选更新版本已变化，请重新检查更新')
            if (typeof release.url === 'string' && release.url) url = release.url
          }
          material = await UpdateMaterial.create(this.root, 'package', version)
          const file = path.join(material.directory, asset)
          await downloadAndCopy(
            this.backendUrl(),
            { url, rid: version, downloader: this.downloader },
            `${file}.part`,
            {
              signal: currentSignal,
              progress: value => {
                // 将后端下载字节、总量和速度写入前端更新快照并发布进度事件。
                Object.assign(this.snapshot, {
                  downloaded_size: value.downloaded ?? 0,
                  file_size: value.total ?? 0,
                  speed: value.speed ?? 0,
                })
                this.emit(this.fullUpgrade ? 'preview' : 'progress')
              },
            }
          )
          currentSignal.throwIfAborted()
          await fs.rename(`${file}.part`, file)
          await material.setPhase('ready')
          currentSignal.throwIfAborted()
          this.material = material
          this.downloadAbort = null
          if (this.fullUpgrade) return file
          this.snapshot = { ...this.snapshot, status: 'completed', file, speed: 0 }
          this.emit('completed')
          return file
        } catch (error) {
          // 未确认停写时保持失败；用户取消优先，不能在旧源收尾后重新启动下载。
          if (error instanceof DownloadWriterUnconfirmed) {
            if (!this.fullUpgrade) await material?.dispose()
            throw error
          }
          await material?.dispose()
          signal.throwIfAborted()
          if (download.signal.reason !== SWITCH_SOURCE) throw error
        }
      }
    } catch (error) {
      if (this.fullUpgrade) throw error
      const cancelled = signal.aborted && !(error instanceof DownloadWriterUnconfirmed)
      this.snapshot = {
        ...this.snapshot,
        status: cancelled ? 'cancelled' : 'failed',
        speed: 0,
        message: error instanceof Error ? error.message : String(error),
        conflictReport:
          !cancelled && error instanceof PluginConflictError ? error.report : undefined,
        conflictPreview:
          !cancelled && error instanceof PluginConflictError ? error.preview : undefined,
      }
      this.emit(cancelled ? 'cancelled' : 'failed')
      throw error
    }
  }
  async cancel(): Promise<void> {
    if (this.fullUpgrade) return this.cancelUpgrade(this.fullUpgrade)
    // 发出下载取消信号并等待收尾，下载器停写未确认时保留错误给调用方。
    this.abort?.abort()
    await this.upgradePreview?.cancel()
    await this.running?.catch(error => {
      // 取消流程忽略普通下载失败，但继续传播无法确认停写的错误。
      if (error instanceof DownloadWriterUnconfirmed) throw error
    })
  }
  private async cancelUpgrade(upgrade: FullUpgrade) {
    // 安装器开始创建后只等待结果，取消和关窗都不能再撤销交接。
    if (this.preparation?.launching || this.installing) {
      await this.running
      return
    }
    this.abort?.abort()
    if (this.preparation) {
      await this.running
      return
    }
    this.request = undefined
    const snapshot = this.snapshot
    await this.running
    if (this.snapshot !== snapshot) return
    await upgrade.cancel()
    if (this.snapshot !== snapshot) return
    this.snapshot = { ...initial(), status: 'cancelled' }
    this.emit('cancelled')
  }
  async switchToCnb(): Promise<void> {
    // 换源仅停止当前下载阶段；同一在途流程负责保存来源、重新预检及最终结果。
    const { source, status, preparation } = this.snapshot
    const downloading = preparation
      ? preparation.phase === 'preparing' && preparation.download === 'downloading'
      : status === 'downloading'
    if (!this.downloadAbort || !downloading || source !== 'GitHub')
      throw new Error('没有可切换的更新下载')
    if (preparation) this.progress({ download: 'switchingSource' })
    else {
      this.snapshot = { ...this.snapshot, status: 'switchingSource', speed: 0 }
      this.emit('progress')
    }
    this.downloadAbort.abort(SWITCH_SOURCE)
    if (!preparation) await this.running
  }
  async install(backend: BackendService): Promise<void> {
    // 在第一次等待前取得安装资格，并跟踪整段安装准备供退出流程等待。
    if (this.closing || this.installing) throw new Error('安装已经开始，请等待安装器启动')
    if (this.fullUpgrade) throw new Error('整包升级确认后将自动安装')
    this.installing = true
    this.installation = this.performInstall(backend)
    try {
      await this.installation
    } catch (error) {
      this.installing = false
      throw error
    } finally {
      this.installation = null
    }
  }
  private async performInstall(backend: BackendService): Promise<void> {
    // 再次预检目标版本，提取安装程序，停止所属后端并启动安装；启动失败时恢复后端。
    const { file, version } = this.snapshot
    const material = this.material
    const retryingInstall = this.snapshot.status === 'failed' && !!this.snapshot.conflictReport
    if (
      !file ||
      !version ||
      (!retryingInstall && this.snapshot.status !== 'completed') ||
      !material
    )
      throw new Error('请先完成更新下载')
    try {
      try {
        await fs.access(file)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
          this.snapshot = {
            ...this.snapshot,
            status: 'failed',
            file: null,
            message: '更新包已不存在，请重新下载',
          }
          this.emit('failed')
          throw new Error(this.snapshot.message!)
        }
        throw error
      }
      await this.precheck(version)
      if (retryingInstall) {
        this.snapshot = {
          ...this.snapshot,
          status: 'completed',
          message: null,
          conflictReport: undefined,
          conflictPreview: undefined,
        }
        this.emit('completed')
      }
      if (this.closing) throw new Error('应用正在退出，已停止安装准备')
      const archive = new AdmZip(file)
      const entry = archive.getEntry('AUTO-MAS-Setup.exe')
      if (!entry || entry.isDirectory) throw new Error('更新包缺少安装程序')
      const installer = path.join(material.directory, 'AUTO-MAS-Setup.exe')
      await fs.writeFile(`${installer}.part`, entry.getData())
      await fs.rename(`${installer}.part`, installer)
      if (this.closing) throw new Error('应用正在退出，已停止安装准备')
      await material.setPhase('handoff')
      const stopped = await backend.stopBackend()
      if (!stopped.success) throw new Error(stopped.error || '后端未能停止')
      try {
        if (this.closing) throw new Error('应用正在退出，已停止安装准备')
        const { child, started } = startInstaller(installer, this.root)
        const exited = new Promise<void>(resolve => child.once('exit', () => resolve()))
        await started
        child.unref()
        await material.recordInstaller(child.pid!)
        // 交接记录写完后才允许清理，避免安装器很快退出时与身份落盘竞争。
        void exited.then(() => material.installerExited())
      } catch (error) {
        if (!this.closing) await backend.startBackend()
        throw error
      }
    } catch (error) {
      // 未成功交接时恢复可用归属，保留完整压缩包供本次会话重试。
      await material.setPhase('ready')
      await fs.rm(path.join(material.directory, 'AUTO-MAS-Setup.exe.part'), { force: true })
      if (error instanceof PluginConflictError) {
        this.snapshot = {
          ...this.snapshot,
          status: 'failed',
          message: error.message,
          conflictReport: error.report,
          conflictPreview: error.preview,
        }
        this.emit('failed')
      }
      throw error
    }
  }
  async shutdown(exiting = false): Promise<void> {
    // 先阻止新操作并等待下载和安装准备退出，再释放尚未交给安装器的材料。
    this.closing = true
    try {
      await this.cancel()
    } finally {
      await this.installation?.catch(() => {})
      await this.material?.dispose()
      // 停止初始化或后端也复用此入口，只有真正退出应用才持续拒绝新更新。
      this.closing = exiting
    }
  }
}
