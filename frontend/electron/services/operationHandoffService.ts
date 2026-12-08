import * as fs from 'node:fs'
import * as path from 'node:path'
import { randomUUID } from 'node:crypto'
import { compareVersions } from './updateVersion'
import { patchConfigFile, withConfigWriteBarrier } from '../utils/configFile'
import type { RuntimeClient, RuntimeRunResult } from './runtime/client'
import type { OperationCommand } from './runtime/protocol'

type Obj = Record<string, unknown>
const ulid = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/
const sha = /^[a-f0-9]{40}$/
const kinds = [
  'first_run',
  'existing_install_repair',
  'online_plugin_batch',
  'same_sdk_hot_update',
  'full_upgrade',
]
const stages = [
  'preparing',
  'draining_and_preparing',
  'backing_up',
  'handoff_pending',
  'swapping',
  'verifying_boot',
  'rolling_back',
  'completed',
]

function object(value: unknown): Obj {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error('操作记录或响应缺少对象')
  return Object.fromEntries(Object.entries(value))
}

function read(file: string): unknown {
  return JSON.parse(fs.readFileSync(file, 'utf8'))
}

function publish(file: string, value: unknown) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const tmp = file + '.' + randomUUID() + '.tmp'
  try {
    fs.writeFileSync(tmp, JSON.stringify(value, null, 2), { flag: 'wx', flush: true })
    fs.renameSync(tmp, file)
  } finally {
    fs.rmSync(tmp, { force: true })
  }
}

function parseActive(value: unknown) {
  const a = object(value)
  if (
    a.schemaVersion !== 1 ||
    a.handoffProtocol !== 1 ||
    a.writer !== 'electron' ||
    typeof a.operationId !== 'string' ||
    !ulid.test(a.operationId) ||
    typeof a.kind !== 'string' ||
    !kinds.includes(a.kind) ||
    typeof a.stage !== 'string' ||
    !stages.includes(a.stage) ||
    typeof a.status !== 'string' ||
    ![
      'in_progress',
      'waiting_handoff',
      'ready',
      'needs_repair',
      'rolled_back',
      'cancelled',
    ].includes(a.status)
  )
    throw new Error('操作记录版本、标识或检查点无效')
  const target = object(a.target)
  if (
    typeof target.appVersion !== 'string' ||
    !/^v?\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$/.test(target.appVersion)
  )
    throw new Error('目标版本无效')
  return {
    ...a,
    operationId: a.operationId,
    kind: a.kind,
    stage: a.stage,
    status: a.status,
    target: {
      ...target,
      appVersion: target.appVersion,
      targetSourceCommit: target.targetSourceCommit,
      lastSuccessfulAppVersion: target.lastSuccessfulAppVersion,
    },
    backup: object(a.backup),
    processHandoff: object(a.processHandoff),
    userDecisions: object(a.userDecisions),
    failureEvidence: object(a.failureEvidence),
    preservedPrevious: a.preservedPrevious,
    candidate: a.candidate == null ? null : object(a.candidate),
  }
}

function checkedBackup(value: unknown, id: string, kind: string, online: boolean) {
  const b = object(value)
  if (JSON.stringify(b.directories) !== JSON.stringify(['config', 'data', 'history']))
    throw new Error('备份目录清单无效')
  if (
    kind === 'first_run' &&
    !online &&
    b.executor === 'none' &&
    b.verifiedAtStop === 'not_needed' &&
    b.backupId === null &&
    b.archivePath === null &&
    b.archiveSha256 === null &&
    b.completedAt === null &&
    b.restoreRequiredBeforeConfigLoad === false
  )
    return b
  const validState =
    b.executor === 'python_online'
      ? online
        ? b.verifiedAtStop === 'pending'
        : b.verifiedAtStop === 'reused' || b.verifiedAtStop === 'rebacked_up'
      : !online && b.executor === 'runtime_startup' && b.verifiedAtStop === 'created_quiescent'
  if (
    !validState ||
    b.backupId !== id ||
    b.archivePath !== 'backup/AUTO-MAS-op-' + id + '.zip' ||
    typeof b.archiveSha256 !== 'string' ||
    !/^sha256:[0-9a-f]{64}$/.test(b.archiveSha256) ||
    typeof b.completedAt !== 'string' ||
    !Number.isFinite(Date.parse(b.completedAt)) ||
    typeof b.restoreRequiredBeforeConfigLoad !== 'boolean'
  )
    throw new Error('同批备份响应无效')
  return b
}

function samePath(left: string, right: string): boolean {
  const a = path.resolve(left)
  const b = path.resolve(right)
  return process.platform === 'win32' ? a.toLowerCase() === b.toLowerCase() : a === b
}

export function activeManifest(appRoot: string) {
  return path.join(appRoot, 'runtime-state', 'operations', 'active.json')
}

function skippedCommits(file: string): string[] {
  const commits = fs.existsSync(file) ? read(file) : []
  if (!Array.isArray(commits) || !commits.every(x => typeof x === 'string' && sha.test(x)))
    throw new Error('跳过提交列表损坏')
  return commits
}

export function beginOperation(appRoot: string, value: unknown) {
  const a = parseActive(value)
  if (
    !['preparing', 'draining_and_preparing', 'backing_up'].includes(a.stage) ||
    a.status !== 'in_progress' ||
    !a.userDecisions.confirmedAt ||
    !a.candidate
  )
    throw new Error('操作尚未确认候选')
  const file = activeManifest(appRoot)
  if (a.kind === 'same_sdk_hot_update') {
    const commit = a.target.targetSourceCommit
    if (typeof commit !== 'string' || !sha.test(commit)) throw new Error('热更目标提交无效')
    if (skippedCommits(path.join(path.dirname(file), 'skipped-commits.json')).includes(commit))
      throw new Error('该热更提交已回退')
  }
  if (
    fs.existsSync(file) ||
    fs.existsSync(path.join(path.dirname(file), 'history', a.operationId + '.json'))
  )
    throw new Error('当前操作已存在或已结案')
  publish(file, a)
}

class OperationFailure extends Error {
  constructor(
    readonly code: string,
    readonly failedStage: string,
    readonly retryable: boolean,
    message: string,
    readonly canSafelyResume = false
  ) {
    super(message)
  }
}

export interface HandoffHost {
  appRoot: string
  dataRoot: string
  version: string
  runtime: Pick<RuntimeClient, 'run' | 'operation'>
  online: boolean
  backendPid: number | null
  drainTimeoutMs?: number
  signal?: AbortSignal
  verifyInstalledTarget?(targetVersion: string, operationId: string): Promise<boolean>
  control(endpoint: string, body?: Obj): Promise<Response>
  shutdown(oldInstance?: boolean): Promise<void>
  start(
    env: NodeJS.ProcessEnv,
    useManagedSource: boolean
  ): Promise<{ success: boolean; error?: string; code?: string }>
  progress(message: string): void
}

function waitDelay(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.resolve()
  return new Promise(resolve => {
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      resolve()
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

export async function runOperation(host: HandoffHost) {
  const manifest = activeManifest(host.appRoot)
  const configPath = path.join(host.dataRoot, 'config', 'frontend_config.json')
  let config: Obj | null = null
  let configError: unknown = null
  if (fs.existsSync(configPath)) {
    try {
      config = object(read(configPath))
    } catch (error) {
      configError = error
    }
  }
  if (
    typeof config?.initializedVersion === 'string' &&
    compareVersions(host.version, config.initializedVersion) < 0
  )
    throw new Error('当前主程序低于上次成功版本')
  const a = parseActive(read(manifest))
  if (configError && !['verifying_boot', 'rolling_back'].includes(a.stage)) throw configError
  const id = a.operationId
  const ownerId = 'operation:' + id
  const save = () => publish(manifest, { ...a, updatedAt: new Date().toISOString() })
  const archive = () => {
    publish(path.join(path.dirname(manifest), 'history', id + '.json'), {
      ...a,
      updatedAt: new Date().toISOString(),
    })
    fs.unlinkSync(manifest)
  }
  const rpc = async (cmd: OperationCommand) => {
    let r: RuntimeRunResult
    try {
      r = await host.runtime.operation(cmd, id, host.dataRoot)
    } catch (error) {
      throw new OperationFailure(
        'HANDOFF_RESULT_MISSING',
        cmd,
        true,
        error instanceof Error ? error.message : String(error)
      )
    }
    if (
      !r.success ||
      r.exitCode !== 0 ||
      r.protocolErrors.length ||
      r.result.operationId !== id ||
      r.hello.operationId !== id ||
      !r.hello.capabilities.includes('operation.handoff.v1')
    )
      throw new OperationFailure(
        typeof r.result.details.code === 'string'
          ? r.result.details.code
          : r.code === 'OK'
            ? 'HANDOFF_INVALID_RESULT'
            : r.code,
        String(r.result.details.failedStage ?? cmd),
        typeof r.result.details.retryable === 'boolean'
          ? r.result.details.retryable
          : r.result.retryable,
        r.result.message
      )
    return r.result.details
  }
  async function control(endpoint: string, body?: Obj) {
    return readControl(endpoint, await host.control(endpoint, body))
  }
  async function readControl(endpoint: string, response: Response) {
    const payload = object(await response.json())
    if (!response.ok) {
      const d = typeof payload.detail === 'object' ? object(payload.detail) : {}
      throw new OperationFailure(
        String(d.code ?? d.reason ?? 'CHANGE_CONTROL_FAILED'),
        endpoint,
        true,
        String(d.message ?? response.statusText),
        d.canSafelyResume === true
      )
    }
    return payload
  }
  const checkpoint = (stage: string) => {
    publish(manifest, { ...a, stage, updatedAt: new Date().toISOString() })
    a.stage = stage
  }
  const oldBackend =
    a.processHandoff.oldBackend == null ? null : object(a.processHandoff.oldBackend)
  const start = async (restore: boolean) => {
    const result = await host.start(
      {
        AUTO_MAS_OPERATION_ID: id,
        AUTO_MAS_APP_ROOT: host.appRoot,
        AUTO_MAS_START_REASON:
          oldBackend?.exitReason === 'normal' || oldBackend?.exitReason === 'restart'
            ? oldBackend.exitReason
            : oldBackend
              ? 'update_restart'
              : 'normal',
        AUTO_MAS_RESTORE_MANIFEST: restore ? manifest : undefined,
        AUTO_MAS_DATA_ROOT: host.dataRoot,
        AUTO_MAS_TIMED_RESUME_FROM:
          typeof oldBackend?.timedResumeFrom === 'string' ? oldBackend.timedResumeFrom : undefined,
      },
      a.kind === 'same_sdk_hot_update' ||
        a.kind === 'full_upgrade' ||
        !!a.candidate?.stagedSourceDir
    )
    if (!result.success)
      throw new OperationFailure(
        result.code ?? 'BUSINESS_START_FAILED',
        'verifying_boot',
        false,
        result.error ?? '业务启动失败'
      )
  }
  function evidence() {
    return {
      operationId: id,
      failedStage:
        typeof a.failureEvidence.failedStage === 'string'
          ? a.failureEvidence.failedStage
          : undefined,
      code: typeof a.failureEvidence.code === 'string' ? a.failureEvidence.code : undefined,
      retryable: a.failureEvidence.retryable === true,
      recoveryResult:
        typeof a.failureEvidence.recoveryResult === 'string'
          ? a.failureEvidence.recoveryResult
          : undefined,
      backup: a.backup,
      preservedPrevious: a.preservedPrevious,
    }
  }
  const toFailure = (error: unknown) =>
    error instanceof OperationFailure
      ? error
      : new OperationFailure(
          'HANDOFF_FAILED',
          a.stage,
          true,
          error instanceof Error ? error.message : String(error)
        )
  const tryArchive = (needsStart = false) => {
    try {
      archive()
      return { success: true, ...evidence(), ...(needsStart ? { needsStart: true } : {}) }
    } catch (error) {
      const failure = toFailure(error)
      return {
        success: true,
        ...evidence(),
        ...(needsStart ? { needsStart: true } : {}),
        cleanupPending: true,
        error: failure.message,
        code: failure.code,
      }
    }
  }
  const cancelAndArchive = (message: string) => {
    a.status = 'cancelled'
    a.stage = 'completed'
    a.failureEvidence.recoveryResult = 'not_needed'
    save()
    archive()
    return { success: false, ...evidence(), error: message }
  }
  let booted = false
  let gateOpened = false
  if (a.status === 'needs_repair')
    return { success: false, error: '环境变更需要修复', ...evidence() }
  if (a.stage !== 'completed') {
    try {
      if (
        ['preparing', 'draining_and_preparing'].includes(a.stage) &&
        (!host.online || !a.userDecisions.confirmedAt || !a.candidate)
      )
        throw new OperationFailure('CANDIDATE_NOT_CONFIRMED', a.stage, true, '需要重新确认候选')
      if (
        a.kind === 'full_upgrade' &&
        [
          'preparing',
          'draining_and_preparing',
          'backing_up',
          'handoff_pending',
          'swapping',
        ].includes(a.stage) &&
        (compareVersions(host.version, a.target.appVersion) !== 0 ||
          !(await host.verifyInstalledTarget?.(a.target.appVersion, id).catch(() => false)))
      )
        return {
          success: false,
          ...evidence(),
          failedStage: 'verify-takeover',
          code: 'INSTALLER_INCOMPLETE',
          retryable: true,
          error: '尚未确认安装结束且目标版本文件完整',
        }
      const version: RuntimeRunResult = await host.runtime.run(['version'])
      if (!version.success || !version.hello.capabilities.includes('operation.handoff.v1'))
        throw new OperationFailure(
          'HANDOFF_UNSUPPORTED',
          'verify-takeover',
          false,
          'Runtime 缺少操作交接能力'
        )
      if (
        [
          'preparing',
          'draining_and_preparing',
          'backing_up',
          'handoff_pending',
          'swapping',
        ].includes(a.stage)
      ) {
        await withConfigWriteBarrier(configPath, async () => {
          if (
            ['preparing', 'draining_and_preparing', 'backing_up', 'handoff_pending'].includes(
              a.stage
            )
          ) {
            if (host.online) {
              if (!host.backendPid || oldBackend?.pid !== host.backendPid)
                throw new Error('待关闭后端与监督实例不匹配')
              const health = await control('health')
              const caps = object(health.capabilities ?? {})
              if (
                caps.operationOnlineBackup !== 1 &&
                a.kind !== 'full_upgrade' &&
                caps.operationPreConfigRestore !== 1
              )
                throw new OperationFailure(
                  'HANDOFF_UNSUPPORTED',
                  'preparing',
                  false,
                  '旧后端缺少配置前还原能力，无法安全走停稳降级'
                )
              const policy = a.userDecisions.inFlightTaskPolicy ?? 'wait'
              gateOpened = true
              let gateResponse: Response
              try {
                gateResponse = await host.control('change-drain/begin', { ownerId, policy })
              } catch (err) {
                if (!host.signal?.aborted) throw err
                let snap: Obj | null = null
                try {
                  snap = await control('change-drain')
                } catch {
                  snap = null
                }
                if (snap && snap.active === true && snap.ownerId === ownerId)
                  throw new OperationFailure(
                    'OPERATION_CANCELLED',
                    a.stage,
                    true,
                    '应用正在关闭，取消停接单',
                    true
                  )
                if (snap && snap.active === false) {
                  gateOpened = false
                  throw new OperationFailure(
                    'OPERATION_CANCELLED',
                    a.stage,
                    true,
                    '应用正在关闭，操作已取消'
                  )
                }
                throw new OperationFailure(
                  'OPERATION_CANCELLED',
                  a.stage,
                  true,
                  '应用正在关闭，无法确认封口状态'
                )
              }
              if (gateResponse.status === 404 && caps.operationOnlineBackup !== 1) {
                oldBackend.exitReason = 'normal'
                a.processHandoff.oldBackend = oldBackend
                host.progress('旧后端缺少停接单能力，将受控停机后备份；定时任务可能需要手动续跑')
                checkpoint('handoff_pending')
                await host.shutdown(true)
              } else {
                let gate = await readControl('change-drain/begin', gateResponse)
                const instanceId = gate.instanceId
                const deadline = Date.now() + (host.drainTimeoutMs ?? 30 * 60 * 1000)
                while (
                  !host.signal?.aborted &&
                  gate.active === true &&
                  gate.ownerId === ownerId &&
                  gate.instanceId === instanceId &&
                  !gate.stopError &&
                  gate.isDrained === false &&
                  Date.now() < deadline
                ) {
                  await waitDelay(500, host.signal)
                  if (host.signal?.aborted) break
                  try {
                    gate = await control('change-drain')
                  } catch (err) {
                    if (host.signal?.aborted) break
                    throw err
                  }
                }
                if (host.signal?.aborted)
                  throw new OperationFailure(
                    'OPERATION_CANCELLED',
                    a.stage,
                    true,
                    '应用正在关闭，取消等待在途任务排空',
                    true
                  )
                const sameOwnedGate =
                  !!oldBackend &&
                  !!instanceId &&
                  gate.active === true &&
                  gate.ownerId === ownerId &&
                  gate.instanceId === instanceId
                if (!sameOwnedGate) throw new Error('无法确认旧后端身份或封口持有者')
                if (gate.isDrained !== true || gate.stopError)
                  throw new OperationFailure(
                    'CHANGE_DRAIN_FAILED',
                    a.stage,
                    false,
                    gate.stopError ? String(gate.stopError) : '等待在途任务排空超时',
                    true
                  )
                oldBackend.timedResumeFrom = gate.timedResumeFrom
                oldBackend.exitReason = 'update_restart'
                oldBackend.exitedAt = null
                a.processHandoff.oldBackend = oldBackend
                checkpoint('backing_up')
                if (caps.operationOnlineBackup === 1) {
                  const batch = await control('change-drain/backup', {
                    operationId: id,
                    ownerId,
                    instanceId,
                  })
                  a.backup = checkedBackup(batch.backup, id, a.kind, true)
                } else {
                  host.progress('旧后端缺少在线备份能力，将停机备份；定时任务可能需要手动续跑')
                }
                checkpoint('handoff_pending')
                await control('close', { reason: 'update_restart' })
                await host.shutdown(true)
              }
            }
            const exit = await rpc('verify-takeover')
            if (exit.oldBackendExited !== true) throw new Error('旧进程退出未经确认')
            if (oldBackend && !oldBackend.exitedAt) {
              oldBackend.exitedAt = new Date().toISOString()
              a.processHandoff.oldBackend = oldBackend
            }
            checkpoint('backing_up')
            const quiescent = await rpc('backup-quiescent')
            a.backup = checkedBackup(quiescent.backup, id, a.kind, false)
            checkpoint('swapping')
          }
          if (a.stage === 'swapping') {
            const swap = await rpc('swap')
            if (swap.nextStage !== 'verifying_boot' || swap.oldBackendExited !== true)
              throw new Error('Runtime 未确认候选换入')
            a.preservedPrevious =
              a.kind === 'first_run' && !swap.preservedPrevious
                ? null
                : object(swap.preservedPrevious)
            checkpoint('verifying_boot')
          }
        })
        if (a.stage === 'verifying_boot') {
          try {
            await start(false)
            booted = true
          } catch (error) {
            a.failureEvidence = {
              ...a.failureEvidence,
              outcome: 'startup_failed',
              failedStage: 'verifying_boot',
              code: error instanceof OperationFailure ? error.code : 'BUSINESS_START_FAILED',
              retryable: false,
            }
          }
        }
      }
      if (a.stage === 'verifying_boot' && !booted) {
        if (a.failureEvidence.outcome !== 'startup_failed') {
          a.failureEvidence = {
            ...a.failureEvidence,
            outcome: 'startup_failed',
            failedStage: 'verifying_boot',
            code: 'INTERRUPTED_BOOT',
            retryable: false,
          }
        }
        if (a.kind === 'first_run' && a.backup.executor === 'none') {
          await host.shutdown()
          a.failureEvidence.recoveryResult = 'repair_required'
          a.status = 'needs_repair'
          save()
          return { success: false, error: '首次安装启动失败，需要修复', ...evidence() }
        }
        checkpoint('rolling_back')
      }
      if (a.stage === 'rolling_back') {
        await host.shutdown()
        const outcome = await withConfigWriteBarrier(configPath, async () => {
          const recovery = await rpc('recover')
          a.failureEvidence.recoveryResult = recovery.recoveryResult
          if (
            recovery.recoveryResult === 'retained_new_sdk_restored_data' ||
            recovery.recoveryResult === 'repair_required'
          ) {
            a.status = 'needs_repair'
            save()
            return { success: false, error: '升级失败，需重新求解环境', ...evidence() }
          }
          if (
            recovery.recoveryResult !== 'restored_previous' ||
            a.kind === 'full_upgrade' ||
            typeof recovery.restoreManifest !== 'string' ||
            !samePath(recovery.restoreManifest, manifest)
          )
            throw new Error('未确认旧环境恢复')
          if (a.kind === 'same_sdk_hot_update') {
            const commit = recovery.skippedCommit
            if (
              typeof commit !== 'string' ||
              !sha.test(commit) ||
              commit !== a.target.targetSourceCommit
            )
              throw new Error('回退提交标识不匹配')
            const file = path.join(path.dirname(manifest), 'skipped-commits.json')
            const previous = skippedCommits(file)
            publish(file, [...new Set([...previous, commit])])
          }
          a.backup.restoreRequiredBeforeConfigLoad = true
          save()
          await start(true)
          return null
        })
        if (outcome) return outcome
        a.backup.restoreRequiredBeforeConfigLoad = false
        a.stage = 'completed'
        a.status = 'rolled_back'
        save()
        return tryArchive()
      }
      if (booted) {
        const settledEvidence = {
          ...a.failureEvidence,
          outcome: 'none',
          failedStage: null,
          code: null,
          retryable: false,
          recoveryResult: 'not_needed',
        }
        publish(manifest, {
          ...a,
          failureEvidence: settledEvidence,
          status: 'ready',
          stage: 'completed',
          updatedAt: new Date().toISOString(),
        })
        a.failureEvidence = settledEvidence
        a.status = 'ready'
        a.stage = 'completed'
      }
      if (a.stage !== 'completed') throw new Error('无法接管当前检查点')
    } catch (error) {
      const failure = toFailure(error)
      a.failureEvidence = {
        ...a.failureEvidence,
        failedStage: failure.failedStage,
        code: failure.code,
        retryable: failure.retryable,
        outcome:
          a.stage === 'rolling_back'
            ? 'startup_failed'
            : a.stage === 'swapping'
              ? 'swap_failed'
              : 'prepare_failed',
        recoveryResult: 'repair_required',
      }
      if (host.online && !gateOpened && ['preparing', 'draining_and_preparing'].includes(a.stage)) {
        try {
          return cancelAndArchive(failure.message)
        } catch {
          // 归档失败时保留原有错误回落逻辑
        }
      }
      if (
        failure.canSafelyResume &&
        ['preparing', 'draining_and_preparing', 'backing_up'].includes(a.stage)
      ) {
        try {
          const aborted = await control('change-drain/abort', { ownerId })
          if (aborted.active !== false || aborted.ownerId != null)
            throw new Error('旧实例未确认恢复接单')
          return cancelAndArchive(failure.message)
        } catch {
          // 未收到解除封口确认：若尚未进入停机/换入，保留可重试检查点；否则留给修复页。
          if (['preparing', 'draining_and_preparing'].includes(a.stage)) {
            a.status = 'in_progress'
            save()
            return { success: false, ...evidence(), error: failure.message }
          }
        }
      }
      // 仅对明确可重试的跨进程/文件占用/回执丢失错误保留 in_progress，允许下次接管按磁盘身份收敛。
      const resumableCodes = new Set([
        'HANDOFF_RESULT_MISSING',
        'DIRECTORY_OCCUPIED',
        'BACKEND_STILL_RUNNING',
        'BACKEND_EXIT_UNCONFIRMED',
        'MUTATION_LOCK_UNAVAILABLE',
        'RENAME_FAILED',
        'ENVIRONMENT_STATE_FAILED',
        'BACKUP_FAILED',
        'RESTORE_FAILED',
      ])
      const canResumeCheckpoint =
        failure.code === 'HANDOFF_RESULT_MISSING' ||
        (failure.code === 'OPERATION_CANCELLED' &&
          ['preparing', 'draining_and_preparing'].includes(a.stage)) ||
        (failure.retryable &&
          resumableCodes.has(failure.code) &&
          ['backing_up', 'handoff_pending', 'swapping', 'rolling_back'].includes(a.stage))
      a.status = canResumeCheckpoint ? 'in_progress' : 'needs_repair'
      save()
      return { success: false, ...evidence(), error: failure.message }
    }
  }
  // 终态结案收尾：active.json 已落盘 completed，后续任何错误都不再覆写为 needs_repair。
  if (a.status === 'ready') {
    try {
      patchConfigFile(configPath, { initializedVersion: a.target.appVersion })
      a.target.lastSuccessfulAppVersion = a.target.appVersion
      a.backup.restoreRequiredBeforeConfigLoad = false
      save()
    } catch (error) {
      const failure = toFailure(error)
      return { success: false, ...evidence(), error: failure.message, code: failure.code }
    }
    try {
      const cleanup = await rpc('settle')
      if (typeof cleanup.cleanupPending !== 'boolean') throw new Error('Runtime 未确认清理结果')
      if (!booted && !host.online) {
        await start(false)
        booted = true
      }
      if (!cleanup.cleanupPending) archive()
      return { success: true, ...evidence(), cleanupPending: cleanup.cleanupPending }
    } catch (error) {
      const failure = toFailure(error)
      if (!booted && !host.online && failure.failedStage === 'settle') {
        try {
          await start(false)
          booted = true
        } catch (startError) {
          return {
            success: false,
            ...evidence(),
            error: String(startError),
            cleanupPending: true,
          }
        }
      }
      return {
        success: booted || host.online,
        ...evidence(),
        cleanupPending: true,
        error: failure.message,
        code: failure.code,
      }
    }
  }
  if (a.status === 'cancelled' || a.status === 'rolled_back')
    return tryArchive(!booted && !host.online)
  throw new Error('结案状态无效')
}
