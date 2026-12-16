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
  checked,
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
  lockOperation,
  newOperation,
  readJson,
  readOperation,
  writeJson,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'
import { readStartupConflictReport } from './startupRecovery'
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
  if (
    kind === 'full_upgrade' ||
    kind === 'first_run' ||
    (kind === 'existing_install_repair' &&
      target.originAppVersion &&
      target.originAppVersion !== version)
  ) {
    const release = installed.release
    if (
      !release ||
      target.sdkVersion !== release.sdkVersion ||
      target.pythonVersion !== release.pythonVersion ||
      target.platform !== release.platform ||
      (target.targetSourceCommit && target.targetSourceCommit !== release.sourceCommit)
    )
      return false
    if (kind === 'first_run') return !initialized
    if (op.stage === 'handoff_pending') return installed.kind === 'handoff'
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
            (!op.candidate && op.stage === 'preparing' && op.status === 'needs_repair'))))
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

// 目录换入可能中断在两次重命名之间。只使用已装环境、保留的旧环境或首装的独立工具。
function recoverySource(config: RuntimeLaunchConfig, op: StartupOperation) {
  const source = resolveSolverPython(config)
  const previous = join(config.appRoot, 'runtime/previous', op.operationId)
  if (!existsSync(source.python)) {
    const tools = join(config.appRoot, 'runtime/candidates', op.operationId)
    source.python =
      op.kind === 'first_run'
        ? resolveSolverPython({ ...config, appRoot: tools }).python
        : join(previous, 'venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  }
  if (!existsSync(source.repoRoot)) {
    source.repoRoot =
      op.kind === 'first_run'
        ? join(config.appRoot, 'runtime/candidates', op.operationId, 'repo')
        : join(previous, 'repo')
  }
  return source
}

type Backend = Pick<
  BackendService,
  'startForHandoff' | 'activateAfterHandoff' | 'stopForHandoff' | 'getStatus'
>

/** 整个启动尝试只持有一份 active.json。Runtime 独占候选、备份和目录换入。 */
export class StartupHandoff {
  private readonly controller = new AbortController()
  private cleanupId?: string

  constructor(
    private readonly config: RuntimeLaunchConfig,
    private readonly backend: Backend
  ) {}

  cancel() {
    this.controller.abort()
  }

  private client() {
    const { appRoot, dataRoot, runtimePath } = this.config
    if (!runtimePath) throw new Error('找不到随包 Runtime，请重新安装')
    return createRuntimeClient({ appRoot, dataRoot, runtimePath })
  }

  /** 让 Runtime 只清理本次未换入的候选，保留可重试的原操作与撤包证据。 */
  async discardPending() {
    if (!this.cleanupId) return
    const { appRoot, dataRoot } = this.config
    const unlock = await lockOperation(appRoot)
    try {
      const op = readOperation(readJson(activeManifest(appRoot)))
      if (
        !op ||
        op.operationId !== this.cleanupId ||
        op.status !== 'needs_repair' ||
        !beforeSwap(op)
      )
        return
      const handoff = new OperationHandoff(this.client(), appRoot, dataRoot, op.operationId)
      checkpoint(appRoot, op, 'completed', 'cancelled')
      try {
        if (await handoff.settle()) throw new Error('候选仍被占用，请稍后重试')
        op.candidate = null
        op.lock = null
        op.userDecisions.confirmedAt = null
        this.cleanupId = undefined
      } finally {
        checkpoint(appRoot, op, 'preparing', 'needs_repair')
      }
    } finally {
      unlock()
    }
  }

  private async boot(op: StartupOperation, progress: (message: string) => void, restore?: string) {
    this.controller.signal.throwIfAborted()
    const { appRoot, dataRoot } = this.config
    const old = op.processHandoff.oldBackend
    progress(restore ? '正在恢复旧环境并验证业务' : '正在验证插件加载、配置迁移和业务启动')
    const result = await this.backend.startForHandoff(
      {
        AUTO_MAS_OPERATION_ID: op.operationId,
        AUTO_MAS_DATA_ROOT: dataRoot,
        AUTO_MAS_START_REASON:
          old?.exitReason === 'update_restart' ? 'update_restart' : old ? 'restart' : 'normal',
        AUTO_MAS_TIMED_RESUME_FROM: old?.timedResumeFrom,
        AUTO_MAS_RESTORE_MANIFEST: restore,
      },
      true,
      {
        expectedCommit: restore ? op.baseline.sourceCommit : op.target.targetSourceCommit,
        onProgress: progress,
        onSupervise: pid => {
          // 直接覆盖没有旧版后端身份。失败恢复时要确认本次监督进程已退出。
          if (op.kind === 'existing_install_repair' && op.target.originAppVersion) {
            op.processHandoff.oldBackend = {
              pid,
              startedAt: new Date().toISOString(),
              exitReason: 'normal',
            }
            checkpoint(appRoot, op)
          }
        },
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
    if (
      op.kind === 'existing_install_repair' &&
      op.target.originAppVersion &&
      op.target.originAppVersion !== op.target.appVersion
    ) {
      if (!op.processHandoff.oldBackend)
        throw new Error('未能确认新版后端的进程身份，已保留新版环境及备份')
      op.kind = 'full_upgrade'
    }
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
    op.backup.restoreRequiredBeforeConfigLoad = true
    checkpoint(appRoot, op)
    await this.boot(op, progress, result.restoreManifest)
    op.failureEvidence.recoveryResult = 'restored_previous'
    return true
  }

  private async settle(
    op: StartupOperation,
    handoff: OperationHandoff,
    client: RuntimeClient,
    version: string,
    restored: boolean
  ) {
    const { appRoot, dataRoot } = this.config
    const configFile = join(dataRoot, 'config/frontend_config.json')
    const current = tag(version)
    if (!restored) {
      const digest = await environmentDigest(client)
      const latest = readJson<StartupConfig>(configFile) ?? {}
      latest.initializedVersion = version
      latest.initializedEnvironment = {
        appVersion: current,
        sdkVersion: op.target.sdkVersion,
        sourceCommit: op.target.targetSourceCommit,
        environmentDigest: digest,
        installedPluginsDigest: op.candidate
          ? op.candidate.pluginPins && pluginsDigest(op.candidate.pluginPins)
          : op.baseline.installedPluginsDigest,
        excludedVersions: op.failureEvidence.excludedVersions,
      }
      writeJson(configFile, latest)
      op.target.lastSuccessfulAppVersion = current
    }
    checkpoint(appRoot, op, 'completed', restored ? 'rolled_back' : 'ready')
    await this.backend.activateAfterHandoff()
    try {
      if (!(await handoff.settle())) archive(appRoot, op)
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
    const unlock = await lockOperation(appRoot)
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
          retry.operationId !== active.operationId ||
          active.status !== 'needs_repair' ||
          !Array.isArray(retry.uninstalls) ||
          !retry.uninstalls.every(name => typeof name === 'string'))
      )
        throw new Error('修复记录已变化，请重新打开应用')
      signal.throwIfAborted()
      const client = this.client()
      const stop = () => void client.stop().catch(() => {})
      signal.addEventListener('abort', stop, { once: true })
      try {
        const capabilities = await client.run(['version'])
        checked(capabilities, 'version')
        if (
          !['candidate.solve.v1', 'operation.handoff.v1'].every(key =>
            capabilities.hello.capabilities.includes(key)
          )
        )
          throw new Error('Runtime 不支持候选核验与启动接管，请先更新 Runtime')
        let op = active
        if (op?.stage === 'completed') {
          if (await new OperationHandoff(client, appRoot, dataRoot, op.operationId).settle())
            throw new Error('尚未完成上次操作清理，请重试')
          archive(appRoot, op)
          op = undefined
        }
        // 整包恢复只还原数据。新的求解不能覆盖旧操作的备份与保留目录。
        if (
          op?.stage === 'rolling_back' &&
          op.failureEvidence.recoveryResult === 'retained_new_sdk_restored_data'
        ) {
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
              {}
          )
        }
        const handoff = new OperationHandoff(client, appRoot, dataRoot, op.operationId)
        if (beforeSwap(op) && op.kind === 'online_plugin_batch')
          throw new Error('待处理的在线插件批次需要按原方案恢复，已保留操作和候选')
        if (op.kind === 'full_upgrade')
          op.target.targetSourceCommit ??= installed.release?.sourceCommit
        if (retry && beforeSwap(op)) {
          op.userDecisions.confirmedUninstalls = [...new Set(retry.uninstalls)]
          op.userDecisions.confirmedAt = null
        }
        try {
          let restored = false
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
            checkpoint(appRoot, op, 'preparing')
            const swap = await prepareStartupCandidate(
              this.config,
              client,
              handoff,
              op,
              installed.release,
              saved.initializedEnvironment,
              signal,
              progress
            )
            signal.throwIfAborted()
            if (swap) {
              checkpoint(appRoot, op, 'backing_up')
              progress('正在确认旧后端已退出并备份数据')
              await handoff.verifyTakeover()
              op.backup = await handoff.quiescentBackup(op.kind)
              signal.throwIfAborted()
              checkpoint(appRoot, op, 'swapping')
            }
          } else {
            // 中断后不重新求解覆盖证据。换入中由 Runtime 按磁盘实况续做，启动中按可能已写盘恢复。
            const pins = op.candidate?.pluginPins
            const metadata = await queryStartupRelease(
              recoverySource(this.config, op),
              op,
              signal,
              undefined,
              pins
            )
            if (
              op.stage === 'swapping' &&
              pins?.some(p => metadata.excludedVersions[p.packageName]?.includes(p.version))
            )
              throw new OperationFailure(
                'VERSION_REVOKED',
                'yanks',
                true,
                '候选版本已撤回，已停止换入'
              )
            checkpoint(appRoot, op)
          }
          if (op.stage === 'swapping') {
            progress('正在换入已核验的环境与源码')
            const check = await handoff.verifyTakeover()
            const result = check.nextStage === 'verifying_boot' ? check : await handoff.swap()
            op.preservedPrevious = result.preservedPrevious ?? null
            checkpoint(appRoot, op, 'verifying_boot')
          } else if (op.stage === 'verifying_boot' || op.stage === 'rolling_back') {
            if (!op.preservedPrevious) throw new Error('缺少可核验的恢复记录')
            restored = await this.recover(op, handoff, progress)
            if (!restored) throw new Error('已恢复同批数据，请为新版主程序重新准备插件')
          }
          if (!restored) {
            checkpoint(appRoot, op, 'verifying_boot')
            try {
              await this.boot(op, progress)
            } catch (error) {
              rememberFailure(op, error)
              if (
                signal.aborted ||
                !op.preservedPrevious ||
                !(await this.recover(op, handoff, progress))
              )
                throw error
              restored = true
            }
          }
          signal.throwIfAborted()
          await this.settle(op, handoff, client, version, restored)
          return { success: true, completedStages: ['backend'] }
        } catch (error) {
          if (this.backend.getStatus().isRunning) await this.backend.stopForHandoff()
          if (op.stage === 'completed') throw error
          if (
            op.stage === 'rolling_back' &&
            op.failureEvidence.recoveryResult !== 'retained_new_sdk_restored_data'
          )
            op.failureEvidence.recoveryResult = 'repair_required'
          rememberFailure(op, error)
          if (op.failureEvidence.failedStage === 'candidate.verify')
            op.userDecisions.confirmedAt = null
          checkpoint(appRoot, op, op.stage, 'needs_repair')
          if (beforeSwap(op)) this.cleanupId = op.operationId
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
      unlock()
    }
  }
}
