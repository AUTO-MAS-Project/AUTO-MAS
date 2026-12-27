import * as fs from 'node:fs/promises'
import * as path from 'node:path'
import { createHash, randomUUID } from 'node:crypto'
import { spawn } from 'node:child_process'
import { session } from 'electron'
import AdmZip from 'adm-zip'
import { parse } from 'smol-toml'
import type {
  AppUpdateCheck,
  AppUpdateSettings,
  AppUpdateSnapshot,
  AppUpdateEvent,
  UpgradePlan,
  UpgradePolicy,
} from './appUpdateTypes'
import type { CoreUpgradePrecheckOut } from './backendDownloadService'
import { compareVersions, sdkVersionFromTag } from './updateVersion'
import {
  backendRequest,
  downloadAndCopy,
  DownloadWriterUnconfirmed,
} from './backendDownloadService'
import type { FullUpgrade } from './fullUpgrade'
import { OperationFailure } from './operationHandoffService'
import type { BackendService } from './backendService'
import type { RuntimeLaunchConfig } from './runtime'
import { refreshIdleUpdater } from './updaterBinary'
import { UpdateMaterial } from './updateStaging'
import { PluginConflictError, upgradeConflictReport } from './runtime/pluginConflictReport'
import type { OnlinePluginPreview } from './runtime/pluginConflictReport'
import type { PluginPreviewService, UpgradePreviewTarget } from './pluginPreviewService'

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
  if (
    purpose === 'download' &&
    settings.Source === 'MirrorChyan' &&
    settings.MirrorChyanCDK?.trim()
  ) {
    url.searchParams.set('cdk', settings.MirrorChyanCDK.trim())
  }
  const network = session.fromPartition(`app-update:${randomUUID()}`)
  if (settings.ProxyAddress) await network.setProxy({ proxyRules: settings.ProxyAddress })
  // 网络异常和非 JSON 响应可能回显带凭据的原始请求，不能直接上抛。
  const response = await network
    .fetch(url.toString(), {
      signal: AbortSignal.timeout(15_000),
      redirect: 'error',
    })
    .catch(() => {
      throw new Error('无法连接应用发行服务，请检查网络后重试')
    })
  const payload = (await response.json().catch(() => undefined)) as
    | {
        code?: unknown
        data?: Record<string, unknown>
      }
    | undefined
  if (!response.ok || payload?.code !== 0 || !payload.data)
    throw new Error(
      `查询应用发行版本失败 (${response.status}, ${Number.isSafeInteger(payload?.code) ? payload?.code : '未知'})`
    )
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
  const expectedCoreVersion = sdkVersionFromTag(normalizeAppVersion(version))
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

/** 镜像只提供下载；依赖与发版元数据始终从两个官方源取。 */
export const officialUpdateSources = <T>(source: string | null | undefined, cnb: T, github: T) =>
  source === 'GitHub' ? [github, cnb] : [cnb, github]

export async function readUpdateTargetDependencies(
  revision: string,
  expectedAppVersion: string,
  settings: { ProxyAddress?: string | null; Source?: string | null },
  signal?: AbortSignal
) {
  if (!/^[a-f0-9]{40}$/i.test(revision)) revision = normalizeAppVersion(revision)
  const network = session.fromPartition(`app-update-precheck:${randomUUID()}`)
  if (settings.ProxyAddress) await network.setProxy({ proxyRules: settings.ProxyAddress })
  const sources = officialUpdateSources(
    settings.Source,
    `https://cnb.cool/AUTO-MAS-Project/AUTO-MAS/-/git/raw/${revision}/`,
    `https://raw.githubusercontent.com/AUTO-MAS-Project/AUTO-MAS/${revision}/`
  )
  let target: { project: string; lockfile: string; python_version: string } | undefined
  let lastError: unknown
  for (const url of sources) {
    try {
      signal?.throwIfAborted()
      const timeout = AbortSignal.timeout(20_000)
      const responses = await Promise.all(
        ['pyproject.toml', 'uv.lock', '.python-version'].map(file =>
          network.fetch(`${url}${file}`, {
            signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
          })
        )
      )
      for (const response of responses)
        if (!response.ok) throw new Error(`读取目标版本依赖失败 (${response.status})`)
      const [projectText, lockfile, pythonText] = await Promise.all(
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
      target = { project: projectText, lockfile, python_version }
      break
    } catch (error) {
      signal?.throwIfAborted()
      lastError = error
    }
  }
  signal?.throwIfAborted()
  if (!target) throw lastError ?? new Error('无法读取目标版本依赖')
  return target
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
// 受管升级独立取得并核验发行包，旧后端只负责排空业务。取消时先关闭写入再切换下载源。
async function downloadInstaller(
  url: string,
  destination: string,
  expectedHash: string,
  signal: AbortSignal,
  progress: (downloaded: number, total: number, speed: number) => void
) {
  if (new URL(url).protocol !== 'https:') throw new Error('安装包地址无效')
  const network = session.fromPartition('app-installer:' + randomUUID())
  const response = await network.fetch(url, { signal, credentials: 'omit', cache: 'no-store' })
  if (!response.ok || !response.body)
    throw new Error('下载安装包失败（HTTP ' + response.status + '）')
  const file = await fs.open(destination, 'wx')
  const hash = createHash('sha256')
  const started = performance.now()
  const total = Number(response.headers.get('content-length')) || 0
  let size = 0
  const reader = response.body.getReader()
  try {
    for (;;) {
      signal.throwIfAborted()
      const { done, value } = await reader.read()
      if (done) break
      await file.writeFile(value)
      hash.update(value)
      size += value.byteLength
      progress(size, total, Math.round((size * 1000) / Math.max(1, performance.now() - started)))
    }
    signal.throwIfAborted()
    if (hash.digest('hex') !== expectedHash) throw new Error('安装包摘要不匹配，请重新下载')
  } finally {
    await reader.cancel().catch(() => {})
    await file.close()
  }
}

export class AppUpdateService {
  snapshot = initial()
  private abort: AbortController | null = null
  private downloadAbort: AbortController | null = null
  private sourceSwitch?: { resolve: () => void; reject: (error: unknown) => void }
  private running: Promise<void> | null = null
  private downloader: 'builtin' | 'fluxdown' | undefined
  private material: UpdateMaterial | null = null
  private installing = false
  private installation: Promise<void> | null = null
  private closing = false
  private component?: { abort: AbortController; done: Promise<void> }
  private checkedUpdaterAt = 0
  private originVersion?: string
  private fullUpgrade?: FullUpgrade
  private pending?: { operationId: string; finish: (policy: UpgradePolicy) => void }
  constructor(
    private root: string,
    private backendUrl: () => string,
    private publish: (event: AppUpdateEvent) => void,
    private upgradePreview?: Pick<PluginPreviewService, 'openUpgrade' | 'solve' | 'cancel'>,
    private desktop?: {
      version: () => string
      upgrade: (version: string, input: AppUpdateSettings) => FullUpgrade | undefined
      quit: () => Promise<void>
    }
  ) {
    // 绑定应用根目录、后端地址提供方和更新事件发布回调。
  }
  refreshUpdater(launch: () => RuntimeLaunchConfig, input: AppUpdateSettings) {
    if (
      this.closing ||
      this.running ||
      this.installing ||
      this.component ||
      Date.now() - this.checkedUpdaterAt < 3_600_000
    )
      return
    this.checkedUpdaterAt = Date.now()
    const abort = new AbortController()
    const done = Promise.resolve()
      .then(() => refreshIdleUpdater(launch(), input, this.backendUrl(), abort.signal))
      .catch(() => {
        // 独立维护失败不干扰应用查更，实际 OTA 交接仍强制核验最低版本和签名。
      })
      .finally(() => {
        this.component = undefined
      })
    this.component = { abort, done }
  }

  private async stopUpdaterRefresh() {
    this.component?.abort.abort()
    await this.component?.done
  }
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

  async recalculate(operationId: string, uninstalls?: readonly string[]) {
    const snapshot = this.snapshot
    if (
      this.running ||
      this.installing ||
      snapshot.status !== 'failed' ||
      snapshot.conflictPreview?.operationId !== operationId
    )
      throw new Error('升级预检已失效，请重新检查')
    if (uninstalls !== undefined)
      throw new Error('升级只能按原方案重试，请在插件中心处理卸载项，再重新检查更新')
    if (this.fullUpgrade) {
      await this.runUpgrade(this.fullUpgrade)
      return this.snapshot
    }
    if (!this.upgradePreview) throw new Error('升级预检已失效，请重新检查')
    const preview = await this.upgradePreview.solve(operationId)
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
    if (snapshot.status !== 'failed' || snapshot.conflictPreview?.operationId !== operationId)
      return
    this.fullUpgrade = undefined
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
    if (this.snapshot.restartRequired) throw new Error('请重启应用后再更新')
    const target = normalizeAppVersion(version)
    const current = normalizeAppVersion(this.desktop?.version() ?? input.currentVersion)
    const comparison = compareVersions(target, current)
    if (comparison < 0) throw new Error('不允许回退到较低版本')
    if (!comparison) throw new Error('当前已经是目标版本，无需升级')
    input = { ...input, currentVersion: current }
    this.originVersion = current
    this.downloader = downloader
    this.fullUpgrade = this.desktop?.upgrade(target, input)
    if (this.fullUpgrade) return this.runUpgrade(this.fullUpgrade)
    this.abort = new AbortController()
    this.snapshot = {
      ...initial(),
      status: 'preparing',
      message: '正在检查更新',
      version: target,
      source: input.settings.Source ?? 'CNB',
    }
    this.emit('progress')
    const signal = this.abort.signal
    this.running = (async () => {
      await this.stopUpdaterRefresh()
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
  confirmUpgrade(operationId: string, policy: UpgradePolicy) {
    if (
      !this.pending ||
      this.pending.operationId !== operationId ||
      (policy !== 'wait' && policy !== 'stop')
    )
      throw new Error('升级方案已失效，请重新检查')
    this.pending.finish(policy)
  }

  private confirm(plan: UpgradePlan, signal: AbortSignal) {
    signal.throwIfAborted()
    return new Promise<UpgradePolicy>((resolve, reject) => {
      const cancel = () => {
        this.pending = undefined
        reject(signal.reason)
      }
      signal.addEventListener('abort', cancel, { once: true })
      this.pending = {
        operationId: plan.operationId,
        finish: policy => {
          this.pending = undefined
          signal.removeEventListener('abort', cancel)
          this.snapshot = {
            ...this.snapshot,
            status: 'preparing',
            plan: undefined,
            message: '正在暂停受理新任务',
          }
          this.emit('progress')
          resolve(policy)
        },
      }
      this.snapshot = { ...this.snapshot, status: 'confirming', plan, message: null }
      this.emit('progress')
    })
  }

  private async runUpgrade(upgrade: FullUpgrade, uninstalls?: readonly string[]) {
    const { version, input } = upgrade
    let preflight = true
    this.abort = new AbortController()
    const { signal } = this.abort
    this.snapshot = {
      ...initial(),
      version,
      source: input.settings.Source ?? 'CNB',
      status: 'preparing',
      message: '正在检查升级',
    }
    this.emit('progress')
    const progress = (message: string) => {
      this.snapshot = { ...this.snapshot, plan: undefined, message, status: 'preparing', speed: 0 }
      this.emit('progress')
    }
    this.running = (async () => {
      await this.stopUpdaterRefresh()
      await this.material?.dispose()
      this.material = null
      await upgrade.run(
        {
          signal,
          progress,
          confirm: (plan, control) => {
            preflight = false
            return this.confirm(plan, control)
          },
          download: async (hash, control, ownerStartedAt) => {
            const { file, material } = await this.download(
              version,
              input,
              control,
              hash,
              ownerStartedAt
            )
            control.throwIfAborted()
            const installer = await this.extractInstaller(file, material, hash)
            control.throwIfAborted()
            this.emit('downloaded')
            progress('安装包已校验，正在准备升级候选')
            return installer
          },
          closing: () => {
            this.installing = true
            this.snapshot = {
              ...this.snapshot,
              status: 'installing',
              message: '正在关闭后端并交接安装程序',
            }
            this.emit('progress')
          },
          launch: async (installer, id, target) => {
            if (target) return this.launchInstaller(installer, { operationId: id, target })
            const material = this.material!
            await material.setPhase('handoff')
            try {
              await this.launchInstaller(installer, { material, operationId: id })
            } catch (error) {
              await material.setPhase('ready')
              throw error
            }
          },
        },
        uninstalls
      )
    })()
      .catch(async error => {
        const restartRequired = this.installing
          ? !(error instanceof OperationFailure && error.canSafelyResume)
          : error instanceof OperationFailure && error.code === 'RESUME_UNCONFIRMED'
        this.installing = false
        const cancelled =
          signal.aborted && !restartRequired && !(error instanceof DownloadWriterUnconfirmed)
        await this.material?.dispose()
        this.material = null
        this.snapshot = {
          ...this.snapshot,
          status: cancelled ? 'cancelled' : 'failed',
          speed: 0,
          file: null,
          plan: undefined,
          restartRequired,
          preflightFailed: !cancelled && preflight,
          message: error instanceof Error ? error.message : String(error),
          conflictReport: error instanceof PluginConflictError ? error.report : undefined,
          conflictPreview: error instanceof PluginConflictError ? error.preview : undefined,
        }
        this.emit(cancelled ? 'cancelled' : 'failed')
        if (!cancelled) throw error
      })
      .finally(() => {
        this.running = null
        this.abort = null
        this.downloadAbort = null
      })
    await this.running
    if (this.installing) await this.desktop!.quit()
  }

  private async download(
    version: string,
    input: AppUpdateSettings,
    signal: AbortSignal,
    expectedHash?: string,
    ownerStartedAt?: string
  ) {
    // 同一次更新持有整体取消信号；换源只中断当前下载，收尾后在原流程内继续。
    let current = input
    try {
      while (true) {
        signal.throwIfAborted()
        const download = new AbortController()
        this.downloadAbort = download
        const currentSignal = AbortSignal.any([signal, download.signal])
        let material: UpdateMaterial | null = null
        let completed = false
        try {
          if (this.snapshot.status === 'switchingSource') {
            await backendRequest(
              this.backendUrl(),
              '/api/setting/update',
              {
                data: { Update: { Source: 'CNB' } },
              },
              currentSignal
            )
            current = { ...current, settings: { ...current.settings, Source: 'CNB' } }
            this.snapshot = {
              ...this.snapshot,
              source: 'CNB',
              downloaded_size: 0,
              file_size: 0,
              speed: 0,
            }
            this.emit('progress')
            this.sourceSwitch?.resolve()
            this.sourceSwitch = undefined
          }
          if (!expectedHash) await this.precheck(version, currentSignal)
          currentSignal.throwIfAborted()
          const source = current.settings.Source ?? 'CNB'
          const asset = `AUTO-MAS-Setup-${version}-x64.zip`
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
          material = await UpdateMaterial.create(this.root, 'package', version, ownerStartedAt)
          this.material = material
          const file = path.join(material.directory, asset)
          currentSignal.throwIfAborted()
          this.snapshot = {
            ...this.snapshot,
            status: 'downloading',
            plan: undefined,
            message: null,
          }
          this.emit('progress')
          if (expectedHash) {
            await downloadInstaller(
              url,
              file + '.part',
              expectedHash,
              currentSignal,
              (downloaded_size, file_size, speed) => {
                Object.assign(this.snapshot, { downloaded_size, file_size, speed })
                this.emit('progress')
              }
            )
          } else
            await downloadAndCopy(
              this.backendUrl(),
              {
                url,
                rid: version,
                downloader: this.downloader,
              },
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
                  this.emit('progress')
                },
              }
            )
          currentSignal.throwIfAborted()
          await fs.rename(`${file}.part`, file)
          await material.setPhase('ready')
          currentSignal.throwIfAborted()
          completed = true
          if (!expectedHash) {
            this.snapshot = { ...this.snapshot, status: 'completed', file, speed: 0 }
            this.emit('completed')
          }
          return { file, material }
        } catch (error) {
          // 未确认停写时保持失败；用户取消优先，不能在旧源收尾后重新启动下载。
          if (error instanceof DownloadWriterUnconfirmed) throw error
          signal.throwIfAborted()
          if (download.signal.reason !== SWITCH_SOURCE) throw error
        } finally {
          this.downloadAbort = null
          // 复制与后端释放请求均已退出；失败、取消和换源只回收本次前端副本。
          if (!completed && material) {
            await material.dispose()
            if (this.material === material) this.material = null
          }
        }
      }
    } catch (error) {
      this.sourceSwitch?.reject(error)
      this.sourceSwitch = undefined
      if (expectedHash) throw error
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
    // 发出下载取消信号并等待收尾，下载器停写未确认时保留错误给调用方。
    if (this.installing && this.fullUpgrade && !this.closing)
      throw new Error('正在交接安装程序，不能取消')
    if (!this.installing) this.abort?.abort()
    await this.upgradePreview?.cancel()
    await this.running?.catch(error => {
      // 取消流程忽略普通下载失败，但继续传播无法确认停写的错误。
      if (
        error instanceof DownloadWriterUnconfirmed ||
        (this.fullUpgrade && this.snapshot.status === 'failed')
      )
        throw error
    })
  }
  async switchToCnb(): Promise<void> {
    // 换源仅停止当前下载阶段；同一在途流程负责保存来源、重新预检及最终结果。
    if (
      !this.downloadAbort ||
      this.snapshot.status !== 'downloading' ||
      this.snapshot.source !== 'GitHub'
    )
      throw new Error('没有可切换的更新下载')
    this.snapshot = { ...this.snapshot, status: 'switchingSource', speed: 0 }
    this.emit('progress')
    // 旧源已停写、新源已保存即可关闭确认框，不等同一升级后续排空和交接。
    const acknowledged = new Promise<void>((resolve, reject) => {
      this.sourceSwitch = { resolve, reject }
    })
    this.downloadAbort.abort(SWITCH_SOURCE)
    await acknowledged
  }
  async install(backend: BackendService): Promise<void> {
    // 在第一次等待前取得安装资格，并跟踪整段安装准备供退出流程等待。
    if (this.fullUpgrade) throw new Error('请先确认本次升级方案')
    if (this.closing || this.installing) throw new Error('安装已经开始，请等待安装器启动')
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
      const { installer } = await this.extractInstaller(file, material)
      if (this.closing) throw new Error('应用正在退出，已停止安装准备')
      await material.setPhase('handoff')
      // 安装程序负责重启应用；这里不是仍持有环境变更租约的后端更新。
      const stopped = await backend.stopBackendForApplicationExit('normal')
      if (!stopped.success) throw new Error(stopped.error || '后端未能停止')
      let installerLaunched = false
      try {
        if (this.closing) throw new Error('应用正在退出，已停止安装准备')
        await this.launchInstaller(installer, {
          material,
          onLaunched: () => {
            installerLaunched = true
          },
        })
      } catch (error) {
        if (!installerLaunched) {
          backend.resumeAfterApplicationExit()
          if (!this.closing) await backend.startBackend()
        }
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
  private async extractInstaller(file: string, material: UpdateMaterial, expectedHash?: string) {
    // 摘要与解压使用同一份字节，避免校验后按路径重开已被替换的包。
    const bytes = await fs.readFile(file)
    if (expectedHash && createHash('sha256').update(bytes).digest('hex') !== expectedHash)
      throw new Error('安装包摘要不匹配，请重新下载')
    const archive = new AdmZip(bytes)
    const entry = archive.getEntry('AUTO-MAS-Setup.exe')
    if (!entry || entry.isDirectory) throw new Error('更新包缺少安装程序')
    const installer = path.join(material.directory, 'AUTO-MAS-Setup.exe')
    const executable = entry.getData()
    await fs.writeFile(`${installer}.part`, executable)
    await fs.rename(`${installer}.part`, installer)
    return { installer, hash: createHash('sha256').update(executable).digest('hex') }
  }

  private async launchInstaller(
    installer: string,
    options:
      | { target: string; operationId: string }
      | { material: UpdateMaterial; operationId?: string; onLaunched?: () => void }
  ) {
    const { operationId } = options
    const child = spawn(
      installer,
      'target' in options
        ? [
            '/UPDATE',
            `/DIR=${this.root}`,
            `/TARGET=${options.target}`,
            `/OPERATION_ID=${operationId}`,
            '/SILENT',
          ]
        : [
            '/SP-',
            '/SILENT',
            '/NOCANCEL',
            ...(operationId
              ? ['/WAITFOREXIT', `/OPERATION_ID=${operationId}`]
              : ['/FORCECLOSEAPPLICATIONS']),
            '/LANG=Chinese',
            `/DIR=${this.root}`,
          ],
      { detached: true, windowsHide: true, stdio: 'ignore' }
    )
    const exited = new Promise<void>(resolve => child.once('exit', () => resolve()))
    await new Promise<void>((resolve, reject) => {
      // 等待安装器进程确认启动，启动失败则拒绝安装 Promise 进入恢复流程。
      child.once('spawn', resolve)
      child.once('error', reject)
    })
    child.unref()
    if ('target' in options) return
    const { material, onLaunched } = options
    onLaunched?.()
    await material.recordInstaller(child.pid!)
    // 交接记录写完后才允许清理，避免安装器很快退出时与身份落盘竞争。
    void exited.then(() => material.installerExited())
  }

  async shutdown(exiting = false): Promise<void> {
    // 先阻止新操作并等待下载和安装准备退出，再释放尚未交给安装器的材料。
    this.closing = true
    try {
      await this.stopUpdaterRefresh()
      await this.cancel()
    } finally {
      await this.installation?.catch(() => {})
      await this.material?.dispose()
      // 停止初始化或后端也复用此入口，只有真正退出应用才持续拒绝新更新。
      this.closing = exiting
    }
  }
}
