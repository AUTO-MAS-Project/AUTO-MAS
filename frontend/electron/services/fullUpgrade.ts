import { session } from 'electron'
import { createHash, randomUUID } from 'node:crypto'
import { existsSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { sdkVersionFromTag } from './updateVersion'
import { officialUpdateSources, readUpdateTargetDependencies } from './appUpdateService'
import type { AppUpdateSettings, UpgradePlan, UpgradePolicy } from './appUpdateTypes'
import type { BackendService } from './backendService'
import { sha256, type InstalledRelease } from './installedRelease'
import { getLogger } from './logger'
import { activeManifest, OperationFailure, OperationHandoff } from './operationHandoffService'
import { createRuntimeClient, type RuntimeLaunchConfig } from './runtime'
import { PluginConflictError, type PluginConflictReport } from './runtime/pluginConflictReport'
import { planCandidate } from './startupCandidate'
import {
  archive,
  checkpoint,
  commitPattern,
  newOperation,
  readJson,
  tag,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'
import { processStart } from './updateStaging'
import { acquireOperationWriter } from './runtime/operationWriter'
import { hasInstalledVersion, prepareUpdater, type UpdaterRelease } from './updaterBinary'

const logger = getLogger('整包升级')

const releaseVersion = /^v\d+\.\d+\.\d+(?:-beta\.\d+)?$/
type UpdatePackage = { asset: string; sha256: string; size: number; fromVersion?: string }

function validPackage(item: UpdatePackage, name: string) {
  return (
    item?.asset === name &&
    typeof item.sha256 === 'string' &&
    /^[a-f0-9]{64}$/.test(item.sha256) &&
    Number.isSafeInteger(item.size) &&
    item.size > 0
  )
}

/** 只有 T12 已核验预置的发行版才有同名清单，旧包的 ZIP 摘要本身不能证明可以接管。 */
async function readUpgradeTarget(version: string, input: AppUpdateSettings, signal: AbortSignal) {
  const archive = `AUTO-MAS-Setup-${version}-x64.zip`
  const network = session.fromPartition(`app-update-release:${randomUUID()}`)
  if (input.settings.ProxyAddress)
    await network.setProxy({ proxyRules: input.settings.ProxyAddress })
  const repo = 'AUTO-MAS-Project/AUTO-MAS'
  let verified: (InstalledRelease & { archiveSha256: string }) | undefined
  let update: { minimum: string; digest: string; bundled?: UpdaterRelease } | undefined
  for (const source of officialUpdateSources(input.settings.Source, 'CNB', 'GitHub')) {
    const cnb = `https://cnb.cool/${repo}/-/releases`
    const listingUrl =
      source === 'CNB'
        ? `${cnb}/tags/${version}`
        : `https://api.github.com/repos/${repo}/releases/tags/${version}`
    const base = source === 'CNB' ? cnb : `https://github.com/${repo}/releases`
    const control = AbortSignal.any([signal, AbortSignal.timeout(20_000)])
    const read = async (url: string) => {
      const response = await network.fetch(url, {
        signal: control,
        headers: { Accept: 'application/json' },
      })
      if (!response.ok) throw new Error(String(response.status))
      return response.json()
    }
    signal.throwIfAborted()
    // 一份清单和它的 ZIP 摘要必须来自同一个官方源；不拼接两边的记录。
    const pair = await Promise.all([
      read(listingUrl),
      read(`${base}/download/${version}/${archive}.json`),
    ]).catch(() => {
      signal.throwIfAborted()
      return undefined
    })
    if (!pair) continue
    const [listing, release] = pair
    const asset =
      Array.isArray(listing?.assets) &&
      listing.assets.find((item: { name?: string }) => item?.name === archive)
    if (
      listing?.tag_name !== version ||
      !asset ||
      release?.schemaVersion !== 1 ||
      release.appVersion !== version ||
      release.platform !== 'win32-x64' ||
      release.sdkVersion !== sdkVersionFromTag(version) ||
      typeof release.pythonVersion !== 'string' ||
      !/^\d+\.\d+\.\d+$/.test(release.pythonVersion) ||
      typeof release.sourceCommit !== 'string' ||
      !commitPattern.test(release.sourceCommit) ||
      release.archive !== archive ||
      typeof release.archiveSha256 !== 'string' ||
      !/^[a-f0-9]{64}$/.test(release.archiveSha256) ||
      (source === 'CNB'
        ? asset.hash_algo !== 'sha256' || asset.hash_value !== release.archiveSha256
        : asset.digest !== 'sha256:' + release.archiveSha256)
    )
      throw new Error('目标发行清单、版本或安装包摘要不匹配，请重新检查更新')
    // ZIP 清单仍提供预置和源码身份。新版资产存在时必须验证 OTA 清单本身，不能以旧包绕过最低版本。
    const name = `AUTO-MAS-Update-Manifest-${version}-x64.json`
    const manifest = listing.assets.find((item: { name?: string }) => item?.name === name)
    if (manifest) {
      const response = await network.fetch(`${base}/download/${version}/${name}`, {
        signal: control,
        headers: { Accept: 'application/json' },
      })
      if (!response.ok) throw new Error('未能取得更新清单')
      const bytes = Buffer.from(await response.arrayBuffer())
      const digest = 'sha256:' + createHash('sha256').update(bytes).digest('hex')
      const expected =
        source === 'CNB' ? manifest.hash_algo + ':' + manifest.hash_value : manifest.digest
      if (digest !== expected) throw new Error('更新清单摘要不匹配')
      const payload = JSON.parse(bytes.toString('utf8'))
      if (
        payload?.version !== version ||
        typeof payload.minUpdaterVersion !== 'string' ||
        !releaseVersion.test(payload.minUpdaterVersion) ||
        !validPackage(payload.full, `AUTO-MAS-Full-${version}-x64.maspkg`) ||
        (payload.updater !== undefined &&
          (!validPackage(payload.updater, 'auto-mas-updater.exe') ||
            payload.updater.updaterVersion !== payload.minUpdaterVersion)) ||
        !Array.isArray(payload.deltas) ||
        payload.deltas.length > 2 ||
        payload.deltas.some(
          (item: UpdatePackage) =>
            typeof item?.fromVersion !== 'string' ||
            !releaseVersion.test(item.fromVersion) ||
            !validPackage(item, `AUTO-MAS-Delta-${item.fromVersion}-to-${version}-x64.maspkg`)
        )
      )
        throw new Error('更新清单版本或包信息不正确')
      update = { minimum: payload.minUpdaterVersion, digest, bundled: payload.updater }
    }
    verified = release
    break
  }
  if (!verified) throw new Error('未取得官方发行清单或配套安装包，请检查网络及目标版本后重试')
  const release = verified
  const host = await readUpdateTargetDependencies(
    release.sourceCommit,
    release.sdkVersion,
    input.settings,
    signal
  ).catch(() => {
    signal.throwIfAborted()
    throw new OperationFailure(
      'TARGET_HOST_METADATA_MISSING',
      'catalog',
      true,
      '未能取得目标版本的宿主依赖，请重试'
    )
  })
  if (host.python_version !== release.pythonVersion)
    throw new Error('目标版本的 Python 声明与预置不一致')
  return { release, host, update }
}

interface UpgradeActions {
  signal: AbortSignal
  progress: (message: string) => void
  confirm: (plan: UpgradePlan, signal: AbortSignal) => Promise<UpgradePolicy>
  download: (
    sha256: string,
    signal: AbortSignal,
    ownerStartedAt: string
  ) => Promise<{ installer: string; hash: string }>
  closing: () => void
  launch: (installer: string, operationId: string, target?: string) => Promise<void>
}

type Backend = Pick<
  BackendService,
  'requestHandoffControl' | 'upgradeBackendPid' | 'stopForUpgrade' | 'getRuntimeApiEndpoints'
>

export async function drainStatus(
  backend: Pick<Backend, 'requestHandoffControl'>,
  action: 'change-drain' | 'change-drain/begin',
  body?: object,
  signal?: AbortSignal
) {
  const response = await backend.requestHandoffControl(action, body, signal)
  const value = await response.json()
  if (!response.ok) throw new Error(value?.detail?.message || '无法确认后端的任务受理状态')
  if (
    typeof value?.instanceId !== 'string' ||
    !value.instanceId ||
    typeof value.active !== 'boolean' ||
    typeof value.isDrained !== 'boolean' ||
    (value.active ? typeof value.leaseId !== 'string' || !value.leaseId : value.leaseId !== null) ||
    value.exitReason !== null ||
    (value.stopError !== null && typeof value.stopError !== 'string') ||
    (value.timedResumeFrom !== null &&
      (typeof value.timedResumeFrom !== 'string' ||
        !Number.isFinite(Date.parse(value.timedResumeFrom))))
  )
    throw new Error('后端状态已变化，请重新检查更新')
  return value
}

type DrainState = Awaited<ReturnType<typeof drainStatus>>

export function checkedDrain(
  backend: Pick<Backend, 'upgradeBackendPid'>,
  state: DrainState,
  expected: {
    pid: number
    instanceId: string | undefined
    ownerId: string
    leaseId: string | undefined
    policy: StartupOperation['userDecisions']['inFlightTaskPolicy'] | undefined
  },
  message: string
) {
  if (
    state.instanceId !== expected.instanceId ||
    state.leaseId !== expected.leaseId ||
    backend.upgradeBackendPid !== expected.pid ||
    !state.active ||
    state.ownerId !== expected.ownerId ||
    state.policy !== expected.policy ||
    state.stopError !== null
  )
    throw new Error(message)
  return state
}

export async function waitForDrain(inspect: () => Promise<DrainState>, signal: AbortSignal) {
  while (!(await inspect()).isDrained) await delay(500, undefined, { signal })
}

export async function resume(
  backend: Pick<Backend, 'requestHandoffControl'>,
  ownerId: string,
  instanceId: string,
  leaseId?: string
) {
  const response = await backend.requestHandoffControl('change-drain/abort', {
    ownerId,
    instanceId,
    leaseId,
  })
  const receipt = await response.json()
  if (
    !response.ok ||
    receipt?.instanceId !== instanceId ||
    receipt.releasedOwnerId !== ownerId ||
    receipt.accepting !== true
  )
    throw new Error('未确认本次封口已解除')
}

export function preflightFailure(
  op: StartupOperation,
  error: OperationFailure,
  outcome = op.failureEvidence.outcome
) {
  const { failureEvidence: evidence, operationId } = op
  const report: PluginConflictReport = {
    operationId,
    code: error.code,
    stage: error.failedStage,
    retryable: error.retryable,
    outcome: outcome === 'unsolvable' || outcome === 'query_incomplete' ? outcome : 'failed',
    message: error.message,
    ...(error.queryIssues && { queryIssues: error.queryIssues }),
    ...(outcome === 'query_incomplete' &&
      evidence?.diagnostics && { diagnostics: evidence.diagnostics }),
    conflicts: outcome === 'query_incomplete' ? [] : (evidence.conflicts ?? []),
    confirmedUninstalls: op.userDecisions.confirmedUninstalls,
  }
  return new PluginConflictError(report, {
    operationId,
    choices:
      op.kind === 'online_plugin_batch' && outcome === 'unsolvable' ? (evidence.choices ?? []) : [],
    report,
  })
}

/** 生命周期止于旧进程交接。安装、再次接管、备份、换入与失败恢复分别归 T12、T10、T08。 */
export class FullUpgrade {
  private op?: StartupOperation

  constructor(
    readonly version: string,
    readonly input: AppUpdateSettings,
    private readonly config: RuntimeLaunchConfig,
    private readonly backend: Backend
  ) {}

  async run(actions: UpgradeActions, uninstalls?: readonly string[]) {
    const { config, backend, input, version } = this
    const { appRoot, dataRoot, runtimePath } = config
    if (!runtimePath || config.mode !== 'managed') throw new Error('无法使用受管 Runtime 进行升级')
    const saved = readJson<StartupConfig>(join(dataRoot, 'config/frontend_config.json'))
    if (!saved?.initializedVersion || tag(saved.initializedVersion) !== input.currentVersion)
      throw new Error('当前版本还未成功初始化，请完成启动后再更新')
    const prior = this.op
    if (
      uninstalls !== undefined &&
      (!Array.isArray(uninstalls) ||
        uninstalls.some(name => !prior?.failureEvidence.choices?.some(p => p.pluginName === name)))
    )
      throw new Error('请选择本次预检列出的卸载项')

    const runtime = { appRoot, dataRoot, runtimePath }
    const client = createRuntimeClient(runtime)
    const abort = new AbortController()
    const signal = AbortSignal.any([actions.signal, abort.signal])
    let leaseLost = false
    const unlock = await acquireOperationWriter(client, appRoot, input.currentVersion, () => {
      leaseLost = true
      abort.abort(new Error('升级操作锁已释放'))
    })
    const stop = () => {
      if (client.hasActiveSessions)
        void client.stop().catch(error => logger.warn('停止候选准备失败', error))
    }
    signal.addEventListener('abort', stop, { once: true })
    try {
      signal.throwIfAborted()
      if (existsSync(activeManifest(appRoot))) throw new Error('已有待接管的操作，请先重启应用')
      actions.progress('正在核对目标版本和发行预置')
      if (uninstalls?.length) throw new Error('请先在插件中心完成卸载，再重新检查更新')
      const selected: string[] = []
      const {
        release,
        host,
        update: manifest,
      } = await readUpgradeTarget(version, input, signal).catch(error => {
        if (!prior || signal.aborted) throw error
        // 同一编号重查上游失败，仍保留已知撤包排除和刚收到的选择。
        prior.userDecisions.confirmedUninstalls = selected
        const failure =
          error instanceof OperationFailure
            ? error
            : new OperationFailure(
                'RELEASE_CATALOG_UNAVAILABLE',
                'catalog',
                true,
                error instanceof Error ? error.message : '无法核对目标发行清单'
              )
        throw preflightFailure(prior, failure, 'query_incomplete')
      })
      // 没有双锁的旧安装只能走原来的整包迁移。已装独立更新器时，写入租约会拒绝旧 Runtime。
      const update =
        hasInstalledVersion(appRoot, input.currentVersion) && unlock.installGuard
          ? manifest
          : undefined
      const op = newOperation(
        version,
        input.currentVersion,
        release,
        false,
        prior?.failureEvidence.excludedVersions ??
          saved.initializedEnvironment?.excludedVersions ??
          {}
      )
      if (prior) op.operationId = prior.operationId
      op.userDecisions.confirmedUninstalls = selected
      this.op = op
      const pid = backend.upgradeBackendPid
      const startedAt = await processStart(pid, client)
      if (!startedAt) throw new Error('无法确认后端进程启动时间，请重试')
      let instanceId: string | undefined
      const prepare = await planCandidate(
        config,
        client,
        op,
        undefined,
        saved.initializedEnvironment,
        signal,
        actions.progress,
        async plan => {
          const snapshot = await drainStatus(backend, 'change-drain', undefined, signal)
          if (snapshot.active || pid !== backend.upgradeBackendPid)
            throw new Error('后端正在变更，请稍后重试')
          instanceId = snapshot.instanceId
          const counts = [snapshot.creatingCount, snapshot.runningCount, snapshot.finishingCount]
          const taskCount = counts.every(n => Number.isSafeInteger(n) && n >= 0)
            ? counts.reduce((a, b) => a + b, 0)
            : null
          op.userDecisions.inFlightTaskPolicy = await actions.confirm(
            {
              ...plan,
              taskCount,
              hasBackgroundWork: taskCount === 0 && !snapshot.isDrained,
            },
            signal
          )
          return true
        },
        { baseUrl: this.backendUrl(), pyprojectToml: host.project, uvLock: host.lockfile }
      ).catch(error => {
        if (!(error instanceof OperationFailure)) throw error
        throw preflightFailure(op, error)
      })
      if (!prepare || !instanceId || backend.upgradeBackendPid !== pid)
        throw new Error('升级方案或后端实例已变化，请重新预检')
      // 下载中心还需要现役后端。在封口前完成对齐，失败时无需恢复接单。
      const resident =
        update &&
        (await prepareUpdater(
          appRoot,
          update.minimum,
          this.backendUrl(),
          input.settings.ProxyAddress,
          signal,
          actions.progress,
          update.bundled
        ))
      const ownerId = 'operation:' + op.operationId
      const policy = op.userDecisions.inFlightTaskPolicy
      const handoff = new OperationHandoff(client, dataRoot, op.operationId)
      let leaseId: string | undefined
      const check = (state: DrainState) =>
        checkedDrain(
          backend,
          state,
          { pid, instanceId, ownerId, leaseId, policy },
          '后端任务收尾失败或升级资格已变化'
        )
      const inspect = async () =>
        check(await drainStatus(backend, 'change-drain', undefined, signal))
      let failedStage = 'change-drain/begin'
      let failedBranch: string | undefined
      const failBranch = (stage: string, error: unknown): never => {
        // 双分支共用取消信号。记录最先失败的阶段，而不是另一支的取消。
        failedBranch ??= stage
        throw error
      }
      let materialStage = 'installer.prepare'
      const stage = async () => {
        const ownerStartedAt = await processStart(process.pid, client)
        if (!ownerStartedAt) throw new Error('无法核实当前更新进程身份')
        const { installer, hash } =
          resident ?? (await actions.download(release.archiveSha256, signal, ownerStartedAt))
        signal.throwIfAborted()
        materialStage = 'candidate.prepare'
        await prepare()
        signal.throwIfAborted()
        if (!op.candidate) throw new Error('未取得已核验的升级候选')
        op.candidate.installerPath = relative(appRoot, installer).replaceAll('\\', '/')
        op.candidate.installerSha256 = 'sha256:' + hash
        if (update) op.candidate.updateManifestSha256 = update.digest
        checkpoint(appRoot, op, 'handoff_pending', 'waiting_handoff')
        actions.progress('升级已准备好，正在等待在途任务结束')
        return installer
      }

      signal.throwIfAborted()
      let closing = false
      let recorded = false
      const saveFailure = (error: unknown, status: 'cancelled' | 'needs_repair') => {
        const known = error instanceof OperationFailure ? error : undefined
        Object.assign(op.failureEvidence, {
          outcome:
            status === 'cancelled' && actions.signal.aborted ? 'cancelled' : 'prepare_failed',
          failedStage: known?.failedStage ?? failedBranch ?? failedStage,
          code: known?.code ?? 'STARTUP_HANDOFF_FAILED',
          retryable: known?.retryable ?? true,
        })
        checkpoint(appRoot, op, status === 'cancelled' ? 'completed' : op.stage, status)
      }
      try {
        // begin 不被取消信号截断，避免取消与服务器稍后才收到的封口请求交错。
        const sealed = await drainStatus(backend, 'change-drain/begin', {
          ownerId,
          policy,
          instanceId,
        })
        leaseId = sealed.leaseId
        check(sealed)
        signal.throwIfAborted()
        op.processHandoff.changeGateOwnerId = ownerId
        checkpoint(appRoot, op, 'draining_and_preparing')
        recorded = true
        const branches = [
          stage().catch(error => failBranch(materialStage, error)),
          waitForDrain(inspect, signal).catch(error => failBranch('change-drain', error)),
        ] as const
        const [installer] = await Promise.all(branches).catch(async error => {
          abort.abort(error)
          await Promise.allSettled(branches)
          throw error
        })
        failedStage = 'candidate.verify'
        if (
          !op.candidate?.venvDir ||
          (update && !hasInstalledVersion(appRoot, input.currentVersion)) ||
          !statSync(join(appRoot, op.candidate.venvDir), {
            throwIfNoEntry: false,
          })?.isDirectory() ||
          'sha256:' + (await sha256(installer)) !== op.candidate.installerSha256 ||
          !op.lock ||
          (await sha256(join(appRoot, op.lock.path))) !== op.lock.sha256
        )
          throw new Error('安装程序、升级锁或候选已发生变化，请重新准备')
        failedStage = 'change-drain'
        const final = await inspect()
        signal.throwIfAborted()
        if (!final.isDrained) throw new Error('尚有任务未完成收尾')
        op.processHandoff.oldBackend = {
          pid,
          startedAt,
          exitReason: 'update_restart',
          timedResumeFrom: final.timedResumeFrom ?? undefined,
        }
        checkpoint(appRoot, op, 'handoff_pending', 'waiting_handoff')
        actions.closing()
        closing = true
        failedStage = 'close'
        await backend.stopForUpgrade(pid, final.leaseId)
        signal.throwIfAborted()
        failedStage = 'verify-takeover'
        await handoff.verifyTakeover()
        failedStage = 'installer.verify'
        // 关停和刷盘可能持续很久，不能按旧路径运行期间已被替换的可执行文件。
        if ('sha256:' + (await sha256(installer)) !== op.candidate.installerSha256)
          throw new Error('关停期间安装程序已变化，已阻止运行')
        signal.throwIfAborted()
        op.processHandoff.oldBackend.exitedAt = new Date().toISOString()
        checkpoint(appRoot, op, 'handoff_pending', 'waiting_handoff')
        failedStage = 'installer.launch'
        await actions.launch(installer, op.operationId, update && version)
      } catch (error) {
        if (closing && !(error instanceof OperationFailure && error.canSafelyResume)) {
          if (!leaseLost) saveFailure(error, 'needs_repair')
          throw new Error(
            '未完成安装交接，请重启应用后重试：' +
              (error instanceof Error ? error.message : String(error)),
            { cause: error }
          )
        }
        try {
          await resume(backend, ownerId, instanceId, leaseId)
        } catch {
          const failure = new OperationFailure(
            'RESUME_UNCONFIRMED',
            'change-drain/abort',
            false,
            '未能确认后端恢复接单，请重启应用后重试'
          )
          if (!leaseLost) saveFailure(failure, 'needs_repair')
          throw failure
        }
        if (
          recorded &&
          !leaseLost &&
          readJson<StartupOperation>(activeManifest(appRoot))?.operationId === op.operationId
        ) {
          saveFailure(error, 'cancelled')
          // 旧后端已恢复接单。用独立客户端和暂存锁结案，清理未完成时保留记录供启动重试。
          const cleanup = createRuntimeClient(runtime)
          try {
            const pending = await new OperationHandoff(cleanup, dataRoot, op.operationId).settle()
            if (!pending && !leaseLost) archive(appRoot, op)
          } catch (reason) {
            logger.warn('未应用候选待清理', reason)
          } finally {
            await cleanup.stop()
          }
        }
        throw error
      }
    } finally {
      signal.removeEventListener('abort', stop)
      await client.stop().finally(unlock)
    }
  }

  private backendUrl() {
    const url = this.backend.getRuntimeApiEndpoints()?.local
    if (!url) throw new Error('本机后端尚未就绪')
    return url
  }
}
