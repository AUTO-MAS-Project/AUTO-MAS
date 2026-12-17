import { randomUUID } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import {
  linkSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join, relative } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { activeManifest, OperationHandoff } from './operationHandoffService'
import { currentUpdateOwner, ensureInstallerIdle } from './updateStaging'
import { inspectInstalledRelease } from './installedRelease'
import { waitForSettle } from './runtime/shutdown'
import { createRuntimeClient } from './runtime'
import {
  prepareInstaller,
  prepareEnvironment,
  verifyHandoffFiles,
  startInstaller,
  type UpgradeCandidate,
  type ConfirmedUpgrade,
} from './upgradeArtifacts'
import type { UpgradePreparationState, UpgradeTasks } from './appUpdateTypes'
import { DownloadWriterUnconfirmed } from './backendDownloadService'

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
  const { instanceId } = data
  const counts = {
    creatingCount: data.creatingCount,
    runningCount: data.runningCount,
    finishingCount: data.finishingCount,
    activeTriggerCount: data.activeTriggerCount,
    activeCommunitySignCount: data.activeCommunitySignCount,
  }
  if (!Object.values(counts).every(n => Number.isSafeInteger(n) && n >= 0))
    throw new Error('在途任务状态不完整')
  if (typeof instanceId !== 'string' || !instanceId) throw new Error('后端没有返回实例标识')
  return { instanceId, ...counts }
}

export class RecoveryUnconfirmed extends Error {}
export class BackendRepairRequired extends RecoveryUnconfirmed {}
class AdmissionRejected extends Error {}

/** 同一安装根持有 Runtime 租约，首次发布不覆盖旧记录，后续只替换自己的原修订。 */
function checkpoint(root: string, assertHeld: () => void) {
  const file = activeManifest(realpathSync(root))
  let revision: string | undefined
  const check = () => {
    assertHeld()
    if (
      revision !== undefined &&
      (!lstatSync(file).isFile() || readFileSync(file, 'utf8') !== revision)
    )
      throw new Error('升级记录已由其他操作变更')
  }
  return {
    check,
    save(record: object) {
      const next = JSON.stringify({ ...record, updatedAt: new Date().toISOString() }, null, 2)
      const temp = file + '.' + randomUUID() + '.tmp'
      check()
      try {
        writeFileSync(temp, next, { flag: 'wx', flush: true })
        check()
        if (revision === undefined) linkSync(temp, file)
        else renameSync(temp, file)
        revision = next
      } finally {
        rmSync(temp, { force: true })
      }
    },
    archive(id: string) {
      check()
      const history = join(dirname(file), 'history')
      mkdirSync(history, { recursive: true })
      if (relative(history, realpathSync(history))) throw new Error('升级归档目录指向其他位置')
      linkSync(file, join(history, id + '.json'))
      check()
      unlinkSync(file)
    },
  }
}

function ensureIdle(root: string) {
  checkInstallMarker(root)
  if (lstatSync(activeManifest(root), { throwIfNoEntry: false }))
    throw new Error('已有环境变更或安装尚未结束，请先完成恢复')
}

type Shutdown = ReturnType<ConfirmedUpgrade['backend']['reserveUpgradeShutdown']>
type OldBackend = {
  pid: number
  startedAt: string
  exitReason: 'update_restart'
  timedResumeFrom: string | null
  exitedAt: string
}

function checkInstallMarker(root: string) {
  if (lstatSync(join(root, '.auto-mas-installing'), { throwIfNoEntry: false }))
    throw new Error('检测到覆盖安装，请先完成安装或修复')
}

type Publish = (state: UpgradePreparationState, tasks?: UpgradeTasks) => void

export class UpgradePreparation {
  launched = false
  private state: UpgradePreparationState
  private readonly ownerId: string
  private readonly instanceId: string

  constructor(
    private plan: ConfirmedUpgrade,
    private publish: Publish
  ) {
    this.ownerId = 'operation:' + plan.review.operationId
    this.instanceId = plan.review.tasks.instanceId
    this.state = {
      phase: 'sealing',
      download: 'pending',
      environmentReady: false,
      drained: false,
      stopping: plan.decision.inFlightTaskPolicy === 'stop',
    }
  }

  progress(patch: Partial<UpgradePreparationState>, tasks?: UpgradeTasks) {
    this.state = { ...this.state, ...patch }
    this.publish(this.state, tasks)
  }

  stopTasks(operationId: string) {
    const { phase, drained, stopping } = this.state
    if (
      operationId !== this.plan.review.operationId ||
      phase !== 'preparing' ||
      drained ||
      stopping
    )
      throw new Error('本次升级已不在等待任务')
    this.progress({ stopping: true })
  }

  private async control(action: 'begin' | 'stop' | 'abort') {
    // 变更请求发出后先等回执或超时，再回读处理丢失响应，避免取消抢在 begin 前面。
    const body = {
      ownerId: this.ownerId,
      ...(action === 'begin' && { policy: 'wait', instanceId: this.instanceId }),
    }
    const res = await this.plan.backend.requestHandoffControl(`change-drain/${action}`, body)
    // begin(wait) 的 409 在封口前返回；断连或超时仍需回读，不能猜测封口结果。
    if (action === 'begin' && res.status === 409)
      throw new AdmissionRejected('后端实例或接单状态已变化，请重新预检')
    if (!res.ok) throw new Error(`后端未接受任务变更请求 (${res.status})`)
    return res.json()
  }

  private inspect(data: Awaited<ReturnType<typeof readDrain>>, opening = false) {
    const counts = taskCounts(data)
    const policy = this.plan.decision.inFlightTaskPolicy
    if (
      data.instanceId !== this.instanceId ||
      data.ownerId !== this.ownerId ||
      data.active !== true ||
      data.exitReason ||
      data.policy !== (opening ? 'wait' : policy)
    )
      throw new Error('后端实例或任务接管状态已变化')
    // begin(stop) 会立即停止任务。先暂停接单，以封口回执核对用户看到的任务数。
    if (
      opening &&
      (data.stoppingAll ||
        (policy === 'stop' && !isDeepStrictEqual(counts, this.plan.review.tasks)))
    )
      throw new Error('后端或任务状态已变化，请重新预检')
    if (data.stopError) throw new Error('在途任务停止失败，请检查任务状态')
    const drained =
      data.isDrained === true &&
      !data.stoppingAll &&
      !counts.creatingCount &&
      !counts.runningCount &&
      !counts.finishingCount &&
      !counts.activeTriggerCount &&
      !counts.activeCommunitySignCount
    this.progress({ drained }, counts)
  }

  private async restore() {
    const { base } = this.plan
    const timeout = AbortSignal.timeout(30_000)
    const read = async () => {
      const state = await readDrain(base, timeout)
      if (
        state.instanceId !== this.instanceId ||
        state.exitReason ||
        (state.active && state.ownerId !== this.ownerId)
      )
        throw new RecoveryUnconfirmed('后端实例或变更归属已变化，未解除其他操作的暂停状态')
      return state
    }
    let data = await read()
    for (let attempt = 0; data.active === true && attempt < 2; attempt++) {
      try {
        await this.control('abort')
      } catch {
        /* 回执丢失时以同一后端的真实状态为准。 */
      }
      data = await read()
    }
    // abort 解除变更封口后，TaskManager 仍可能在执行已请求的 stop_all。
    while (data.active === false && data.stoppingAll === true) {
      await delay(500, undefined, { signal: timeout })
      data = await read()
    }
    if (data.active !== false || data.ownerId != null || data.stoppingAll !== false)
      throw new RecoveryUnconfirmed('尚未确认后端已恢复接单，请检查当前应用状态')
  }

  private async requestClose(shutdown: Shutdown) {
    try {
      const response = await shutdown.close()
      if (!response.ok || (await response.json()).code !== 200)
        throw new Error('后端未接受更新退出请求')
      return true
    } catch (error) {
      // 回执丢失时，仅同一实例的退出原因可以补证。断连本身不能证明退出。
      const state = await readDrain(this.plan.base).catch(() => undefined)
      if (
        state?.instanceId === this.instanceId &&
        state.ownerId === this.ownerId &&
        state.exitReason === 'update_restart'
      )
        return true
      if (!state && (await waitForSettle(shutdown.closed, 5000))) return false
      throw error
    }
  }

  private async restart(timedResumeFrom: string | null) {
    const { backend } = this.plan
    const result = await backend.startBackend({
      startReason: 'update_restart',
      timedResumeFrom: timedResumeFrom ?? undefined,
    })
    const base = backend.getRuntimeApiEndpoints()?.local
    if (!result.success || !base) throw new Error(result.error || '原版本后端恢复失败')
    const state = await readDrain(base)
    const { instanceId } = taskCounts(state)
    if (
      instanceId === this.instanceId ||
      state.active !== false ||
      state.ownerId != null ||
      state.exitReason ||
      state.stoppingAll !== false
    )
      throw new Error('尚未确认原版本后端已恢复接单')
  }

  async run(download: (signal: AbortSignal) => Promise<string>, request: AbortSignal) {
    const { review, proof, decision, target, base, owner } = this.plan
    this.publish(this.state)
    const { appRoot, dataRoot, runtimePath } = proof.config
    const { operationId } = review
    const runtime = { appRoot, dataRoot, runtimePath: runtimePath! }
    const coordinator = createRuntimeClient(runtime)
    const lease = new AbortController()
    const signal = AbortSignal.any([request, lease.signal])
    const assertHeld = () => lease.signal.throwIfAborted()
    try {
      const unlock = await coordinator.acquireOperationLock(() =>
        lease.abort(new RecoveryUnconfirmed('整包升级操作锁已丢失，已停止交接'))
      )
      try {
        signal.throwIfAborted()
        ensureIdle(appRoot)
        const journal = checkpoint(appRoot, assertHeld)
        const now = new Date().toISOString()
        const { archiveSha256, ...identity } = target
        const record = {
          schemaVersion: 1,
          handoffProtocol: 1,
          writer: 'electron',
          kind: 'full_upgrade',
          operationId,
          stage: 'preparing',
          status: 'in_progress',
          createdAt: now,
          target: {
            ...identity,
            platform: 'win32-x64',
            lastSuccessfulAppVersion: target.originAppVersion,
            sourceChannel: 'release',
          },
          baseline: { ...proof.baseline, capturedAt: now },
          lock: {
            ...proof.lock,
            path: `runtime-state/operations/${operationId}/native.uv.lock`,
            generatedAt: now,
            preservedVerbatim: true,
          },
          candidate: null as UpgradeCandidate | null,
          preservedPrevious: null,
          userDecisions: decision,
          processHandoff: {
            changeGateOwnerId: this.ownerId,
            owner,
            oldBackend: null as OldBackend | null,
          },
          backup: {
            executor: 'none',
            directories: ['config', 'data', 'history'],
            verifiedAtStop: 'pending',
            restoreRequiredBeforeConfigLoad: false,
          },
          failureEvidence: {
            outcome: 'none',
            excludedVersions: proof.excludedVersions,
            persistAsActiveNeedsRepair: false,
          },
          archiveSha256,
          timedResumeFrom: null as string | null,
        }
        journal.save(record)
        proof.claim()
        const group = new AbortController()
        const control = AbortSignal.any([group.signal, signal])
        const client = createRuntimeClient(runtime)
        // stop() 有自己的退出时限。超时后命令的 close 可能永远不来，不能再等同一个未决命令。
        let stopping: Promise<boolean> | undefined
        const stop = () =>
          (stopping ??= client.stop().then(
            () => !client.hasActiveSessions,
            () => false
          ))
        const aborted = new Promise<void>(resolve =>
          control.addEventListener('abort', () => resolve(), { once: true })
        )
        const watch = <T>(command: Promise<T>) =>
          Promise.race([
            command,
            aborted.then(async () => {
              if (await stop()) return command
              throw control.reason
            }),
          ])
        let workers: Promise<unknown>[] = []
        let shutdown: Shutdown | undefined
        let stopped = false
        try {
          const stopTasks = async () => {
            control.throwIfAborted()
            assertHeld()
            const state = await this.control('stop')
            control.throwIfAborted()
            decision.inFlightTaskPolicy = 'stop'
            this.inspect(state)
          }
          const gate = await this.control('begin')
          control.throwIfAborted()
          this.inspect(gate, true)
          // 在暂停接单后复核预检材料，失败时仍可恢复接单，不提前停止任务。
          await watch(proof.verify(client, control))
          control.throwIfAborted()
          if (decision.inFlightTaskPolicy === 'stop') await stopTasks()
          record.stage = 'draining_and_preparing'
          record.timedResumeFrom = gate.timedResumeFrom ?? null
          journal.save(record)
          this.progress({ phase: 'preparing' })
          const installer = download(control)
            .then(file => prepareInstaller(this.plan, file, control))
            .then(result => {
              control.throwIfAborted()
              this.progress({ download: 'verified' })
              return result
            })
          const environment = watch(prepareEnvironment(this.plan, client, control)).then(result => {
            control.throwIfAborted()
            this.progress({ environmentReady: true })
            return result
          })
          const artifacts = Promise.all([installer, environment]).then(([exe, env]) => {
            control.throwIfAborted()
            record.candidate = { ...exe, ...env.candidate }
            journal.save(record)
            return { selected: env.selected, candidate: record.candidate }
          })
          const drain = async () => {
            while (!this.state.drained || !record.candidate) {
              control.throwIfAborted()
              assertHeld()
              const { stopping, drained } = this.state
              if (stopping && !drained && decision.inFlightTaskPolicy === 'wait') {
                await stopTasks()
                journal.save(record)
                continue
              }
              await delay(700, undefined, { signal: control })
              this.inspect(await readDrain(base, control))
            }
          }
          const tasks = drain()
          workers = [installer, environment, artifacts, tasks]
          const [{ selected, candidate }] = await Promise.all([artifacts, tasks])
          await watch(proof.verify(client, control, selected))
          await inspectInstalledRelease(appRoot, target.originAppVersion)
          control.throwIfAborted()
          shutdown = this.plan.backend.reserveUpgradeShutdown()
          const { pid, startedAt } = await currentUpdateOwner(shutdown.pid)
          const latest = await readDrain(base, control)
          control.throwIfAborted()
          this.inspect(latest)
          if (!this.state.drained) throw new Error('任务尚未完成收尾')
          record.timedResumeFrom = latest.timedResumeFrom ?? null
          checkInstallMarker(appRoot)
          journal.save(record)
          this.progress({ phase: 'closing' })
          control.throwIfAborted()
          const accepted = await this.requestClose(shutdown)
          // 已请求关闭后，即使收到取消也必须等到原监督进程的终态。
          try {
            await shutdown.stop()
            stopped = true
          } catch (error) {
            throw new BackendRepairRequired(
              '无法确认后端正常退出，已保留升级记录。' +
                (error instanceof Error ? error.message : '请检查运行日志')
            )
          }
          if (!accepted) throw new Error('未能确认更新退出请求，已停止安装')
          record.processHandoff.oldBackend = {
            pid,
            startedAt,
            exitReason: 'update_restart',
            timedResumeFrom: record.timedResumeFrom,
            exitedAt: new Date().toISOString(),
          }
          control.throwIfAborted()
          record.stage = 'handoff_pending'
          record.status = 'waiting_handoff'
          journal.save(record)
          await inspectInstalledRelease(appRoot, target.originAppVersion)
          const executable = await verifyHandoffFiles(this.plan, candidate, control)
          journal.check()
          checkInstallMarker(appRoot)
          control.throwIfAborted()
          // 最后一次取消检查到 spawn 之间不让出事件循环。只等进程创建，安装器会反过来等本进程退出。
          this.progress({ phase: 'launching' })
          const { child, started } = startInstaller(executable, appRoot, operationId)
          await started
          this.launched = true
          child.unref()
        } catch (failure) {
          if (this.launched) throw failure
          group.abort()
          if (!(failure instanceof RecoveryUnconfirmed) && !lease.signal.aborted)
            this.progress({ phase: 'resuming' })
          const [results, confirmed] = await Promise.all([Promise.allSettled(workers), stop()])
          // 即使失锁也须收住本进程的写入；此后不再替新的持有人修改封口或操作记录。
          if (failure instanceof RecoveryUnconfirmed) throw failure
          assertHeld()
          try {
            if (stopped) {
              journal.check()
              await ensureInstallerIdle(
                join(appRoot, 'runtime', 'candidates', operationId, 'installer')
              )
              await inspectInstalledRelease(appRoot, target.originAppVersion)
              checkInstallMarker(appRoot)
            } else if (!(failure instanceof AdmissionRejected)) {
              await this.restore()
            }
            if (!confirmed) {
              record.status = 'needs_repair'
              Object.assign(record.failureEvidence, {
                outcome: 'prepare_failed',
                failedStage: record.stage,
                code: 'CANDIDATE_STOP_UNCONFIRMED',
                retryable: false,
                persistAsActiveNeedsRepair: true,
                recoveryResult: 'repair_required',
              })
              journal.save(record)
              throw new Error('无法确认候选进程已退出，已保留候选和原生锁')
            }
            journal.check()
            shutdown?.release()
            // 旧后端重新接单后才能结案。恢复未确认时保留本次操作、候选和原生锁。
            if (stopped) {
              try {
                await this.restart(record.timedResumeFrom)
              } catch (error) {
                record.status = 'needs_repair'
                Object.assign(record.failureEvidence, {
                  outcome: 'startup_failed',
                  failedStage: record.stage,
                  code: 'BACKEND_RESTART_FAILED',
                  retryable: false,
                  persistAsActiveNeedsRepair: true,
                  recoveryResult: 'repair_required',
                })
                journal.save(record)
                throw new BackendRepairRequired(
                  '原版本后端恢复失败，已保留升级记录。' +
                    (error instanceof Error ? error.message : '请检查运行日志')
                )
              }
            }
            const cancelled = signal.aborted
            Object.assign(record.failureEvidence, {
              outcome: cancelled ? 'cancelled' : 'prepare_failed',
              failedStage: cancelled ? null : record.stage,
              retryable: !cancelled,
            })
            record.stage = 'completed'
            record.status = 'cancelled'
            journal.save(record)
            const handoff = new OperationHandoff(coordinator, appRoot, dataRoot, operationId)
            if (await handoff.settle()) throw new Error('候选目录仍待清理')
            journal.archive(operationId)
            await proof.dispose()
          } catch (error) {
            if (error instanceof BackendRepairRequired) throw error
            throw new RecoveryUnconfirmed(
              '升级恢复未完成，已保留操作记录。' +
                (error instanceof Error ? error.message : '请检查后端状态')
            )
          }
          for (const result of results)
            if (result.status === 'rejected' && result.reason instanceof DownloadWriterUnconfirmed)
              throw result.reason
          throw failure
        }
      } finally {
        await unlock()
      }
    } finally {
      await coordinator.stop()
    }
  }
}
