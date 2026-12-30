import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { pauseWindowStateSaves } from '../utils/configFile'
import type { BackendService } from './backendService'
import type { UpgradePolicy } from './appUpdateTypes'
import { checkedDrain, drainStatus, preflightFailure, resume, waitForDrain } from './fullUpgrade'
import { getLogger } from './logger'
import {
  activeManifest,
  onlineBackup,
  OperationFailure,
  OperationHandoff,
} from './operationHandoffService'
import { createRuntimeClient, type RuntimeLaunchConfig } from './runtime'
import {
  canonicalPackage,
  type LifecyclePlan,
  type PluginBatchSelection,
  type PluginBatchSnapshot,
  type StartupPlan,
} from './runtime/pluginConflictReport'
import { mergeExcludedVersions } from './runtime/solverInputPreview'
import {
  planCandidate,
  queryOnlineBatchYanks,
  startupSource,
  type StartupProgress,
} from './startupCandidate'
import { StartupHandoff } from './startupHandoff'
import {
  archive,
  checkpoint,
  digest,
  newOperation,
  operationPattern,
  readJson,
  readOperation,
  readLifecycleReceipt,
  tag,
  writeJson,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'
import { readStartupConflictReport } from './startupRecovery'
import { processStart } from './updateStaging'

const logger = getLogger('在线插件变更')

type Backend = Pick<
  BackendService,
  | 'requestHandoffControl'
  | 'upgradeBackendPid'
  | 'stopForUpgrade'
  | 'getRuntimeApiEndpoints'
  | 'startForHandoff'
  | 'activateAfterHandoff'
  | 'stopForHandoff'
  | 'getStatus'
>

type Batch = {
  selection: PluginBatchSelection
  controller: AbortController
  approve?: (policy: UpgradePolicy) => void
  task?: Promise<void>
  decision?: { id: string; lock: string; policy: UpgradePolicy; digest?: string }
  started: boolean
  closing: boolean
}

function selectionOf(input: PluginBatchSelection): PluginBatchSelection {
  const name = /^[a-z\d][a-z\d_.-]{0,199}$/i
  const version = /^[a-z\d][a-z\d_.!+-]{0,99}$/i
  if (
    !Array.isArray(input?.installs) ||
    !Array.isArray(input?.uninstalls) ||
    (input.allowedCascade !== undefined &&
      (!Array.isArray(input.allowedCascade) ||
        input.allowedCascade.some(n => typeof n !== 'string' || !name.test(n)))) ||
    (!input.installs.length && !input.uninstalls.length) ||
    input.installs.some(
      p =>
        !p ||
        typeof p.uid !== 'string' ||
        !p.uid ||
        p.uid.length > 200 ||
        typeof p.pluginName !== 'string' ||
        !name.test(p.pluginName) ||
        typeof p.packageName !== 'string' ||
        !name.test(p.packageName) ||
        typeof p.version !== 'string' ||
        !version.test(p.version)
    ) ||
    input.uninstalls.some(p => typeof p !== 'string' || !name.test(p))
  )
    throw new Error('无效的插件变更选择')
  const installs = new Map<string, PluginBatchSelection['installs'][number]>()
  const uninstalls = [...new Set(input.uninstalls)]
  for (const item of input.installs) {
    const key = canonicalPackage(item.packageName)
    const prior = installs.get(key)
    if (prior && (item.version !== prior.version || item.uid !== prior.uid))
      throw new Error('同一插件不能选择多个发行版本')
    installs.set(key, item)
  }
  if ([...installs.values()].some(p => uninstalls.includes(p.pluginName)))
    throw new Error('同一插件不能同时安装和卸载')
  return {
    installs: [...installs.values()],
    uninstalls,
    ...(input.allowedCascade?.length && { allowedCascade: [...new Set(input.allowedCascade)] }),
  }
}

function archivedBatch(root: string, id: string) {
  return readOperation(readJson(join(root, 'runtime-state/operations/history', id + '.json')))
}

function rollbackStatus(action: string, receipt: string | undefined, failedStage?: string) {
  if (receipt === 'done') return 'rolled_back'
  if (receipt === 'failed' || receipt === 'pending') return receipt
  // 安装、补装不经过旧端拆卸。若在拆卸阶段失败，尚未换入候选。
  if (failedStage === 'lifecycle' && (action === 'install' || action === 'restore'))
    return 'pending'
  return 'unconfirmed'
}

function settledBatch(op: StartupOperation): PluginBatchSnapshot {
  const batch = op.pluginBatch
  const rolledBack = op.status === 'rolled_back'
  const { initialFailure, dataRestored, missingPackages } = op.failureEvidence
  const failedStage = initialFailure?.stage ?? op.failureEvidence.failedStage
  // 版本来自候选实测并经新后端核验的锁定包，不能采用市场展示版本。
  const pins = new Map(
    op.candidate?.pluginPins?.map(pin => [canonicalPackage(pin.packageName), pin.version])
  )
  const packages = new Map(
    [...(op.failureEvidence.choices ?? []), ...(batch?.selection.installs ?? [])].map(p => [
      p.pluginName,
      canonicalPackage(p.packageName),
    ])
  )
  const results = batch?.lifecycle?.items.map(step => {
    const old = batch.results?.find(row => row.name === step.name && row.action === step.action)
    return {
      name: step.name,
      action: step.action,
      unloadHook: old?.status === 'done' ? old.unloadHook : undefined,
      status: rolledBack ? rollbackStatus(step.action, old?.status, failedStage) : 'done',
      version: rolledBack
        ? step.version
        : step.action === 'unload'
          ? null
          : pins.get(packages.get(step.name) ?? ''),
    }
  })
  const outcome = {
    ...(results?.length && { results }),
    ...(batch?.cleanupErrors?.length && { cleanupErrors: batch.cleanupErrors }),
    ...(batch?.cleanupPending && { cleanupPending: true }),
  }
  if (rolledBack) {
    const code = initialFailure?.code ?? op.failureEvidence.code
    const stage =
      failedStage === 'lifecycle'
        ? '旧插件拆卸未完成'
        : failedStage === 'plugin_load'
          ? '插件加载未完成'
          : failedStage === 'config_migration'
            ? '配置迁移未完成'
            : '新版业务后端未能就绪'
    const diagnostic = code && /^[A-Z][A-Z0-9_]{0,79}$/.test(code) ? `（${code}）` : ''
    const packages = (Array.isArray(missingPackages) ? missingPackages : []).flatMap(item => {
      const name = (item as { packageName?: unknown } | null)?.packageName
      return typeof name === 'string' && /^[a-z\d][a-z\d_.-]{0,99}$/i.test(name) ? [name] : []
    })
    const affected = packages.length ? `；相关包：${[...new Set(packages)].join('、')}` : ''
    const data = dataRestored ? '配置、数据和历史记录已还原' : '没有数据还原的确认记录'
    return {
      ...outcome,
      phase: 'rolled_back',
      operationId: op.operationId,
      message: `${batch?.lifecycleError || stage}${diagnostic}${affected}；${data}。`,
    }
  }
  return { ...outcome, phase: 'done', operationId: op.operationId }
}

export class PluginBatchService {
  snapshot: PluginBatchSnapshot = { phase: 'idle' }
  private current?: Batch
  private lastPreview?: { operationId: string; selection: PluginBatchSelection }
  private excludedVersions: Record<string, string[]> = {}

  constructor(
    private readonly launch: () => RuntimeLaunchConfig,
    private readonly backend: () => Backend,
    private readonly version: () => string,
    private readonly publish: (state: PluginBatchSnapshot) => void
  ) {}

  private set(state: PluginBatchSnapshot) {
    this.snapshot = state
    this.publish(state)
  }

  status(): PluginBatchSnapshot {
    if (this.snapshot.phase !== 'idle' || !this.backend().getStatus().isRunning)
      return this.snapshot
    const active = this.activeOperation()
    return !active || active.stage === 'completed'
      ? (this.savedSettlement(active) ?? this.snapshot)
      : this.snapshot
  }

  private activeOperation() {
    return readOperation(readJson(activeManifest(this.launch().appRoot)))
  }

  startupRepairOperation() {
    const { phase, operationId } = this.snapshot
    if (
      phase !== 'repair' ||
      !operationId ||
      !this.snapshot.canEnterRepair ||
      this.current ||
      this.backend().getStatus().isRunning
    )
      return
    const active = this.activeOperation()
    if (active?.operationId === operationId) return { operationId, repairOperationId: operationId }
    const saved = this.savedSettlement(active)
    if (
      saved?.operationId === operationId &&
      (!active || (active.kind === 'existing_install_repair' && saved.phase === 'failed'))
    )
      return { operationId, repairOperationId: active?.operationId }
  }

  startupRepairSettled({
    operationId,
    repairOperationId,
  }: {
    operationId: string
    repairOperationId?: string
  }) {
    if (
      this.snapshot.phase !== 'repair' ||
      this.snapshot.operationId !== operationId ||
      !this.backend().getStatus().isRunning
    )
      return
    const active = this.activeOperation()
    const result = this.savedSettlement(active)
    if (
      active &&
      (active.stage !== 'completed' ||
        (active.operationId !== repairOperationId &&
          !(
            active.kind === 'existing_install_repair' &&
            result?.phase === 'failed' &&
            result.operationId === operationId
          )))
    )
      return
    if (result?.operationId === operationId) this.set(result)
    else
      this.set({
        phase: 'failed',
        operationId,
        selection: this.snapshot.selection,
        message: '后端已恢复，之前的插件方案未确认完成；请重新预览并确认',
      })
  }

  private savedSettlement(active?: StartupOperation): PluginBatchSnapshot | undefined {
    const { appRoot, dataRoot } = this.launch()
    const saved = readJson<StartupConfig>(join(dataRoot, 'config/frontend_config.json'))
    const pointer = saved?.lastOnlinePluginBatch
    if (!pointer || !operationPattern.test(pointer.operationId)) return
    const op =
      active?.operationId === pointer.operationId
        ? active
        : archivedBatch(appRoot, pointer.operationId)
    if (
      !op?.pluginBatch ||
      op.operationId !== pointer.operationId ||
      (op.status === 'cancelled' && !pointer.repreview)
    )
      return
    if (op.activationPending)
      return {
        phase: 'repair',
        operationId: op.operationId,
        message: '环境已提交，自动业务尚未确认放行，请重新启动。',
      }
    if (pointer.repreview)
      return {
        phase: 'failed',
        operationId: op.operationId,
        selection: op.pluginBatch.selection,
        message: '原环境已重新核验，之前的插件方案未应用；请重新预览并确认',
      }
    if (op.stage !== 'completed' || !['ready', 'rolled_back'].includes(op.status)) return
    return settledBatch(op)
  }

  async preview(input: PluginBatchSelection, operationId?: string) {
    const selection = selectionOf(input)
    if (this.current?.started || this.snapshot.phase === 'repair')
      throw new Error('上一次插件操作尚未结束')
    if (operationId && operationId !== this.status().operationId)
      throw new Error('插件预览已经变化，请重新选择')
    await this.cancel()
    if (this.current) throw new Error('正在准备另一批插件变更')
    if (!operationId) this.excludedVersions = {}
    const batch: Batch = {
      selection,
      controller: new AbortController(),
      started: false,
      closing: false,
    }
    this.current = batch
    let show!: (view: PluginBatchSnapshot) => void
    const displayed = new Promise<PluginBatchSnapshot>(resolve => {
      show = resolve
    })
    this.set({ operationId, selection, phase: 'planning', message: '正在生成本批插件预览' })
    batch.task = this.run(batch, operationId, show)
      .catch(error => {
        logger.warn('插件变更准备失败', error)
        this.set({
          ...this.snapshot,
          phase: batch.controller.signal.aborted ? 'cancelled' : 'failed',
          message: error instanceof Error ? error.message : String(error),
        })
      })
      .finally(() => {
        if (this.current === batch) this.current = undefined
        show(this.snapshot)
      })
    return displayed
  }

  confirm(operationId: string, lockSha256: string, policy: UpgradePolicy, planDigest?: string) {
    const batch = this.current
    if (
      batch?.decision &&
      batch.decision.id === operationId &&
      batch.decision.lock === lockSha256 &&
      batch.decision.policy === policy &&
      batch.decision.digest === planDigest
    )
      return batch.task
    if (
      !batch?.approve ||
      batch.started ||
      (policy !== 'wait' && policy !== 'stop') ||
      this.snapshot.phase !== 'confirm' ||
      this.snapshot.operationId !== operationId ||
      this.snapshot.plan?.changes.lockSha256 !== lockSha256 ||
      this.snapshot.plan?.lifecycle?.digest !== planDigest
    )
      throw new Error('插件预览已变化，请重新确认')
    batch.decision = { id: operationId, lock: lockSha256, policy, digest: planDigest }
    batch.started = true
    const approve = batch.approve
    batch.approve = undefined
    const applying: PluginBatchSnapshot = { ...this.snapshot }
    delete applying.progress
    this.set({ ...applying, phase: 'applying', message: '正在确认现役环境未变化' })
    approve(policy)
    return batch.task
  }

  async cancel(operationId?: string) {
    const batch = this.current
    if (!batch) return
    if (operationId && operationId !== this.snapshot.operationId)
      throw new Error('插件操作已经变化')
    if (batch.closing) return
    batch.controller.abort()
    await batch.task
  }

  async shutdown() {
    await this.cancel()
    await this.current?.task
  }

  private async run(
    batch: Batch,
    existingId: string | undefined,
    show: (s: PluginBatchSnapshot) => void
  ) {
    const config = this.launch()
    const backend = this.backend()
    const version = this.version()
    const { appRoot, dataRoot, runtimePath } = config
    if (config.mode !== 'managed' || !runtimePath)
      throw new Error('当前 Runtime 不支持在线插件变更')
    const runtime = { appRoot, dataRoot, runtimePath }
    const saved = readJson<StartupConfig>(join(dataRoot, 'config/frontend_config.json'))
    if (!saved?.initializedVersion || tag(saved.initializedVersion) !== tag(version))
      throw new Error('请先完成当前版本初始化')
    const url = backend.getRuntimeApiEndpoints()?.local
    if (!url) throw new Error('本机后端未就绪')
    const pid = backend.upgradeBackendPid
    const client = createRuntimeClient(runtime)
    const startedAt = await processStart(pid, client)
    if (!startedAt) throw new Error('无法核对旧后端进程')
    const startup = new StartupHandoff(config, backend, async () => false)
    const branchAbort = new AbortController()
    const signal = AbortSignal.any([batch.controller.signal, branchAbort.signal])
    const stop = () => {
      if (client.hasActiveSessions)
        void client.stop().catch(error => logger.warn('停止当前候选失败', error))
    }
    let lost = false
    const capabilities = await client.run(['version'])
    if (
      !capabilities.success ||
      !['candidate.solve.v1', 'operation.handoff.v1', 'operation.lifecycle.v1'].every(capability =>
        capabilities.hello.capabilities.some(value => value === capability)
      )
    )
      throw new Error('当前 Runtime 不支持插件批次交接，未改动原环境')
    signal.throwIfAborted()
    const unlock = await client.acquireOperationLock(() => {
      lost = true
      startup.cancel()
      branchAbort.abort(new Error('本批操作锁已释放'))
    })
    signal.addEventListener('abort', stop)
    const op = newOperation(
      version,
      saved.initializedVersion,
      undefined,
      false,
      {
        ...saved.initializedEnvironment?.excludedVersions,
      },
      false,
      capabilities.hello.capabilities
    )
    const twoDir = capabilities.hello.capabilities.includes('operation.two_dir_backup.v1')
    op.kind = 'online_plugin_batch'
    const newId = op.operationId
    let id = existingId ?? newId
    op.operationId = id
    let ownerId!: string
    const progress: StartupProgress = (message, event) => {
      const transfer = event?.item ? { item: event.item, percent: event.percent } : undefined
      const next: PluginBatchSnapshot = { ...this.snapshot, operationId: id, message, transfer }
      delete next.progress
      if (event) {
        const total =
          typeof event.total === 'number' && event.total > 0 ? event.total : undefined
        const current = typeof event.current === 'number' ? event.current : undefined
        const percent =
          typeof event.percent === 'number'
            ? event.percent
            : current !== undefined && total !== undefined
              ? (current / total) * 100
              : undefined
        next.progress = {
          ...(percent !== undefined ? { percent: Math.max(0, Math.min(100, percent)) } : {}),
          ...(current !== undefined ? { current } : {}),
          ...(total !== undefined ? { total } : {}),
          ...(event.stage ? { stage: event.stage } : {}),
          ...(event.item ? { item: event.item } : {}),
          ...(typeof event.bytesPerSecond === 'number'
            ? { bytesPerSecond: event.bytesPerSecond }
            : {}),
        }
      }
      this.set(next)
    }
    let instanceId: string | undefined
    let leaseId: string | undefined
    let policy: UpgradePolicy | undefined
    let gatePolicy: UpgradePolicy = 'wait'
    let revalidate: (() => Promise<void>) | undefined
    let backupUnconfirmed = false
    let resumeWindowState: ReturnType<typeof pauseWindowStateSaves> | undefined
    let began = false
    let recorded = false
    const checked = (state: Awaited<ReturnType<typeof drainStatus>>) =>
      checkedDrain(
        backend,
        state,
        { pid, instanceId, ownerId, leaseId, policy: gatePolicy },
        state.stopError || '后端收尾失败，或者已换成另一实例'
      )
    const inspect = async () =>
      checked(await drainStatus(backend, 'change-drain', undefined, signal))
    const lifecycle = async (action: 'preview' | 'check' | 'execute', plan: StartupPlan) => {
      const targets = new Map(
        plan.choices
          .filter(p => p.action !== 'uninstall' && p.installedVersion)
          .map(p => [canonicalPackage(p.packageName), p.installedVersion!])
      )
      for (const p of plan.changes.resolved) targets.set(canonicalPackage(p.packageName), p.version)
      // 只读请求可中断。执行请求发出后必须等回执，不能把断开连接当作未执行。
      const readSignal = action === 'execute' ? undefined : signal
      readSignal?.throwIfAborted()
      const response = await backend.requestHandoffControl(
        'change-drain/lifecycle',
        {
          operationId: id,
          ownerId,
          instanceId,
          leaseId,
          action,
          lock: plan.changes.lockSha256,
          targets: Object.fromEntries(targets),
          removals: plan.changes.uninstalls,
          installs: Object.fromEntries(
            batch.selection.installs.map(p => [p.pluginName, p.packageName])
          ),
          digest: plan.lifecycle?.digest,
        },
        readSignal
      )
      const data = await response.json()
      readSignal?.throwIfAborted()
      if (
        !response.ok ||
        !data?.digest ||
        (action !== 'preview' && data.digest !== plan.lifecycle?.digest)
      )
        throw new OperationFailure(
          data?.detail?.code ?? 'LIFECYCLE_UNCONFIRMED',
          'lifecycle',
          true,
          data?.detail?.message ??
            (typeof data?.detail === 'string' ? data.detail : '后端未确认插件生命周期计划')
        )
      return data
    }
    let confirmed: StartupPlan | undefined
    const confirm = async (plan: StartupPlan) => {
      op.pluginBatch = { selection: batch.selection }
      const state = await drainStatus(backend, 'change-drain', undefined, signal)
      if (state.active || backend.upgradeBackendPid !== pid)
        throw new Error('后端正在处理其他环境变更')
      instanceId = state.instanceId
      const details: LifecyclePlan = await lifecycle('preview', plan)
      if (
        details.operationId !== id ||
        details.instanceId !== instanceId ||
        details.lock !== op.lock?.sha256 ||
        !Array.isArray(details.items) ||
        !/^sha256:[a-f0-9]{64}$/.test(details.digest)
      )
        throw new Error('插件生命周期计划与本批不匹配')
      if (
        !plan.changes.uninstalls.length &&
        !plan.changes.resolved.length &&
        !plan.changes.removed?.length &&
        !details.items.length
      )
        throw new Error('当前环境无需变更')
      plan.lifecycle = details
      op.pluginBatch.lifecycle = details
      confirmed = plan
      const counts = [state.creatingCount, state.runningCount, state.finishingCount]
      const taskCount = counts.every(n => Number.isSafeInteger(n) && n >= 0)
        ? counts.reduce((sum, n) => sum + n, 0)
        : null
      policy = await new Promise<UpgradePolicy>((resolve, reject) => {
        signal.throwIfAborted()
        const abort = () => reject(signal.reason)
        signal.addEventListener('abort', abort, { once: true })
        batch.approve = value => {
          signal.removeEventListener('abort', abort)
          resolve(value)
        }
        this.set({
          phase: 'confirm',
          selection: batch.selection,
          operationId: id,
          plan,
          taskCount,
          hasBackgroundWork:
            state.activeTriggerCount > 0 ||
            state.activeCommunitySignCount > 0 ||
            (taskCount === 0 && !state.isDrained),
        })
        show(this.snapshot)
      })
      op.userDecisions.inFlightTaskPolicy = policy
      return true
    }
    try {
      signal.throwIfAborted()
      const pending = this.activeOperation()
      if (
        pending?.kind === 'online_plugin_batch' &&
        pending.stage === 'completed' &&
        !pending.activationPending &&
        (pending.status === 'cancelled' ||
          (pending.pluginBatch && (pending.status === 'ready' || pending.status === 'rolled_back')))
      ) {
        // 只结清已结束的原批次，不重放方案或再停后端。
        const cleanup = new OperationHandoff(client, dataRoot, pending.operationId)
        if (await cleanup.settle()) throw new Error('上次插件操作尚未清理完，请稍后重试')
        signal.throwIfAborted()
        if (pending.pluginBatch?.cleanupPending) {
          delete pending.pluginBatch.cleanupPending
          checkpoint(appRoot, pending, 'completed', pending.status)
        }
        archive(appRoot, pending)
      }
      if (existsSync(activeManifest(appRoot))) throw new Error('已有未结案的操作，请先恢复')
      const archived = existingId ? archivedBatch(appRoot, existingId) : undefined
      const last = this.lastPreview
      const prior =
        archived?.pluginBatch?.selection ??
        (last && last.operationId === existingId ? last.selection : undefined)
      // 改选重算是新批次；未改选择的重试仍使用原号。
      if (
        prior &&
        (!isDeepStrictEqual(new Set(prior.installs), new Set(batch.selection.installs)) ||
          !isDeepStrictEqual(
            new Set(prior.allowedCascade),
            new Set(batch.selection.allowedCascade)
          ) ||
          !isDeepStrictEqual(new Set(prior.uninstalls), new Set(batch.selection.uninstalls)))
      )
        id = newId
      if (existingId)
        mergeExcludedVersions(
          op.failureEvidence.excludedVersions,
          Object.entries(this.excludedVersions)
        )
      const repreview = saved.lastOnlinePluginBatch
      if (
        repreview?.repreview &&
        archived &&
        repreview.operationId === existingId &&
        archived.operationId === existingId
      )
        mergeExcludedVersions(
          op.failureEvidence.excludedVersions,
          Object.entries(archived.failureEvidence.excludedVersions)
        )
      op.operationId = id
      ownerId = 'operation:' + id
      const handoff = new OperationHandoff(client, dataRoot, id)
      // 等锁时展示的是新草稿，只有确定编号后才让它成为这一号的选择。
      this.lastPreview = { operationId: id, selection: batch.selection }
      this.set({ ...this.snapshot, operationId: id })
      op.userDecisions.confirmedUninstalls = [...batch.selection.uninstalls]
      op.userDecisions.allowedCascade = [...(batch.selection.allowedCascade ?? [])]
      op.userDecisions.explicitUninstalls = [...batch.selection.uninstalls]
      const prepare = await planCandidate(
        config,
        client,
        op,
        undefined,
        saved.initializedEnvironment,
        signal,
        progress,
        confirm,
        {
          baseUrl: url,
          requestedInstalls: batch.selection.installs,
          revalidate: check => {
            revalidate = check
          },
        }
      )
      if (!prepare || !instanceId || !policy || !revalidate || backend.upgradeBackendPid !== pid)
        throw new Error('插件预览或旧后端实例已变化，请重试')
      signal.throwIfAborted()
      op.processHandoff.oldBackend = { pid, startedAt, exitReason: 'update_restart' }
      began = true
      // 不在请求中途取消 begin。必须等服务端回执，再用本批身份撤销。
      const state = await drainStatus(backend, 'change-drain/begin', {
        ownerId,
        policy: gatePolicy,
        instanceId,
        deferSessionClose: true,
      })
      leaseId = state.leaseId
      checked(state)
      op.processHandoff.changeGateOwnerId = ownerId
      op.processHandoff.oldBackend = {
        pid,
        startedAt,
        exitReason: 'update_restart',
        timedResumeFrom: state.timedResumeFrom ?? undefined,
      }
      checkpoint(appRoot, op, 'draining_and_preparing')
      recorded = true
      signal.throwIfAborted()
      // 先只关准入，不能在用户确认的预览失效时停掉其原有任务或执行会话。
      await revalidate()
      if (!confirmed?.lifecycle) throw new Error('未确认生命周期方案')
      await lifecycle('check', confirmed)
      signal.throwIfAborted()
      if (repreview?.repreview) {
        const file = join(dataRoot, 'config/frontend_config.json')
        const latest = readJson<StartupConfig>(file)
        if (
          latest?.lastOnlinePluginBatch?.repreview &&
          latest.lastOnlinePluginBatch.operationId === repreview.operationId
        ) {
          delete latest.lastOnlinePluginBatch
          writeJson(file, latest)
        }
      }
      if (policy === 'stop') {
        gatePolicy = 'stop'
        checked(
          await drainStatus(backend, 'change-drain/begin', {
            ownerId,
            policy: gatePolicy,
            instanceId,
            leaseId,
          })
        )
      }
      signal.throwIfAborted()
      // 并行准备先完成时，不让最后一个文件的下载进度覆盖等待任务的阶段。
      const tasks = [
        prepare().then(() => {
          if (!signal.aborted) progress('已准备好插件环境，正在确认运行中的任务已结束')
        }),
        waitForDrain(inspect, signal),
      ]
      await Promise.all(tasks).catch(async error => {
        branchAbort.abort(error)
        await Promise.allSettled(tasks)
        throw error
      })
      signal.throwIfAborted()
      if (!op.candidate || !op.lock) throw new Error('未取得已核验的候选环境')
      await revalidate()
      const ready = await inspect()
      if (!ready.isDrained || !leaseId) throw new Error('尚有未完成的收尾任务')
      op.processHandoff.oldBackend = {
        pid,
        startedAt,
        exitReason: 'update_restart',
        timedResumeFrom: ready.timedResumeFrom ?? undefined,
      }
      signal.throwIfAborted()

      // 在线归档、拆卸后的清单和换入前复核都包含前端配置。预览与等待任务期间仍正常保存。
      resumeWindowState = pauseWindowStateSaves(join(dataRoot, 'config/frontend_config.json'))
      checkpoint(appRoot, op, 'backing_up')
      if (capabilities.hello.capabilities.includes('operation.rotation.v1')) {
        progress('正在检查历史操作备份')
        await handoff.pruneBackups().catch(error => logger.warn('历史操作备份轮换未完成', error))
        signal.throwIfAborted()
      }
      // 发出的归档请求须等到明确结果，期间可登记取消，禁止提前解封。
      backupUnconfirmed = true
      progress('正在刷盘并保存本批数据备份')
      op.failureEvidence.lastSuccessfulStage = 'candidate_verify'
      op.backup = await onlineBackup(
        { operationId: id, ownerId, instanceId },
        (endpoint, body) =>
          backend.requestHandoffControl(endpoint, {
            ...body,
            leaseId,
            planDigest: confirmed?.lifecycle?.digest,
          }),
        twoDir
      )
      backupUnconfirmed = false
      signal.throwIfAborted()
      if (
        typeof op.backup.beforeDigest !== 'string' ||
        !/^sha256:[a-f0-9]{64}$/.test(op.backup.beforeDigest)
      )
        throw new OperationFailure(
          'BACKUP_INVALID',
          'change-drain/backup',
          true,
          '未取得稳定备份，请重试',
          true
        )
      op.backup.lifecycle = true
      checkpoint(appRoot, op, 'handoff_pending', 'waiting_handoff')
      batch.closing = true
      const handoffSnapshot: PluginBatchSnapshot = { ...this.snapshot }
      delete handoffSnapshot.progress
      this.set({ ...handoffSnapshot, phase: 'handoff' })
      progress('正在按依赖顺序执行已确认的插件变更')
      let lifecycleError: unknown
      try {
        const result = await lifecycle('execute', confirmed)
        if (!result.success) lifecycleError = new Error(result.error || '插件生命周期执行失败')
      } catch (error) {
        lifecycleError = error
      }
      progress('正在受控停止旧后端')
      op.failureEvidence.lastSuccessfulStage = 'change_drain_backup'
      // 后端在退出时还需对完整数据目录计算执行后摘要。
      await backend.stopForUpgrade(pid, leaseId, { shutdownTimeoutSeconds: 120 })
      signal.throwIfAborted()
      await handoff.verifyTakeover()
      op.processHandoff.oldBackend.exitedAt = new Date().toISOString()
      const receipt = readLifecycleReceipt(appRoot, op)
      if (receipt.phase === 'prepared' || !receipt.postDigest)
        throw new Error('未取得同批退出清单，禁止换入')
      op.pluginBatch!.lifecycleError = receipt.error
      op.pluginBatch!.cleanupErrors = receipt.cleanupErrors
      op.backup.postDigest = receipt.postDigest
      op.pluginBatch!.results = receipt.items
      checkpoint(appRoot, op, 'backing_up')
      progress('正在核对关停前的最后写入与备份')
      op.failureEvidence.lastSuccessfulStage = 'verify_takeover'
      op.backup = await handoff.quiescentBackup(op.kind, op.backup.directories)
      op.failureEvidence.lastSuccessfulStage = 'backup_quiescent'
      if (receipt.success !== true || receipt.items.some(i => i.status !== 'done')) {
        if (!op.pluginBatch!.lifecycleError && lifecycleError instanceof Error)
          op.pluginBatch!.lifecycleError = lifecycleError.message
        op.failureEvidence.code = 'PLUGIN_LIFECYCLE_FAILED'
        op.failureEvidence.failedStage = 'lifecycle'
        checkpoint(appRoot, op, 'rolling_back')
        await startup.completeOnline(op, client, version, progress)
        this.set(settledBatch(op))
        return
      }
      // 检查停机期间已确认撤回的候选版本；Runtime 会在换入时核对磁盘与快照。
      const earlierExclusions = digest(op.failureEvidence.excludedVersions)
      await queryOnlineBatchYanks(startupSource(config, id), op, signal, op.candidate.pluginPins)
      if (earlierExclusions !== digest(op.failureEvidence.excludedVersions))
        throw new OperationFailure(
          'VERSION_REVOKED',
          'yanks',
          true,
          '插件撤回状态已变化，请重新核对后再换入'
        )
      signal.throwIfAborted()
      checkpoint(appRoot, op, 'swapping')
      await startup.completeOnline(op, client, version, progress)
      this.set(settledBatch(op))
    } catch (error) {
      let issues = error
      let repair =
        lost ||
        batch.closing ||
        (backupUnconfirmed && !(error instanceof OperationFailure && error.canSafelyResume))
      if (began && !repair && instanceId) {
        try {
          await resume(backend, ownerId, instanceId, leaseId)
        } catch {
          issues = new OperationFailure(
            'RESUME_UNCONFIRMED',
            'change-drain/abort',
            false,
            '未确认旧后端恢复接单，需重新核对'
          )
          repair = true
        }
      }
      if (began && !lost && op.stage !== 'completed' && (recorded || repair)) {
        const failure = issues instanceof OperationFailure ? issues : undefined
        op.failureEvidence.code ??= failure?.code ?? 'STARTUP_HANDOFF_FAILED'
        op.failureEvidence.failedStage ??= failure?.failedStage ?? op.stage
        if (op.failureEvidence.outcome === 'none')
          op.failureEvidence.outcome =
            !repair && batch.controller.signal.aborted ? 'cancelled' : 'prepare_failed'
        if (repair) checkpoint(appRoot, op, op.stage, 'needs_repair')
        else {
          // 原实例已解封。settle 使用暂存锁；失败或占用时保留终态，供下次预览或启动重试。
          checkpoint(appRoot, op, 'completed', 'cancelled')
          const cleanup = createRuntimeClient(runtime)
          try {
            const pending = await new OperationHandoff(cleanup, dataRoot, id).settle()
            if (!pending && !lost) archive(appRoot, op)
          } catch (error) {
            logger.warn('未应用候选待清理', error)
          } finally {
            await cleanup.stop()
          }
        }
      }
      const report = repair
        ? await readStartupConflictReport(appRoot)
        : issues instanceof OperationFailure && !batch.controller.signal.aborted
          ? {
              ...preflightFailure(op, issues).report,
              choices:
                op.failureEvidence.outcome === 'unsolvable'
                  ? op.failureEvidence.choices?.filter(
                      candidate =>
                        !batch.selection.installs.some(
                          item => item.pluginName === candidate.pluginName
                        )
                    )
                  : undefined,
            }
          : undefined
      const message = issues instanceof Error ? issues.message : String(issues)
      if (repair && report?.code === 'INSUFFICIENT_DISK_SPACE') report.message = message
      this.set({
        ...this.snapshot,
        operationId: id,
        phase: repair ? 'repair' : batch.controller.signal.aborted ? 'cancelled' : 'failed',
        canEnterRepair:
          repair && !!op.processHandoff.oldBackend?.exitedAt && !backend.getStatus().isRunning,
        message,
        report,
      })
    } finally {
      resumeWindowState?.()
      if (ownerId) this.excludedVersions = op.failureEvidence.excludedVersions
      signal.removeEventListener('abort', stop)
      await client.stop().finally(unlock)
    }
  }
}
