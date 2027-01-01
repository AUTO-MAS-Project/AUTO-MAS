import { existsSync, lstatSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { pauseWindowStateSaves } from '../utils/configFile'
import { readReleaseRegistry } from './runtime/releaseRegistry'
import type { BackendService } from './backendService'
import type { InitializationResult } from './initializationService'
import { installBlockMessage } from './installGuard'
import { isRestartLaunch } from './scheduledWakeup'
import {
  checkStartupVersion,
  consumeInstallFailure,
  readInstalledRelease,
  tag,
} from './installedRelease'
import {
  activeManifest,
  backupDirectories,
  OperationFailure,
  OperationHandoff,
} from './operationHandoffService'
import {
  createRuntimeClient,
  localReleaseSource,
  type RuntimeClient,
  type RuntimeLaunchConfig,
} from './runtime'
import type { StartupRetry } from './runtime/pluginConflictReport'
import {
  resumeCandidate,
  startupSource,
  type ConfirmPlan,
  type StartupProgress,
  readRepairChoices,
  environmentDigest,
  pluginsDigest,
  planCandidate,
  queryStartupRelease,
} from './startupCandidate'
import { getLogger } from './logger'
import {
  addSkippedCommit,
  archive,
  checkpoint,
  commitPattern,
  matchesRelease,
  newOperation,
  operationPattern,
  readJson,
  readOperation,
  readLifecycleReceipt,
  readSkippedCommits,
  writeJson,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'
import { readStartupConflictReport } from './startupRecovery'
import { startupStep, type StartupRetries } from './startupRetry'
import { outsideStartupOperation } from './startupHardware/monitor'
import { isOperationOwnerAlive } from './updateStaging'

const HOT_UPDATE_ABANDONED = Symbol('hot-update-abandoned')

function isFresh(config: RuntimeLaunchConfig, capabilities?: readonly string[]) {
  if (existsSync(join(config.appRoot, 'runtime/environment/venv'))) return false
  // 卸载后可能仅保留用户数据。没有旧源码、环境、初始化版本和插件登记时，
  // 按完整预置重建，Runtime 仍须在非空数据根执行停稳备份。
  if (
    !existsSync(join(config.appRoot, 'repo')) &&
    !existsSync(join(config.dataRoot, 'config/plugin_registry.yaml'))
  )
    return true
  return backupDirectories(capabilities).every(name => {
    const dir = join(config.dataRoot, name)
    return (
      !existsSync(dir) ||
      readdirSync(dir).every(file => name === 'config' && file === 'frontend_config.json')
    )
  })
}

function matches(
  op: StartupOperation,
  installed: Awaited<ReturnType<typeof readInstalledRelease>>,
  version: string,
  initialized?: string
) {
  const { target, kind } = op
  if (target.appVersion !== version) return false
  if (kind === 'full_upgrade' || kind === 'first_run') {
    if (!installed.release || !matchesRelease(op, installed.release)) return false
    if (kind === 'first_run')
      return op.rebuildFromRegistry
        ? (target.lastSuccessfulAppVersion ?? undefined) === initialized
        : !initialized
    if (op.stage === 'handoff_pending' && op.status === 'waiting_handoff')
      return installed.kind === 'handoff'
    return target.originAppVersion === initialized && op.baseline.appVersion === initialized
  }
  if (kind === 'same_sdk_hot_update' || kind === 'online_plugin_batch')
    return (
      initialized === version &&
      op.baseline.appVersion === version &&
      !!target.targetSourceCommit &&
      commitPattern.test(target.targetSourceCommit) &&
      (kind !== 'same_sdk_hot_update' ||
        (target.sdkVersion === op.baseline.sdkVersion &&
          target.originAppVersion === version &&
          (op.candidate?.stagedSourceDir === 'runtime/candidates/' + op.operationId + '/repo' ||
            (!op.candidate && beforeSwap(op)))))
    )
  return (
    op.baseline.appVersion === version &&
    (target.originAppVersion ?? version) === (initialized ?? version)
  )
}

const onlineReadyToSwap = (op: StartupOperation) => op.stage === 'swapping'

// 从登记重建时，只有换入步骤需要首装语义。跨版本恢复仍须保留新 SDK 并核验同批数据。
function recoveryKind(op: StartupOperation) {
  if (op.preservedPrevious || (op.kind === 'online_plugin_batch' && op.backup.lifecycle))
    return op.kind
  if (!op.candidate || op.backup.backupId !== op.operationId) return
  if (
    op.kind === 'full_upgrade' ||
    (op.rebuildFromRegistry &&
      op.target.originAppVersion &&
      op.target.originAppVersion !== op.target.appVersion)
  )
    return 'full_upgrade'
  if (op.replacedRevoked) return op.kind
}

function beforeSwap(op: StartupOperation) {
  return ['preparing', 'draining_and_preparing', 'handoff_pending', 'backing_up'].includes(op.stage)
}

// 目录被占用时可能无法核验内容。只报告已观察到的位置，不据此续做或删除。
function describeUnverifiedSwap(root: string, op: StartupOperation) {
  const location = (part: 'venv' | 'repo') => {
    const dirs = [
      [part === 'venv' ? 'runtime/environment/venv' : 'repo', '正式'],
      ['runtime/previous/' + op.operationId + '/' + part, '旧副本'],
      ['runtime/candidates/' + op.operationId + '/' + part, '候选'],
    ] as const
    try {
      return (
        dirs
          .filter(([name]) => lstatSync(join(root, name), { throwIfNoEntry: false })?.isDirectory())
          .map(([, label]) => label)
          .join('、') || '未找到'
      )
    } catch {
      return '无法读取'
    }
  }
  return (
    '环境目录（' +
    location('venv') +
    '），源码目录（' +
    location('repo') +
    '）。现场未核清，保持阻断。解除占用后重试复核原方案'
  )
}

function rememberFailure(op: StartupOperation, error: unknown) {
  const evidence = op.failureEvidence
  evidence.revokedPackages = Object.entries(evidence.excludedVersions).flatMap(
    ([packageName, versions]) => versions.map(version => ({ packageName, version }))
  )
  if (evidence.outcome === 'none')
    evidence.outcome = beforeSwap(op)
      ? 'prepare_failed'
      : op.stage === 'swapping'
        ? 'swap_failed'
        : 'startup_failed'
  if (error instanceof OperationFailure) {
    evidence.failedStage = error.failedStage
    evidence.code = error.code
    evidence.retryable = error.retryable
  } else {
    evidence.failedStage = op.stage
    evidence.code = 'STARTUP_HANDOFF_FAILED'
    evidence.retryable = true
  }
}

type Backend = Pick<
  BackendService,
  'startForHandoff' | 'activateAfterHandoff' | 'stopForHandoff' | 'getStatus'
>

/** 整个启动尝试只持有一份 active.json。Runtime 独占候选、备份和目录换入。 */
export class StartupHandoff {
  private readonly controller = new AbortController()
  private pendingDiscard?: string
  readonly installNotice: Pick<InitializationResult, 'installLaunchFailed' | 'installCheckFailed'> =
    {}

  constructor(
    private readonly config: RuntimeLaunchConfig,
    private readonly backend: Backend,
    private readonly confirm: ConfirmPlan,
    private readonly retries?: StartupRetries
  ) {}

  cancel() {
    this.controller.abort()
  }

  // 只在启动退出时处理本次失败的尝试。重取租约后复读记录，避免删除后续进程接管的材料。
  async discardOnExit() {
    const id = this.pendingDiscard
    if (!id) return
    const { appRoot, dataRoot } = this.config
    const client = this.client()
    try {
      let lost = false
      const unlock = await client.acquireOperationLock(() => {
        lost = true
        void client.stop()
      })
      try {
        const op = readOperation(readJson(activeManifest(appRoot)))
        if (
          lost ||
          !op ||
          op.operationId !== id ||
          op.status !== 'needs_repair' ||
          op.backup.lifecycle ||
          !beforeSwap(op) ||
          op.processHandoff.owner.pid !== process.pid
        )
          return
        await new OperationHandoff(client, dataRoot, id).discardCandidate()
        if (lost) return
        op.candidate = null
        if (op.kind !== 'online_plugin_batch') {
          op.userDecisions.confirmedAt = null
          delete op.userDecisions.confirmedPlan
          op.lock = null
        }
        await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
        this.pendingDiscard = undefined
      } finally {
        await unlock()
      }
    } finally {
      await client.stop()
    }
  }

  private client() {
    const { appRoot, dataRoot, runtimePath } = this.config
    if (!runtimePath) throw new Error('找不到随包 Runtime，请重新安装')
    return createRuntimeClient({ appRoot, dataRoot, runtimePath })
  }

  private checkpoint(...args: Parameters<typeof checkpoint>) {
    const signal = this.controller.signal
    // 取消时仍须完成原有的落盘收尾。仅重试写入本身，不重放刚完成的备份、换入或放行。
    if (signal.aborted) return checkpoint(...args)
    return startupStep(this.retries, signal, 'operation.checkpoint', () => checkpoint(...args))
  }

  private verifyTakeover(handoff: OperationHandoff) {
    return startupStep(this.retries, this.controller.signal, 'verify-takeover', () =>
      handoff.verifyTakeover()
    )
  }

  private async boot(op: StartupOperation, progress: (message: string) => void) {
    this.controller.signal.throwIfAborted()
    const { dataRoot } = this.config
    const old = op.processHandoff.oldBackend
    progress(
      op.stage === 'rolling_back'
        ? '正在恢复旧环境并验证业务'
        : '正在验证插件加载、配置迁移和业务启动'
    )
    const start = () =>
      this.backend.startForHandoff(
        {
          AUTO_MAS_OPERATION_ID: op.operationId || undefined,
          AUTO_MAS_DATA_ROOT: dataRoot,
          AUTO_MAS_START_REASON:
            old?.exitReason === 'update_restart'
              ? 'update_restart'
              : old && old.exitReason !== 'normal'
                ? 'restart'
                : 'normal',
          AUTO_MAS_TIMED_RESUME_FROM: old?.timedResumeFrom,
        },
        true,
        {
          expectedCommit:
            op.stage === 'rolling_back' ? op.baseline.sourceCommit : op.target.targetSourceCommit,
          onProgress: progress,
        }
      )
    let result = await start()
    const context = result.runtimeFailure
    // 只允许在监督器确认未放行业务且已经退出时重启一次。业务迁移失败走原恢复流程。
    if (
      this.retries &&
      !result.success &&
      !result.businessFailure &&
      result.retryable &&
      (result.code === 'BACKEND_SPAWN_FAILED' || result.code === 'BACKEND_EXITED_BEFORE_READY') &&
      context?.processExited === true &&
      context.businessDeferred &&
      !context.activationRequested &&
      // Windows 明确报告错误码时，只允许共享冲突、锁冲突或资源繁忙。
      (context.windowsError === undefined || [32, 33, 170].includes(context.windowsError)) &&
      !this.backend.getStatus().isRunning &&
      (await this.retries.wait('process', 'backend', 0, this.controller.signal)) &&
      !this.backend.getStatus().isRunning
    ) {
      result = await start()
    }
    if (!result.success) {
      const failure = result.businessFailure
      op.failureEvidence.missingPackages = failure?.missingPackages
      throw new OperationFailure(
        failure?.code ?? result.code ?? 'BUSINESS_START_FAILED',
        failure?.stage ?? 'business_start',
        result.retryable ?? true,
        failure?.message || result.error || '后端未就绪'
      )
    }
  }

  private async recover(
    op: StartupOperation,
    handoff: OperationHandoff,
    progress: (message: string) => void
  ) {
    const { appRoot } = this.config
    // 失败提交与回退结果独立。即使旧环境无法恢复，也不能再次自动选择该提交。
    if (op.kind === 'same_sdk_hot_update' && op.target.targetSourceCommit)
      addSkippedCommit(appRoot, op.target.targetSourceCommit)
    if (this.backend.getStatus().isRunning) await this.backend.stopForHandoff()
    // 没有旧环境的跨版本重建也交给 Runtime 按整包策略恢复，不能换回旧插件。
    const kind = recoveryKind(op)
    if (!kind) throw new Error('缺少可核验的恢复记录')
    op.kind = kind
    // 读取原批次保存的旧版本。换入后的登记可能已被删除或改写。
    const oldPins =
      op.rollbackPins ??
      op.failureEvidence.choices?.flatMap(p =>
        p.installedVersion ? [{ packageName: p.packageName, version: p.installedVersion }] : []
      )
    if (op.kind !== 'full_upgrade' && !op.replacedRevoked) {
      const checked = await queryStartupRelease(
        localReleaseSource(this.config),
        op,
        this.controller.signal,
        { requestedInstalls: oldPins, pinsOnly: !!oldPins, retries: this.retries }
      ).catch(async error => {
        if (this.controller.signal.aborted || op.failureEvidence.t02YanksStatus !== 'incomplete')
          throw error
        // 仅恢复归档，下一次接管仍须重新核对旧包，不能在未确认安全时启动。
        await this.checkpoint(appRoot, op, 'rolling_back')
        const retained = await handoff.recover()
        if (retained.recoveryResult !== 'retained_current' || retained.dataRestored !== true)
          throw new Error('未能确认仅恢复同批数据')
        op.failureEvidence.dataRestored = true
        await this.checkpoint(appRoot, op)
        throw error
      })
      if (checked.yanksStatus === 'yanked') op.replacedRevoked = true
      else if (checked.yanksStatus !== 'ok')
        throw new OperationFailure(
          'YANK_QUERY_INCOMPLETE',
          'yanks',
          true,
          '尚未确认旧环境的撤包状态'
        )
    }
    const ordinary = op.kind !== 'full_upgrade' && !op.replacedRevoked
    op.backup.restoreRequiredBeforeConfigLoad = ordinary || !!op.backup.lifecycle
    await this.checkpoint(appRoot, op, 'rolling_back')
    const result = await handoff.recover()
    if (
      result.recoveryResult === 'retained_new_sdk_restored_data' ||
      result.recoveryResult === 'retained_current'
    ) {
      op.failureEvidence.dataRestored =
        typeof result.dataRestored === 'boolean' ? result.dataRestored : undefined
      op.failureEvidence.recoveryResult = result.recoveryResult
      return false
    }
    if (op.replacedRevoked || result.recoveryResult !== 'restored_previous')
      throw new Error('未能确认恢复结果')
    if (op.kind === 'same_sdk_hot_update') {
      if (result.skippedCommit !== op.target.targetSourceCommit) throw new Error('恢复提交不匹配')
    }
    // 只有环境和同批数据都已恢复，才按旧注册表复查撤包并启动旧后端。
    op.failureEvidence.lastSuccessfulStage = 'recover'
    op.failureEvidence.dataRestored = true
    op.failureEvidence.recoveryResult = 'restored_previous'
    await this.checkpoint(appRoot, op)
    const metadata = await queryStartupRelease(
      localReleaseSource(this.config),
      op,
      this.controller.signal,
      { retries: this.retries }
    )
    if (metadata.yanksStatus !== 'ok')
      throw new OperationFailure('VERSION_REVOKED', 'yanks', true, '原环境包含撤回版本，请重新求解')
    await this.boot(op, progress)
    return true
  }

  private async settle(
    op: StartupOperation,
    handoff: OperationHandoff,
    client: RuntimeClient,
    version: string,
    restored: boolean,
    verifiedDigest?: string
  ) {
    const { appRoot, dataRoot } = this.config
    this.pendingDiscard = undefined
    const configFile = join(dataRoot, 'config/frontend_config.json')
    const current = tag(version)
    const signal = this.controller.signal
    const digest = restored
      ? undefined
      : (verifiedDigest ?? (await environmentDigest(client, signal, this.retries)))
    const onlineBatch = op.kind === 'online_plugin_batch' && op.pluginBatch
    if (!restored || onlineBatch) {
      try {
        await startupStep(this.retries, signal, 'config.save', () => {
          const latest = readJson<StartupConfig>(configFile) ?? {}
          if (digest) {
            latest.initializedVersion = version
            latest.initializedEnvironment = {
              // 结案编号用于中断恢复。原环境复用时，宿主材料仍归上次实际求解的操作所有。
              operationId: op.operationId,
              hostOperationId: op.candidate
                ? undefined
                : (latest.initializedEnvironment?.hostOperationId ??
                  latest.initializedEnvironment?.operationId),
              hostDigest: op.candidate ? op.hostDigest : latest.initializedEnvironment?.hostDigest,
              catalogDigest: op.catalogDigest,
              appliedNode: op.appliedNode,
              appVersion: current,
              sdkVersion: op.target.sdkVersion,
              sourceCommit: op.target.targetSourceCommit,
              environmentDigest: digest,
              installedPluginsDigest: op.candidate
                ? op.candidate.pluginPins && pluginsDigest(op.candidate.pluginPins)
                : op.baseline.installedPluginsDigest,
              excludedVersions: op.failureEvidence.excludedVersions,
            }
          }

          if (onlineBatch) latest.lastOnlinePluginBatch = { operationId: op.operationId }
          writeJson(configFile, latest)
        })
      } catch (error) {
        if (error instanceof Error) {
          const code = (error as NodeJS.ErrnoException).code
          // 只向持久化记录保留系统错误码，不写入可能含本机路径的原始报错。
          if (typeof code === 'string' && /^E[A-Z0-9]{1,31}$/.test(code)) {
            throw new OperationFailure(code, op.stage, true, error.message)
          }
        }
        throw error
      }
    }
    if (!restored) op.target.lastSuccessfulAppVersion = current
    // 业务已就绪，可以提交环境并清理旧副本。放行确认前保留本笔记录，避免失败被报成整批成功。
    op.activationPending = true
    await this.checkpoint(appRoot, op, 'completed', restored ? 'rolled_back' : 'ready')
    let cleaned = false
    try {
      cleaned = !(await outsideStartupOperation(() => handoff.settle()))
    } catch (error) {
      getLogger('启动接管').warn('业务已就绪，下次启动重试清理已完成的操作', error)
    }
    if (op.pluginBatch) op.pluginBatch.cleanupPending = !cleaned
    await this.backend.activateAfterHandoff()
    delete op.activationPending
    try {
      await this.checkpoint(appRoot, op, op.stage, op.status)
      if (cleaned) archive(appRoot, op)
    } catch (error) {
      getLogger('启动接管').warn('放行后归档未完成，下次启动复核', error)
    }
  }

  private async applyAndBoot(
    op: StartupOperation,
    handoff: OperationHandoff,
    progress: StartupProgress,
    verifiedDigest?: string
  ) {
    const { appRoot } = this.config
    const signal = this.controller.signal
    let restored = false
    let recoveryMessage: string | undefined
    if (op.stage === 'swapping') {
      progress('正在换入已核验的环境与源码')
      const result = await handoff.swap()
      if (result.nextStage === 'preparing' && result.previousParked === true) {
        // 旧版本和候选均撤回。Runtime 已撤下候选且没有重新发布旧环境。
        op.previousParked = true
        op.replacedRevoked = true
        if (op.kind === 'online_plugin_batch') op.kind = 'existing_install_repair'
        op.stage = 'preparing'
        op.candidate = null
        op.lock = null
        op.userDecisions.confirmedAt = null
        delete op.userDecisions.confirmedPlan
        throw new OperationFailure(
          'VERSION_REVOKED',
          'swap',
          true,
          '原版本与候选均已撤回，已隔离并停止启动，请重新求解或选择卸载'
        )
      }
      delete op.previousParked
      if (
        typeof result.environmentDigest === 'string' &&
        /^sha256:[0-9a-f]{64}$/.test(result.environmentDigest)
      )
        verifiedDigest = result.environmentDigest
      op.failureEvidence.lastSuccessfulStage = 'swap'
      op.preservedPrevious = result.preservedPrevious ?? null
      await this.checkpoint(appRoot, op, 'verifying_boot')
    } else if (op.stage === 'verifying_boot' || op.stage === 'rolling_back') {
      restored = await this.recover(op, handoff, progress)
      if (!restored) throw new Error('已保留当前环境，请重新求解或调整卸载项')
      recoveryMessage = '上次启动未完成'
    }
    if (!restored) {
      if (op.stage !== 'verifying_boot') await this.checkpoint(appRoot, op, 'verifying_boot')
      try {
        await this.boot(op, progress)
      } catch (error) {
        rememberFailure(op, error)
        op.failureEvidence.initialFailure = {
          stage: op.failureEvidence.failedStage!,
          code: op.failureEvidence.code!,
        }
        if (signal.aborted || !recoveryKind(op) || !(await this.recover(op, handoff, progress)))
          throw error
        recoveryMessage = error instanceof Error ? error.message : '业务启动失败'
        restored = true
      }
    }
    signal.throwIfAborted()
    return { restored, recoveryMessage, verifiedDigest }
  }

  private async stopAfterHandoffFailure() {
    try {
      if (this.backend.getStatus().isRunning) await this.backend.stopForHandoff()
    } catch (cleanupError) {
      getLogger('启动接管').warn('启动失败后未能确认后端已停止，保留原始失败记录', cleanupError)
    }
  }

  private async recordHandoffFailure(
    op: StartupOperation,
    client: RuntimeClient,
    error: unknown,
    rememberExitCleanup?: () => void
  ) {
    const { appRoot } = this.config
    const { signal } = this.controller
    if (
      op.stage === 'rolling_back' &&
      op.failureEvidence.recoveryResult !== 'retained_current' &&
      op.failureEvidence.recoveryResult !== 'retained_new_sdk_restored_data' &&
      op.failureEvidence.recoveryResult !== 'restored_previous'
    )
      op.failureEvidence.recoveryResult = 'repair_required'
    rememberFailure(op, error)
    if (
      op.stage === 'swapping' &&
      error instanceof OperationFailure &&
      (error.failedStage === 'swap' || error.failedStage === 'verify-takeover')
    ) {
      // Runtime 仅在确认目录未动或已撤销移动后返回这两种可重试错误。
      if (error.code === 'BACKUP_INVALID_BEFORE_SWAP') op.stage = 'backing_up'
      if (error.code === 'VERSION_REVOKED' && error.retryable) {
        op.stage = 'preparing'
        op.candidate = null
        op.lock = null
        op.userDecisions.confirmedAt = null
      }
    }
    await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
    // 复用现役环境的首次故障由上面的 checkpoint 分配操作号。
    const handoff = new OperationHandoff(client, this.config.dataRoot, op.operationId)
    if (
      op.stage === 'swapping' &&
      !signal.aborted &&
      op.failureEvidence.t02YanksStatus !== 'incomplete'
    ) {
      try {
        const inspected = await handoff.verifyTakeover()
        const labels: Record<string, string> = {
          pending: '未移动',
          previous_saved: '旧目录已移出',
          installed: '已换入',
        }
        const describe = (state: unknown) => labels[String(state)] ?? '无需换入'
        op.failureEvidence.swapState =
          '环境' +
          describe(inspected.venvState) +
          '，源码' +
          describe(inspected.sourceState) +
          '，备份及撤包已复核。' +
          (inspected.nextStep === 'replan' ? '重试将重新求解' : '重试将续做原方案')
        if (inspected.nextStep === 'replan' && op.kind !== 'online_plugin_batch')
          op.stage = 'preparing'
      } catch {
        op.failureEvidence.swapState = describeUnverifiedSwap(appRoot, op)
      }
      await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
    }
    rememberExitCleanup?.()
    if (op.stage === 'verifying_boot' && !recoveryKind(op) && !signal.aborted) {
      try {
        op.failureEvidence.backup = await handoff.latestBackup()
        await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
      } catch (backupError) {
        getLogger('启动接管').warn('不可用的历史数据备份', backupError)
      }
    }
    const evidence = op.failureEvidence
    const retained =
      evidence.recoveryResult === 'retained_current' ||
      evidence.recoveryResult === 'retained_new_sdk_restored_data'
    const changedEnvironment =
      retained || evidence.recoveryResult === 'restored_previous' || op.previousParked
    const needsChoices =
      retained || evidence.code === 'VERSION_REVOKED' || evidence.outcome === 'query_incomplete'
    if (
      !signal.aborted &&
      op.stage !== 'swapping' &&
      needsChoices &&
      (changedEnvironment || op.kind === 'online_plugin_batch')
    ) {
      delete evidence.choices
      try {
        evidence.choices = await readRepairChoices(this.config, op, signal)
      } catch (readError) {
        getLogger('启动接管').warn('读取当前可卸载插件失败', readError)
      }
      signal.throwIfAborted()
      await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
    }
  }

  /** 在线编排已经持有操作锁，并独立证明了原后端已停机。 */
  async completeOnline(
    op: StartupOperation,
    client: RuntimeClient,
    version: string,
    progress: StartupProgress
  ) {
    if (
      op.kind !== 'online_plugin_batch' ||
      (!onlineReadyToSwap(op) && !(op.backup.lifecycle && op.stage === 'rolling_back'))
    )
      throw new Error('在线批次尚未满足换入条件')
    const { dataRoot } = this.config
    const handoff = new OperationHandoff(client, dataRoot, op.operationId)
    try {
      const result = await this.applyAndBoot(op, handoff, progress)
      await this.settle(op, handoff, client, version, result.restored, result.verifiedDigest)
    } catch (error) {
      await this.stopAfterHandoffFailure()
      if (this.controller.signal.aborted || op.stage === 'completed') throw error
      await this.recordHandoffFailure(op, client, error)
      throw error
    }
  }

  async run(
    version: string,
    initialized: string | undefined,
    progress: StartupProgress,
    retry?: StartupRetry
  ): Promise<InitializationResult> {
    delete this.installNotice.installLaunchFailed
    delete this.installNotice.installCheckFailed
    const result = await this.attempt(version, initialized, progress, retry)
    if (result !== HOT_UPDATE_ABANDONED) return { ...result, ...this.installNotice }
    // 热更记录已结案归档，按现役环境重新走一次启动检查。
    const fallback = await this.attempt(version, initialized, progress)
    if (fallback === HOT_UPDATE_ABANDONED) throw new Error('未能放弃本次后端热更，请重试')
    return { ...fallback, ...this.installNotice }
  }

  private async attempt(
    version: string,
    initialized: string | undefined,
    progress: StartupProgress,
    retry?: StartupRetry
  ): Promise<InitializationResult | typeof HOT_UPDATE_ABANDONED> {
    const { appRoot, dataRoot } = this.config
    this.pendingDiscard = undefined
    const configFile = join(dataRoot, 'config/frontend_config.json')
    const signal = this.controller.signal
    const checkInstallation = async () => {
      const blocked = await installBlockMessage(appRoot)
      if (blocked) throw new Error(blocked)
    }
    // 安装程序可能正在替换 Runtime，启动租约进程前先检查一次。
    await checkInstallation()
    const client = this.client()
    let lostLock = false
    const unlock = await startupStep(this.retries, signal, 'operation.lease', () =>
      client.acquireOperationLock(() => {
        lostLock = true
        this.cancel()
      })
    )
    let resumeWindowState: ReturnType<typeof pauseWindowStateSaves> | undefined
    try {
      // 前一持锁方可能刚提交了新版本或撤包清单。接管决策只用拿到锁后读到的配置。
      let saved =
        (await startupStep(this.retries, signal, 'config', () =>
          readJson<StartupConfig>(configFile)
        )) ?? {}
      initialized = saved.initializedVersion || initialized
      checkStartupVersion(version, initialized)
      await checkInstallation()
      const installed = await startupStep(this.retries, signal, 'installed.release', () =>
        readInstalledRelease(appRoot, version, initialized)
      )
      const current = tag(version)
      const origin = initialized && tag(initialized)
      const active = readOperation(installed.record)
      // 续做已开始的换入或恢复时，之前的备份仍须复核。普通预检和下载期间照常保存。
      if (
        active &&
        active.stage !== 'completed' &&
        (!beforeSwap(active) || active.backup.lifecycle || active.stage === 'backing_up')
      ) {
        resumeWindowState = pauseWindowStateSaves(configFile)
      }
      // op 与 active 是同一对象，换入后会改写 stage；单独留存本轮接管时的阶段。
      const entryStage = active?.stage
      // 后台热更在联机预检完成前被中断时，只有已验证源的准备记录，没有可接管的求解材料。
      // 已准备过的记录（含旧版仅凭锁恢复的记录）仍需按原校验失败处理。
      const interruptedHotPreparation =
        active?.kind === 'same_sdk_hot_update' &&
        entryStage === 'preparing' &&
        (active.status === 'waiting_handoff' ||
          (active.status === 'needs_repair' &&
            active.failureEvidence.code === 'TARGET_HOST_METADATA_MISSING' &&
            active.failureEvidence.failedStage === 'candidate.input')) &&
        active.hostDigest === undefined &&
        active.lock === null &&
        active.candidate === null &&
        active.preservedPrevious === null &&
        active.backup.executor === 'none' &&
        active.backup.verifiedAtStop === 'pending' &&
        !active.backup.lifecycle
      if (active && (await isOperationOwnerAlive(active.processHandoff.owner, client)))
        throw new Error('上次操作仍由另一个进程持有，请退出旧版后重试')
      if (
        retry &&
        (!active ||
          active.stage === 'swapping' ||
          retry.operationId !== active.operationId ||
          active.status !== 'needs_repair' ||
          !Array.isArray(retry.uninstalls) ||
          !retry.uninstalls.every(
            name =>
              typeof name === 'string' &&
              active.failureEvidence.choices?.some(item => item.pluginName === name)
          ) ||
          (retry.restoreBackupId !== undefined &&
            (typeof retry.restoreBackupId !== 'string' ||
              !retry.restoreBackupId ||
              retry.uninstalls.length > 0)))
      )
        throw new Error('修复记录已变化，请重新打开应用')
      signal.throwIfAborted()
      // 提示属于安装交接，与后续是否进入修复无关。必须在换号或归档之前按原编号消费。
      const notice = await consumeInstallFailure(
        appRoot,
        version,
        active?.operationId,
        active?.kind === 'full_upgrade' ? active.target.appVersion : undefined
      )
      if (notice === 'launch') this.installNotice.installLaunchFailed = true
      else if (notice) this.installNotice.installCheckFailed = true
      const rememberRepreview = (op: StartupOperation) => {
        if (!op.pluginBatch) return
        const latest = readJson<StartupConfig>(configFile) ?? {}
        latest.lastOnlinePluginBatch = { operationId: op.operationId, repreview: true }
        writeJson(configFile, latest)
      }
      const discardUnapplied = async (stale: StartupOperation) => {
        if (
          stale.backup.lifecycle ||
          !beforeSwap(stale) ||
          stale.previousParked ||
          stale.preservedPrevious ||
          lostLock
        )
          throw new Error('候选归属尚未确认，已保留原记录')
        const handoff = new OperationHandoff(client, dataRoot, stale.operationId)
        if (stale.processHandoff.oldBackend) await this.verifyTakeover(handoff)
        signal.throwIfAborted()
        if (stale.kind === 'online_plugin_batch') rememberRepreview(stale)
        if (existsSync(join(appRoot, 'runtime/candidates', stale.operationId))) {
          await this.checkpoint(
            appRoot,
            { ...stale, processHandoff: { ...stale.processHandoff } },
            stale.stage,
            'needs_repair'
          )
          await handoff.discardCandidate()
          signal.throwIfAborted()
          // 归档保留原操作和选择。清理后即使此处中断，接管也会重新核对候选。
          writeJson(activeManifest(appRoot), stale)
        }
        archive(appRoot, stale)
      }
      const success = async (): Promise<InitializationResult> => {
        // 多次重试可能已经换了启动操作号。放行成功后也要核对原在线批次的结案记录。
        const pendingId = active?.activationPending
          ? active.operationId
          : saved.lastOnlinePluginBatch?.operationId
        if (pendingId && operationPattern.test(pendingId)) {
          try {
            const history = join(dirname(activeManifest(appRoot)), 'history', pendingId + '.json')
            const archived = readOperation(readJson(history))
            if (archived?.activationPending && archived.operationId === pendingId) {
              delete archived.activationPending
              writeJson(history, archived)
            }
          } catch (error) {
            getLogger('启动接管').warn('业务已放行，未能更新上次交接记录', error)
          }
        }
        return {
          success: true,
          completedStages: ['backend'],
        }
      }
      const stop = () => void client.stop().catch(() => {})
      signal.addEventListener('abort', stop, { once: true })
      try {
        let op = active
        // 配置和操作记录分两次原子写入。成功配置已发布时只补结案，不回滚已就绪的环境。
        const ready = saved.initializedEnvironment
        if (
          op?.stage === 'verifying_boot' &&
          origin === current &&
          op.target.appVersion === current &&
          ready?.appVersion === current &&
          ready.sourceCommit === op.target.targetSourceCommit &&
          ready.sdkVersion === op.target.sdkVersion &&
          (ready.operationId === op.operationId ||
            (!ready.operationId &&
              (op.kind === 'first_run' || op.kind === 'full_upgrade') &&
              op.target.originAppVersion !== current &&
              installed.release &&
              matchesRelease(op, installed.release)))
        ) {
          if (ready.environmentDigest !== (await environmentDigest(client, signal, this.retries)))
            throw new Error('已提交环境摘要发生变化，请保留现场并修复')
          if (!ready.operationId) {
            ready.operationId = op.operationId
            writeJson(configFile, saved)
          }
          op.target.lastSuccessfulAppVersion = current
          op.activationPending = true
          await this.checkpoint(appRoot, op, 'completed', 'ready')
        }
        if (
          op?.stage === 'rolling_back' &&
          op.status === 'needs_repair' &&
          op.failureEvidence.recoveryResult === 'restored_previous'
        ) {
          // 旧版本也未能通过复查或业务启动，本次按已恢复环境进入修复。
          if (op.kind === 'online_plugin_batch' && op.pluginBatch) {
            // 还原覆盖了前端配置。保留原批次编号，直到修复后的业务真正放行。
            op.activationPending = true
            saved.lastOnlinePluginBatch = { operationId: op.operationId }
            writeJson(configFile, saved)
          }
          await this.checkpoint(appRoot, op, 'completed', 'rolled_back')
        }
        if (
          op?.stage === 'rolling_back' &&
          (op.failureEvidence.recoveryResult === 'retained_new_sdk_restored_data' ||
            op.failureEvidence.recoveryResult === 'retained_current')
        ) {
          if (op.target.appVersion !== current) throw new Error('待修复环境与安装版本不匹配')
          // 新一轮备份、换入不能覆盖上次的 previous 和归档。先保存历史，再原子发布新记录。
          const prior = op
          const next = newOperation(
            current,
            origin,
            installed.release,
            false,
            prior.failureEvidence.excludedVersions,
            false,
            unlock.capabilities
          )
          next.retainedOperations = [...(prior.retainedOperations ?? []), prior.operationId]
          next.target.originAppVersion = prior.target.originAppVersion
          next.userDecisions.confirmedUninstalls = prior.userDecisions.confirmedUninstalls
          writeJson(
            join(dirname(activeManifest(appRoot)), 'history', prior.operationId + '.json'),
            prior
          )
          await this.checkpoint(appRoot, next)
          op = next
        }
        if (op?.stage === 'completed' && op.activationPending) {
          // 原始决定已提交。不能改走普通启动或再做换入，失败也不得回退。
          const restored = op.status === 'rolled_back'
          const digest = restored ? op.baseline.environmentDigest : ready?.environmentDigest
          if (
            (!restored && (op.status !== 'ready' || ready?.operationId !== op.operationId)) ||
            (restored ? op.baseline.appVersion : ready?.appVersion) !== current ||
            !digest ||
            digest !== (await environmentDigest(client, signal, this.retries))
          )
            throw new Error('待放行环境与已提交记录不匹配，未启动自动业务')
          const metadata = await queryStartupRelease(localReleaseSource(this.config), op, signal, {
            retries: this.retries,
          })
          if (metadata.yanksStatus !== 'ok') throw new Error('待放行环境的撤包状态未通过验证')
          const committed = new OperationHandoff(client, dataRoot, op.operationId)
          try {
            await this.checkpoint(appRoot, op, 'completed', op.status)
            await this.boot(
              { ...op, stage: restored ? 'rolling_back' : 'verifying_boot' },
              progress
            )
            await this.backend.activateAfterHandoff()
          } catch (error) {
            await this.stopAfterHandoffFailure()
            return {
              success: false,
              completedStages: [],
              failedStage: 'backend',
              code: 'ACTIVATION_UNCONFIRMED',
              error: error instanceof Error ? error.message : '待放行实例未就绪',
              retryable: true,
              remediation: ['retry', 'open-log'],
            }
          }
          delete op.activationPending
          await this.checkpoint(appRoot, op, 'completed', op.status)
          const pending = await committed.settle().catch(() => true)
          if (op.pluginBatch) op.pluginBatch.cleanupPending = pending
          await this.checkpoint(appRoot, op, 'completed', op.status)
          if (!pending) archive(appRoot, op)
          return await success()
        }
        if (op?.stage === 'completed') {
          if (await new OperationHandoff(client, dataRoot, op.operationId).settle())
            throw new Error('尚未完成上次操作清理，请重试')
          if (op.pluginBatch?.cleanupPending) {
            delete op.pluginBatch.cleanupPending
            await this.checkpoint(appRoot, op, 'completed', op.status)
          }
          archive(appRoot, op)
          op = undefined
        }
        if (
          op?.kind === 'same_sdk_hot_update' &&
          beforeSwap(op) &&
          !op.baseline.sdkVersion &&
          !op.target.sdkVersion &&
          ready?.appVersion === current &&
          ready.sdkVersion
        ) {
          op.target.sdkVersion = op.baseline.sdkVersion = ready.sdkVersion
        }
        if (op && !matches(op, installed, current, origin)) {
          if (!beforeSwap(op) || retry || op.previousParked || op.preservedPrevious)
            throw new Error('交接目标与实际安装不符，已保留原操作和候选')
          // 安装器可能被直接运行。旧候选和卸载选择都不能用于新目标。
          await discardUnapplied(op)
          op = undefined
        }
        if (op?.kind === 'same_sdk_hot_update' && beforeSwap(op) && op.target.targetSourceCommit) {
          if (readSkippedCommits(appRoot).includes(op.target.targetSourceCommit)) {
            await discardUnapplied(op)
            op = undefined
          } else if (op.processHandoff.oldBackend) {
            // 交接记录可能跨越一次正常关机。只有实际重新拉起的进程带有重启标记。
            op.processHandoff.oldBackend.exitReason = isRestartLaunch(process.argv)
              ? 'restart'
              : 'normal'
          }
        }
        // 执行意图持久化后不能重放旧实例钩子，也不能将未完成拆卸当作可丢弃的预览。
        if (op?.kind === 'online_plugin_batch' && op.backup.lifecycle && beforeSwap(op)) {
          const pending = new OperationHandoff(client, dataRoot, op.operationId)
          await this.verifyTakeover(pending)
          let receipt
          try {
            receipt = readLifecycleReceipt(appRoot, op)
          } catch (error) {
            op.failureEvidence.failedStage = 'lifecycle'
            op.failureEvidence.code = 'LIFECYCLE_RECEIPT_INVALID'
            await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
            throw error
          }
          if (receipt.phase === 'prepared') {
            rememberRepreview(op)
            await this.checkpoint(appRoot, op, 'completed', 'cancelled')
            if (await pending.settle()) throw new Error('未执行的候选仍在清理，请重试')
            archive(appRoot, op)
            op = undefined
          } else {
            op.failureEvidence.failedStage ??= 'lifecycle'
            op.failureEvidence.code ??= 'LIFECYCLE_INTERRUPTED'
            op.pluginBatch!.lifecycleError = receipt.error
            op.pluginBatch!.results = receipt.items
            op.pluginBatch!.cleanupErrors = receipt.cleanupErrors
            if (receipt.postDigest) op.backup.postDigest = receipt.postDigest
            await this.checkpoint(appRoot, op, 'rolling_back')
          }
        }
        // 未确认或未生成锁的在线批次无法还原用户意图。退回重新预览，按旧环境重检。
        if (
          op?.kind === 'online_plugin_batch' &&
          beforeSwap(op) &&
          (!op.lock ||
            !op.userDecisions.confirmedAt ||
            !op.processHandoff.oldBackend ||
            (op.pluginBatch &&
              (op.backup.executor !== 'python_online' ||
                (saved.lastOnlinePluginBatch?.repreview &&
                  saved.lastOnlinePluginBatch.operationId === op.operationId))))
        ) {
          await discardUnapplied(op)
          op = undefined
        }
        const probe =
          (!active || active.status === 'ready') &&
          current === origin &&
          !!saved.initializedEnvironment
        if (!op) {
          if (!installed.release && (!origin || origin !== current))
            throw new Error('缺少与实际安装版本匹配的发行清单，请重新运行完整安装程序')
          const fresh = !origin && isFresh(this.config, unlock.capabilities)
          let rebuild: string | undefined
          // 没有可回退的目录时仍沿用原升级区间。登记不完整不能当作零插件。
          if (
            !fresh &&
            !existsSync(join(appRoot, 'runtime/environment/venv')) &&
            (!existsSync(join(appRoot, 'repo')) ||
              existsSync(join(dataRoot, 'config/plugin_registry.yaml')))
          ) {
            const registry = await startupStep(this.retries, signal, 'registry', () =>
              readReleaseRegistry(dataRoot)
            ).catch(() => undefined)
            const expected = saved.initializedEnvironment?.installedPluginsDigest
            if (
              !installed.release ||
              !registry ||
              (expected && expected !== pluginsDigest(registry))
            )
              throw new Error(
                '缺少可核对的插件登记或发行材料。请从备份恢复原安装目录后重试，避免遗漏已装插件。'
              )
            rebuild = pluginsDigest(registry)
          }
          op = newOperation(
            current,
            origin,
            installed.release,
            fresh || !!rebuild,
            active?.failureEvidence.excludedVersions ??
              saved.initializedEnvironment?.excludedVersions ??
              {},
            probe && !rebuild,
            unlock.capabilities
          )
          if (rebuild) op.rebuildFromRegistry = rebuild
        }
        // 只读复用检查不分配操作号。准备阶段确认需要换入后才创建交接对象。
        const operation = op
        const handoff = () => new OperationHandoff(client, dataRoot, operation.operationId)
        if (op.kind === 'full_upgrade')
          op.target.targetSourceCommit ??= installed.release?.sourceCommit
        try {
          if (beforeSwap(op) && !retry?.restoreBackupId) {
            const prior = op.userDecisions.confirmedUninstalls
            const selected = retry ? [...new Set(retry.uninstalls)] : prior
            // 在线交接的原生锁只能重放原批次。调整卸载项后必须按现役环境重新求解并确认。
            const needsReplan =
              op.kind === 'online_plugin_batch' &&
              (selected.length !== prior.length ||
                selected.some(name => !prior.includes(name)) ||
                op.failureEvidence.code === 'VERSION_REVOKED')
            if (needsReplan) {
              await this.verifyTakeover(handoff())
              rememberRepreview(op)
              op.kind = 'existing_install_repair'
              op.candidate = null
              op.lock = null
              op.userDecisions.confirmedAt = null
              delete op.userDecisions.confirmedPlan
            }
            op.userDecisions.confirmedUninstalls = selected
            if (retry) {
              op.userDecisions.explicitUninstalls = [...selected]
              op.userDecisions.allowedCascade = Array.isArray(retry.allowedCascade)
                ? retry.allowedCascade.filter(n => typeof n === 'string')
                : []
            }
            if (needsReplan) await this.checkpoint(appRoot, op, 'preparing')
          }
          if (retry?.restoreBackupId) {
            const selected = op.failureEvidence.backup
            if (
              op.stage !== 'verifying_boot' ||
              recoveryKind(op) ||
              !selected ||
              selected.id !== retry.restoreBackupId
            )
              throw new Error('可用备份已变化，请重新核对')
            op.restoreBackupID = selected.id
            op.restoreBackupSHA256 = selected.sha256
            await this.checkpoint(appRoot, op, op.stage, 'needs_repair')
            progress('正在校验并还原历史数据备份')
            await handoff().restoreBackup()
            delete op.restoreBackupID
            delete op.restoreBackupSHA256
            // 还原会替换前端配置，必须从磁盘重新执行版本守卫。
            const recovered = readJson<StartupConfig>(configFile)
            checkStartupVersion(version, recovered?.initializedVersion)
            saved = recovered ?? {}
            if (recovered?.initializedVersion && tag(recovered.initializedVersion) !== current) {
              const next = newOperation(
                current,
                recovered.initializedVersion,
                installed.release,
                false,
                op.failureEvidence.excludedVersions,
                false,
                unlock.capabilities
              )
              next.retainedOperations = op.retainedOperations
              Object.assign(op, next)
            }
          }
          let verifiedDigest: string | undefined
          if (op.stage === 'verifying_boot' && !recoveryKind(op)) {
            // 首装或复用失败没有可回退副本。按已落盘的环境重新核对，不盲目启动。
            op.kind = 'existing_install_repair'
            op.candidate = null
            op.lock = null
            op.stage = 'preparing'
          }
          if (op.stage === 'swapping') {
            // 撤包快照可能在上次中断时未查全。先刷新原方案，再由 Runtime 核对目录。
            const source = startupSource(this.config, op.operationId)
            if (op.kind === 'first_run' && installed.release) source.retained = []
            await queryStartupRelease(source, op, signal, {
              requestedInstalls: op.candidate?.pluginPins,
              retries: this.retries,
            })
            op.failureEvidence.outcome = 'none'
            delete op.failureEvidence.swapState
            await this.checkpoint(appRoot, op)
            try {
              const state = await this.verifyTakeover(handoff())
              if (state.nextStep === 'replan' && op.kind !== 'online_plugin_batch')
                await this.checkpoint(appRoot, op, 'preparing')
            } catch (error) {
              // 只有 swap 能在重新核对旧目录未撤包后，撤销已发生的移动。
              if (!(error instanceof OperationFailure && error.code === 'VERSION_REVOKED'))
                throw error
            }
          }
          if (beforeSwap(op)) {
            op.failureEvidence = {
              outcome: 'none',
              excludedVersions: op.failureEvidence.excludedVersions,
              choices: op.failureEvidence.choices,
              recoveryResult: 'not_needed',
            }
            const resume = op.kind === 'online_plugin_batch'
            let swap = true
            if (resume) {
              if (op.processHandoff.oldBackend && !op.processHandoff.oldBackend.exitedAt) {
                await this.verifyTakeover(handoff())
                op.processHandoff.oldBackend.exitedAt = new Date().toISOString()
                await this.checkpoint(appRoot, op)
              }
              await resumeCandidate(this.config, client, op, signal, progress, this.retries)
            } else {
              if (!probe) await this.checkpoint(appRoot, op, 'preparing')
              const prepare = await planCandidate(
                this.config,
                client,
                op,
                installed.release,
                saved.initializedEnvironment,
                signal,
                progress,
                this.confirm,
                undefined,
                this.retries
              )
              swap = prepare ? await prepare() : false
            }
            signal.throwIfAborted()
            if (!swap) op.failureEvidence.lastSuccessfulStage = 'environment_ready'
            if (!swap && !op.operationId) {
              op.stage = 'verifying_boot'
              await this.boot(op, progress)
              signal.throwIfAborted()
              await this.backend.activateAfterHandoff()
              return await success()
            }
            if (!swap) verifiedDigest = op.baseline.environmentDigest
            if (swap) {
              resumeWindowState ??= pauseWindowStateSaves(configFile)
              await this.checkpoint(appRoot, op, 'backing_up')
              progress('正在确认旧后端已退出并备份数据')
              op.failureEvidence.lastSuccessfulStage = 'candidate_verify'
              op.backup = await handoff().quiescentBackup(op.kind, op.backup.directories)
              op.failureEvidence.lastSuccessfulStage = 'backup_quiescent'
              signal.throwIfAborted()
              await this.checkpoint(appRoot, op, 'swapping')
            }
          }
          const completed = await this.applyAndBoot(op, handoff(), progress, verifiedDigest)
          const { restored, recoveryMessage } = completed
          await this.settle(op, handoff(), client, version, restored, completed.verifiedDigest)
          if (restored) {
            return {
              ...(await success()),
              recoveryKind: op.kind === 'same_sdk_hot_update' ? 'hot' : 'plugins',
              recoveryMessage: recoveryMessage ?? op.failureEvidence.code,
            }
          }
          return await success()
        } catch (error) {
          await this.stopAfterHandoffFailure()
          if (!lostLock && op.stage === 'completed' && op.activationPending)
            return {
              success: false,
              completedStages: [],
              failedStage: 'backend',
              code: 'ACTIVATION_UNCONFIRMED',
              error: '环境已提交，未能确认自动业务放行。请重试启动。',
              retryable: true,
              remediation: ['retry', 'open-log'],
            }
          if (lostLock || op.stage === 'completed' || (signal.aborted && !op.operationId))
            throw error
          // 拒绝方案或 SDK 不兼容时放弃未换入的热更。查询、求解和候选失败留在修复页。
          if (
            op.kind === 'same_sdk_hot_update' &&
            error instanceof OperationFailure &&
            (error.code === 'SDK_VERSION_MISMATCH' ||
              error.code === 'OPERATION_CANCELLED' ||
              (interruptedHotPreparation &&
                error.code === 'TARGET_HOST_METADATA_MISSING' &&
                error.failedStage === 'candidate.input')) &&
            op.stage === 'preparing' &&
            (entryStage === 'preparing' || entryStage === 'handoff_pending') &&
            !op.previousParked &&
            !op.replacedRevoked &&
            !signal.aborted
          ) {
            rememberFailure(op, error)
            getLogger('启动接管').warn('同 SDK 热更未能准备，已放弃并按现役环境启动', error)
            await this.checkpoint(appRoot, op, 'completed', 'cancelled')
            // 已结案的记录由下次启动补做清理，与常规结案的重试路径一致。
            let pending: boolean
            try {
              pending = await handoff().settle()
            } catch (cleanupError) {
              getLogger('启动接管').warn('放弃热更时清理失败，已保留记录', cleanupError)
              throw new Error('已放弃本次后端热更，但候选清理未完成，请重试', {
                cause: cleanupError,
              })
            }
            if (pending) throw new Error('已放弃本次后端热更，但候选清理未完成，请重试')
            archive(appRoot, op)
            return HOT_UPDATE_ABANDONED
          }
          await this.recordHandoffFailure(op, client, error, () => {
            // 补读修复选项可以被用户退出打断，先为已保留的候选登记清理。
            if (
              !lostLock &&
              !op.backup.lifecycle &&
              beforeSwap(op) &&
              existsSync(join(appRoot, 'runtime/candidates', op.operationId))
            )
              this.pendingDiscard = op.operationId
          })
          const report = await readStartupConflictReport(appRoot)
          const message = [
            error instanceof Error ? error.message : String(error),
            op.failureEvidence.swapState,
          ]
            .filter(Boolean)
            .join('。')
          if (report) {
            report.message = message
            if (error instanceof OperationFailure && error.queryIssues)
              report.queryIssues = error.queryIssues
          }
          return {
            success: false,
            completedStages: [],
            failedStage: 'backend',
            error: message,
            code: op.failureEvidence.code,
            retryable: op.failureEvidence.retryable ?? true,
            remediation:
              op.failureEvidence.retryable === false ? ['open-log'] : ['retry', 'open-log'],
            runtimeFailure: { conflictReport: report },
          }
        }
      } finally {
        signal.removeEventListener('abort', stop)
        await client.stop()
      }
    } finally {
      resumeWindowState?.()
      await unlock()
      if (signal.aborted && !lostLock) await this.discardOnExit()
    }
  }
}
