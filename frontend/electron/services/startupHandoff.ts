import { existsSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import type { BackendService } from './backendService'
import type { InitializationResult } from './initializationService'
import { installBlockMessage } from './installGuard'
import { checkStartupVersion, readInstalledRelease, tag } from './installedRelease'
import { activeManifest, OperationFailure, OperationHandoff } from './operationHandoffService'
import {
  createRuntimeClient,
  resolveSolverPython,
  type RuntimeClient,
  type RuntimeLaunchConfig,
} from './runtime'
import type { StartupRetry } from './runtime/pluginConflictReport'
import {
  resumeCandidate,
  prepareSource,
  type ConfirmPlan,
  environmentDigest,
  pluginsDigest,
  prepareStartupCandidate,
  queryStartupRelease,
} from './startupCandidate'
import { getLogger } from './logger'
import {
  archive,
  checkpoint,
  commitPattern,
  matchesRelease,
  newOperation,
  readJson,
  readOperation,
  writeJson,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'
import { readStartupConflictReport } from './startupRecovery'
import { outsideStartupOperation } from './startupHardware/monitor'
import { isOperationOwnerAlive } from './updateStaging'

function isFresh(config: RuntimeLaunchConfig) {
  if (existsSync(join(config.appRoot, 'runtime/environment/venv'))) return false
  return ['config', 'data', 'history'].every(name => {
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
    if (kind === 'first_run') return !initialized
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
            (!op.candidate && op.stage === 'preparing'))))
    )
  return (
    op.baseline.appVersion === version &&
    (target.originAppVersion ?? version) === (initialized ?? version)
  )
}

function beforeSwap(op: StartupOperation) {
  return ['preparing', 'draining_and_preparing', 'handoff_pending', 'backing_up'].includes(op.stage)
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

  constructor(
    private readonly config: RuntimeLaunchConfig,
    private readonly backend: Backend,
    private readonly confirm: ConfirmPlan,
    private readonly onActivated?: () => void
  ) {}

  cancel() {
    this.controller.abort()
  }

  private client() {
    const { appRoot, dataRoot, runtimePath } = this.config
    if (!runtimePath) throw new Error('找不到随包 Runtime，请重新安装')
    return createRuntimeClient({ appRoot, dataRoot, runtimePath })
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
    const result = await this.backend.startForHandoff(
      {
        AUTO_MAS_OPERATION_ID: op.operationId || undefined,
        AUTO_MAS_DATA_ROOT: dataRoot,
        AUTO_MAS_START_REASON:
          old?.exitReason === 'update_restart' ? 'update_restart' : old ? 'restart' : 'normal',
        AUTO_MAS_TIMED_RESUME_FROM: old?.timedResumeFrom,
      },
      true,
      {
        expectedCommit:
          op.stage === 'rolling_back' ? op.baseline.sourceCommit : op.target.targetSourceCommit,
        onProgress: progress,
      }
    )
    if (!result.success) {
      const failure = result.businessFailure
      op.failureEvidence.missingPackages = failure?.missingPackages
      throw new OperationFailure(
        failure?.code ?? result.code ?? 'BUSINESS_START_FAILED',
        failure?.stage ?? 'business_start',
        true,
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
    if (this.backend.getStatus().isRunning) await this.backend.stopForHandoff()
    op.backup.restoreRequiredBeforeConfigLoad = true
    op.failureEvidence.restoreBeforeQuery = op.kind !== 'full_upgrade'
    checkpoint(appRoot, op, 'rolling_back')
    const result = await handoff.recover()
    if (result.recoveryResult === 'retained_new_sdk_restored_data') {
      op.failureEvidence.recoveryResult = result.recoveryResult
      return false
    }
    if (result.recoveryResult !== 'restored_previous' || typeof result.restoreManifest !== 'string')
      throw new Error('未能确认恢复结果')
    if (op.kind === 'same_sdk_hot_update') {
      if (result.skippedCommit !== op.target.targetSourceCommit) throw new Error('恢复提交不匹配')
      const file = join(dirname(activeManifest(appRoot)), 'skipped-commits.json')
      const skipped = readJson<string[]>(file) ?? []
      writeJson(file, [...new Set([...skipped, result.skippedCommit])])
    }
    if (result.dataRestored !== true) throw new Error('Runtime 未确认同批数据已还原')
    op.failureEvidence.recoveryResult = 'restored_previous'
    checkpoint(appRoot, op)
    // 只有还原后的注册表能代表旧环境。撤包或查询失败时转入离线修复。
    const metadata = await queryStartupRelease(
      resolveSolverPython(this.config),
      op,
      this.controller.signal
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
    const configFile = join(dataRoot, 'config/frontend_config.json')
    const current = tag(version)
    if (!restored) {
      const digest = verifiedDigest ?? (await environmentDigest(client))
      const latest = readJson<StartupConfig>(configFile) ?? {}
      latest.initializedVersion = version
      latest.initializedEnvironment = {
        operationId: op.operationId,
        appVersion: current,
        sdkVersion: op.target.sdkVersion,
        sourceCommit: op.target.targetSourceCommit,
        environmentDigest: digest,
        installedPluginsDigest: op.candidate
          ? op.candidate.pluginPins && pluginsDigest(op.candidate.pluginPins)
          : op.baseline.installedPluginsDigest,
        excludedVersions: op.failureEvidence.excludedVersions,
      }
      try {
        writeJson(configFile, latest)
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
      op.target.lastSuccessfulAppVersion = current
    }
    checkpoint(appRoot, op, 'completed', restored ? 'rolled_back' : 'ready')
    await this.backend.activateAfterHandoff()
    this.onActivated?.()
    try {
      if (!(await outsideStartupOperation(() => handoff.settle()))) archive(appRoot, op)
    } catch (error) {
      getLogger('启动接管').warn('业务已就绪，下次启动重试清理已完成的操作', error)
    }
  }

  async run(
    version: string,
    initialized: string | undefined,
    progress: (message: string) => void,
    retry?: StartupRetry
  ): Promise<InitializationResult> {
    const { appRoot, dataRoot } = this.config
    const configFile = join(dataRoot, 'config/frontend_config.json')
    const saved = readJson<StartupConfig>(configFile) ?? {}
    initialized = saved.initializedVersion || initialized
    checkStartupVersion(version, initialized)
    const blocked = await installBlockMessage(appRoot)
    if (blocked) throw new Error(blocked)
    const client = this.client()
    let lostLock = false
    const unlock = await client.acquireOperationLock(() => {
      lostLock = true
      this.cancel()
    })
    const signal = this.controller.signal
    try {
      const installed = await readInstalledRelease(appRoot, version, initialized)
      const current = tag(version)
      const origin = initialized && tag(initialized)
      const active = readOperation(installed.record)
      if (active && (await isOperationOwnerAlive(active.processHandoff.owner)))
        throw new Error('上次操作仍由另一个进程持有，请退出旧版后重试')
      if (
        retry &&
        (!active ||
          active.stage === 'swapping' ||
          retry.operationId !== active.operationId ||
          active.status !== 'needs_repair' ||
          !Array.isArray(retry.uninstalls) ||
          !retry.uninstalls.every(name => typeof name === 'string') ||
          (retry.resolved !== undefined &&
            (!Array.isArray(retry.resolved) ||
              !retry.resolved.every(
                p => typeof p?.packageName === 'string' && typeof p.version === 'string'
              ))))
      )
        throw new Error('修复记录已变化，请重新打开应用')
      signal.throwIfAborted()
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
          op.target.lastSuccessfulAppVersion = current
          checkpoint(appRoot, op, 'completed', 'ready')
        }
        if (
          op?.stage === 'rolling_back' &&
          op.status === 'needs_repair' &&
          op.failureEvidence.recoveryResult === 'restored_previous'
        )
          checkpoint(appRoot, op, 'completed', 'rolled_back')
        if (
          op?.stage === 'completed' ||
          (op?.stage === 'rolling_back' &&
            op.failureEvidence.recoveryResult === 'retained_new_sdk_restored_data')
        ) {
          if (await new OperationHandoff(client, appRoot, dataRoot, op.operationId).settle())
            throw new Error('尚未完成上次操作清理，请重试')
          archive(appRoot, op)
          op = undefined
        }
        if (op && !matches(op, installed, current, origin)) {
          if (
            !beforeSwap(op) ||
            retry ||
            (op.kind === 'same_sdk_hot_update' && op.target.appVersion === current)
          )
            throw new Error('交接目标与实际安装不符，已保留原操作和候选')
          // 安装器可能被直接运行。旧记录原样归档，不能把它的候选或卸载选择用于新目标。
          archive(appRoot, op)
          op = undefined
        }
        if (op?.kind === 'same_sdk_hot_update' && beforeSwap(op) && op.target.targetSourceCommit) {
          const skipped = readJson<string[]>(
            join(dirname(activeManifest(appRoot)), 'skipped-commits.json')
          )
          if (skipped?.includes(op.target.targetSourceCommit)) {
            archive(appRoot, op)
            op = undefined
          }
        }
        // 未确认或未生成锁的在线批次无法还原用户意图。原样归档，保留暂存材料，按旧环境重检。
        if (
          op?.kind === 'online_plugin_batch' &&
          beforeSwap(op) &&
          (!op.lock || !op.userDecisions.confirmedAt || !op.processHandoff.oldBackend)
        ) {
          if (op.processHandoff.oldBackend)
            await new OperationHandoff(client, appRoot, dataRoot, op.operationId).verifyTakeover()
          archive(appRoot, op)
          op = undefined
        }
        const probe =
          (!active || active.status === 'ready') &&
          current === origin &&
          !!saved.initializedEnvironment
        if (!op) {
          if (!installed.release && (!origin || origin !== current))
            throw new Error('缺少与实际安装版本匹配的发行清单，请重新运行完整安装程序')
          op = newOperation(
            current,
            origin,
            installed.release,
            !origin && isFresh(this.config),
            active?.failureEvidence.excludedVersions ??
              saved.initializedEnvironment?.excludedVersions ??
              {},
            probe
          )
        }
        // 只读复用检查不分配操作号。准备阶段确认需要换入后才创建交接对象。
        const operation = op
        const handoff = () => new OperationHandoff(client, appRoot, dataRoot, operation.operationId)
        if (op.kind === 'full_upgrade')
          op.target.targetSourceCommit ??= installed.release?.sourceCommit
        if (retry && beforeSwap(op) && (retry.uninstalls.length || retry.resolved)) {
          op.userDecisions.confirmedUninstalls = [...new Set(retry.uninstalls)]
          op.userDecisions.confirmedAt = null
        }
        try {
          let restored = false
          let verifiedDigest: string | undefined
          if (op.stage === 'verifying_boot' && !op.preservedPrevious) {
            // 首装或复用失败没有可回退副本。按已落盘的环境重新核对，不盲目启动。
            op.kind = 'existing_install_repair'
            op.candidate = null
            op.lock = null
            op.stage = 'preparing'
          }
          if (beforeSwap(op)) {
            op.failureEvidence = {
              outcome: 'none',
              excludedVersions: op.failureEvidence.excludedVersions,
              recoveryResult: 'not_needed',
            }
            const resume =
              op.kind === 'online_plugin_batch' ||
              (op.stage === 'backing_up' &&
                op.candidate &&
                !op.candidate.reuseActiveVenv &&
                op.userDecisions.confirmedAt)
            let swap = true
            if (resume) {
              await resumeCandidate(this.config, client, op, signal)
            } else {
              if (!probe) checkpoint(appRoot, op, 'preparing')
              swap = await prepareStartupCandidate(
                this.config,
                client,
                op,
                installed.release,
                saved.initializedEnvironment,
                signal,
                progress,
                this.confirm,
                retry
              )
            }
            signal.throwIfAborted()
            if (!swap && !op.operationId) {
              await this.boot(op, progress)
              signal.throwIfAborted()
              await this.backend.activateAfterHandoff()
              return { success: true, completedStages: ['backend'] }
            }
            if (!swap) verifiedDigest = op.baseline.environmentDigest
            if (swap) {
              checkpoint(appRoot, op, 'backing_up')
              progress('正在确认旧后端已退出并备份数据')
              op.backup = await handoff().quiescentBackup(op.kind)
              signal.throwIfAborted()
              checkpoint(appRoot, op, 'swapping')
            }
          } else if (op.stage === 'swapping') {
            await queryStartupRelease(
              await prepareSource(this.config, client, op),
              op,
              signal,
              undefined,
              op.candidate?.pluginPins
            )
            checkpoint(appRoot, op)
          }
          if (op.stage === 'swapping') {
            progress('正在换入已核验的环境与源码')
            const result = await handoff().swap()
            if (
              typeof result.environmentDigest === 'string' &&
              /^sha256:[0-9a-f]{64}$/.test(result.environmentDigest)
            )
              verifiedDigest = result.environmentDigest
            op.preservedPrevious = result.preservedPrevious ?? null
            checkpoint(appRoot, op, 'verifying_boot')
          } else if (op.stage === 'verifying_boot' || op.stage === 'rolling_back') {
            if (!op.preservedPrevious) throw new Error('缺少可核验的恢复记录')
            restored = await this.recover(op, handoff(), progress)
            if (!restored) throw new Error('已恢复同批数据，请为新版主程序重新准备插件')
          }
          if (!restored) {
            if (op.stage !== 'verifying_boot') checkpoint(appRoot, op, 'verifying_boot')
            try {
              await this.boot(op, progress)
            } catch (error) {
              rememberFailure(op, error)
              if (
                signal.aborted ||
                !op.preservedPrevious ||
                !(await this.recover(op, handoff(), progress))
              )
                throw error
              restored = true
            }
          }
          signal.throwIfAborted()
          await this.settle(op, handoff(), client, version, restored, verifiedDigest)
          return { success: true, completedStages: ['backend'] }
        } catch (error) {
          try {
            if (this.backend.getStatus().isRunning) await this.backend.stopForHandoff()
          } catch (cleanupError) {
            getLogger('启动接管').warn(
              '启动失败后未能确认后端已停止，保留原始失败记录',
              cleanupError
            )
          }
          if (lostLock || op.stage === 'completed') throw error
          if (
            op.stage === 'rolling_back' &&
            op.failureEvidence.recoveryResult !== 'retained_new_sdk_restored_data' &&
            op.failureEvidence.recoveryResult !== 'restored_previous'
          )
            op.failureEvidence.recoveryResult = 'repair_required'
          rememberFailure(op, error)
          if (
            op.stage === 'swapping' &&
            error instanceof OperationFailure &&
            error.failedStage === 'swap'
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
          checkpoint(appRoot, op, op.stage, 'needs_repair')
          if (
            beforeSwap(op) &&
            error instanceof OperationFailure &&
            ['OPERATION_CANCELLED', 'CANDIDATE_INVALID', 'VERSION_REVOKED'].includes(error.code) &&
            !signal.aborted
          ) {
            try {
              if (
                op.candidate?.venvDir ||
                existsSync(join(appRoot, 'runtime/candidates', op.operationId, 'venv'))
              )
                await handoff().discardCandidate()
              op.candidate = null
              op.lock = null
              op.userDecisions.confirmedAt = null
              checkpoint(appRoot, op, 'preparing', 'needs_repair')
            } catch (cleanupError) {
              getLogger('启动接管').warn('未换入候选清理失败，已保留修复记录', cleanupError)
            }
          }
          const report = await readStartupConflictReport(appRoot)
          const message = error instanceof Error ? error.message : String(error)
          if (report) report.message = message
          return {
            success: false,
            completedStages: [],
            failedStage: 'backend',
            error: message,
            code: op.failureEvidence.code,
            retryable: true,
            remediation: ['retry', 'open-log'],
            runtimeFailure: { conflictReport: report },
          }
        }
      } finally {
        signal.removeEventListener('abort', stop)
        await client.stop()
      }
    } finally {
      await unlock()
    }
  }
}
