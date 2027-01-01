import * as path from 'node:path'
import type { ReleaseQueryIssue } from './runtime/pluginConflictReport'
import type { RuntimeClient } from './runtime/client'
import type { OperationCommand } from './runtime/protocol'

const currentRoots = ['config', 'data'] as const
const legacyRoots = [...currentRoots, 'history'] as const

export function backupDirectories(capabilities?: readonly string[]) {
  return capabilities?.includes('operation.two_dir_backup.v1')
    ? [...currentRoots]
    : [...legacyRoots]
}

type Obj = Record<string, unknown>
function object(value: unknown): Obj {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error('操作记录或响应缺少对象')
  return Object.fromEntries(Object.entries(value))
}

function sameRoots(value: unknown, target: readonly string[]) {
  return (
    Array.isArray(value) &&
    value.length === target.length &&
    target.every((root, index) => value[index] === root)
  )
}

function checkedBackup(value: unknown, id: string, kind: string, online: boolean, twoDir: boolean) {
  const b = object(value)
  if (!sameRoots(b.directories, twoDir ? currentRoots : legacyRoots))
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

export function activeManifest(appRoot: string) {
  return path.join(appRoot, 'runtime-state', 'operations', 'active.json')
}

export class OperationFailure extends Error {
  constructor(
    readonly code: string,
    readonly failedStage: string,
    readonly retryable: boolean,
    message: string,
    readonly canSafelyResume = false,
    readonly queryIssues?: readonly ReleaseQueryIssue[]
  ) {
    super(message)
  }
}

type BackupRequest = { operationId: string; ownerId: string; instanceId: string }

export async function onlineBackup(
  request: BackupRequest,
  control: (endpoint: 'change-drain/backup', body: BackupRequest) => Promise<Response>,
  twoDir = false
) {
  let response: Response
  let payload: Obj
  try {
    response = await control('change-drain/backup', request)
    payload = object(await response.json())
  } catch (error) {
    // 等不到回执不代表归档已停止，更不能据此恢复接单。
    if (error instanceof Error && error.name === 'TimeoutError')
      throw new OperationFailure('BACKUP_TIMEOUT', 'backing_up', true, '等待数据备份结果超时')
    throw error
  }
  if (!response.ok) {
    const detail =
      typeof payload.detail === 'object' && payload.detail !== null ? object(payload.detail) : {}
    throw new OperationFailure(
      String(detail.code ?? 'BACKUP_FAILED'),
      'change-drain/backup',
      true,
      String(detail.message ?? response.statusText),
      detail.canSafelyResume === true
    )
  }
  const result = checkedBackup(
    payload.backup,
    request.operationId,
    'online_plugin_batch',
    true,
    twoDir
  )
  if (typeof payload.sourceDigest === 'string') result.beforeDigest = payload.sourceDigest
  return result
}

/** The caller persists checkpoints between these primitives and owns the operation lock. */
export class OperationHandoff {
  constructor(
    private readonly runtime: Pick<RuntimeClient, 'operation'>,
    private readonly dataRoot: string,
    private readonly id: string
  ) {}

  private async run(command: OperationCommand) {
    return (await this.checkedRun(command)).result.details
  }

  private async checkedRun(command: OperationCommand) {
    const r = await this.runtime.operation(command, this.id, this.dataRoot)
    if (
      r.protocolErrors.length ||
      r.result.operationId !== this.id ||
      r.hello.operationId !== this.id ||
      !r.hello.capabilities.includes('operation.handoff.v1')
    )
      throw new OperationFailure('HANDOFF_INVALID_RESULT', command, false, 'Runtime 操作身份不匹配')
    const details = r.result.details
    if (!r.success || r.exitCode !== 0)
      throw new OperationFailure(
        String(details.code ?? r.code),
        command,
        typeof details.retryable === 'boolean' ? details.retryable : r.result.retryable,
        r.result.message
      )
    return r
  }

  async verifyTakeover() {
    const result = await this.run('verify-takeover')
    if (result.oldBackendExited !== true) throw new Error('Runtime 未确认旧后端退出')
    return result
  }

  async quiescentBackup(kind: string, requested?: unknown) {
    const run = await this.checkedRun('backup-quiescent')
    const result = run.result.details
    if (result.oldBackendExited !== true) throw new Error('Runtime 未确认旧后端退出')
    // 旧批次的完整三目录快照可能由新版 Runtime 复用或重备。以已落盘的范围为准。
    const roots = requested === undefined ? backupDirectories(run.hello.capabilities) : requested
    const twoDir = sameRoots(roots, currentRoots)
    if (
      twoDir
        ? !run.hello.capabilities.includes('operation.two_dir_backup.v1')
        : !sameRoots(roots, legacyRoots)
    )
      throw new Error('备份目录清单无效')
    return checkedBackup(result.backup, this.id, kind, false, twoDir)
  }

  async swap() {
    const result = await this.run('swap')
    if (
      result.oldBackendExited === true &&
      result.nextStage === 'preparing' &&
      result.previousParked === true
    )
      return result
    if (result.oldBackendExited !== true || result.nextStage !== 'verifying_boot')
      throw new Error('Runtime 未确认候选换入')
    return result
  }

  async recover() {
    const result = await this.run('recover')
    if (result.recoveryResult === 'restored_previous' && result.dataRestored !== true)
      throw new Error('Runtime 未确认同批数据已还原')
    return result
  }

  async latestBackup() {
    const { backup } = await this.run('latest-backup')
    if (!backup || typeof backup !== 'object') return
    const b = backup as Record<string, unknown>
    if (
      typeof b.backupId !== 'string' ||
      !/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(b.backupId) ||
      typeof b.archiveSha256 !== 'string' ||
      !/^sha256:[0-9a-f]{64}$/.test(b.archiveSha256) ||
      typeof b.completedAt !== 'string' ||
      !Number.isFinite(Date.parse(b.completedAt))
    )
      return
    return { id: b.backupId, sha256: b.archiveSha256, completedAt: b.completedAt }
  }

  async restoreBackup() {
    const result = await this.run('restore-backup')
    if (result.oldBackendExited !== true || result.dataRestored !== true)
      throw new Error('未确认历史数据备份还原完成')
  }

  async pruneBackups() {
    const result = await this.run('prune-backups')
    if (result.rotationFailed) throw new Error('部分历史操作备份未能清理')
  }

  async discardCandidate() {
    const result = await this.run('discard-candidate')
    if (result.cleanupPending !== false) throw new Error('候选仍被占用，请稍后重试')
  }

  async settle() {
    const result = await this.run('settle')
    if (typeof result.cleanupPending !== 'boolean') throw new Error('Runtime 未确认结案清理')
    return result.cleanupPending
  }
}
