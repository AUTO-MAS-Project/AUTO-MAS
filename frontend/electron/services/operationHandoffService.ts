import * as fs from 'node:fs'
import * as path from 'node:path'
import { randomUUID } from 'node:crypto'
import type { RuntimeClient } from './runtime/client'
import type { OperationCommand } from './runtime/protocol'

export const ULID_PATTERN = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/
export const COMMIT_PATTERN = /^[0-9a-f]{40}$/
export const HEX64_PATTERN = /^[0-9a-f]{64}$/
export const SHA256_DIGEST_PATTERN = /^sha256:[0-9a-f]{64}$/
export const isStringArray = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every(item => typeof item === 'string')

type Obj = Record<string, unknown>
function object(value: unknown): Obj {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error('操作记录或响应缺少对象')
  return Object.fromEntries(Object.entries(value))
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
    !SHA256_DIGEST_PATTERN.test(b.archiveSha256) ||
    typeof b.completedAt !== 'string' ||
    !Number.isFinite(Date.parse(b.completedAt)) ||
    typeof b.restoreRequiredBeforeConfigLoad !== 'boolean'
  )
    throw new Error('同批备份响应无效')
  return b
}

export async function samePath(left: string, right: string) {
  if (!path.isAbsolute(left) || !path.isAbsolute(right)) return false
  const [a, b] = await Promise.all([fs.promises.realpath(left), fs.promises.realpath(right)])
  return process.platform === 'win32' ? a.toLowerCase() === b.toLowerCase() : a === b
}

export function activeManifest(appRoot: string) {
  return path.resolve(appRoot, 'runtime-state', 'operations', 'active.json')
}

export async function readActiveManifest(appRoot: string) {
  const file = activeManifest(appRoot)
  const stats = await fs.promises.lstat(file).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') throw error
  })
  if (!stats) return
  if (!stats.isFile() || stats.size > 4 * 1024 * 1024) throw new Error('启动交接记录文件无效')
  const revision = await fs.promises.readFile(file, 'utf8')
  const manifest: unknown = JSON.parse(revision)
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest))
    throw new Error('启动交接记录格式无效')
  return { manifest: manifest as Record<string, unknown>, revision }
}

export function assertCheckpoint(file: string, revision: string) {
  if (!fs.lstatSync(file).isFile() || fs.readFileSync(file, 'utf8') !== revision)
    throw new OperationFailure(
      'STARTUP_HANDOFF_CHANGED',
      'startup.handoff',
      false,
      '启动交接记录已变化，请重试。'
    )
}

export function replaceCheckpoint(
  file: string,
  previous: string | undefined,
  manifest: Record<string, unknown>,
  assertHeld: () => void
) {
  const next = JSON.stringify({ ...manifest, updatedAt: new Date().toISOString() }, null, 2)
  const temporary = file + '.' + randomUUID() + '.tmp'
  assertHeld()
  try {
    fs.writeFileSync(temporary, next, { encoding: 'utf8', flag: 'wx', flush: true })
    assertHeld()
    if (previous === undefined) fs.linkSync(temporary, file)
    else {
      assertCheckpoint(file, previous)
      fs.renameSync(temporary, file)
    }
  } finally {
    fs.rmSync(temporary, { force: true })
  }
  return next
}

export function ownedOperationDirectory(appRoot: string, operationId: string) {
  const dir = path.join(path.dirname(activeManifest(appRoot)), operationId)
  fs.mkdirSync(dir, { recursive: true })
  return dir
}

/** 先保留原始证据，调用方再按同一 revision 完成替换或归档。 */
export function preserveCheckpoint(
  appRoot: string,
  completed: { operationId: string; revision: string },
  assertHeld: () => void
) {
  assertHeld()
  const file = activeManifest(appRoot)
  const history = path.join(path.dirname(file), 'history')
  fs.mkdirSync(history, { recursive: true })
  if (
    !fs.lstatSync(history).isDirectory() ||
    path.relative(
      path.join(fs.realpathSync(path.dirname(file)), 'history'),
      fs.realpathSync(history)
    )
  )
    throw new Error('交接历史目录身份无效')
  const archive = path.join(history, completed.operationId + '.json')
  assertCheckpoint(file, completed.revision)
  try {
    fs.linkSync(file, archive)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
    if (!fs.lstatSync(archive).isFile() || fs.readFileSync(archive, 'utf8') !== completed.revision)
      throw new Error('交接历史记录与当前记录不同')
  }
  return file
}

const COMMIT = COMMIT_PATTERN
const MAX_SKIP_LIST_BYTES = 256 * 1024

function readSkippedCommits(file: string): string[] {
  try {
    const info = fs.lstatSync(file)
    if (!info.isFile() || info.size >= MAX_SKIP_LIST_BYTES) throw new Error('热更跳过记录无效')
    const ledger = object(JSON.parse(fs.readFileSync(file, 'utf8')))
    if (
      ledger.schemaVersion !== 1 ||
      !Array.isArray(ledger.commits) ||
      !ledger.commits.every(value => typeof value === 'string' && COMMIT.test(value))
    )
      throw new Error('热更跳过记录无效')
    return ledger.commits
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []
    throw error
  }
}

export function isSkippedHotUpdate(appRoot: string, commit: string): boolean {
  const file = path.join(path.dirname(activeManifest(appRoot)), 'skipped-commits.json')
  return readSkippedCommits(file).includes(commit.toLowerCase())
}

export function recordSkippedCommit(appRoot: string, expectedCommit: unknown, commit: unknown) {
  if (typeof commit !== 'string' || !COMMIT.test(commit) || expectedCommit !== commit)
    throw new Error('Runtime 返回的失败提交与热更记录不一致')

  const file = path.join(path.dirname(activeManifest(appRoot)), 'skipped-commits.json')
  const commits = readSkippedCommits(file)
  if (commits.includes(commit)) return

  const next = JSON.stringify({ schemaVersion: 1, commits: [...commits, commit] })
  if (Buffer.byteLength(next) >= MAX_SKIP_LIST_BYTES) throw new Error('热更跳过记录超过大小限制')
  const tmp = file + '.' + randomUUID() + '.tmp'
  try {
    fs.writeFileSync(tmp, next, { encoding: 'utf8', flag: 'wx', mode: 0o600, flush: true })
    fs.renameSync(tmp, file)
  } finally {
    fs.rmSync(tmp, { force: true })
  }
}

export class OperationFailure extends Error {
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

type BackupRequest = { operationId: string; ownerId: string; instanceId: string }

export async function onlineBackup(
  request: BackupRequest,
  control: (endpoint: 'change-drain/backup', body: BackupRequest) => Promise<Response>
) {
  const response = await control('change-drain/backup', request)
  const payload = object(await response.json())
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
  return checkedBackup(payload.backup, request.operationId, 'online_plugin_batch', true)
}

/** The caller persists checkpoints between these primitives and owns the operation lock. */
export class OperationHandoff {
  constructor(
    private readonly runtime: Pick<RuntimeClient, 'operation'>,
    private readonly appRoot: string,
    private readonly dataRoot: string,
    private readonly id: string
  ) {}

  private async run(command: OperationCommand) {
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
    return details
  }

  async verifyTakeover() {
    const result = await this.run('verify-takeover')
    if (result.oldBackendExited !== true) throw new Error('Runtime 未确认旧后端退出')
    return result
  }

  async seedFirstRunSource(commit: string) {
    const result = await this.run('seed-source')
    if (result.oldBackendExited !== true || result.sourceCommit !== commit)
      throw new OperationFailure(
        'STARTUP_PRESET_SOURCE_MISMATCH',
        'workspace.verify',
        false,
        'Runtime 未确认初次安装的现役源码提交。'
      )
  }

  async quiescentBackup(kind: string) {
    const result = await this.run('backup-quiescent')
    if (result.oldBackendExited !== true) throw new Error('Runtime 未确认旧后端退出')
    return checkedBackup(result.backup, this.id, kind, false)
  }

  async swap() {
    const result = await this.run('swap')
    if (result.oldBackendExited !== true || result.nextStage !== 'verifying_boot')
      throw new Error('Runtime 未确认候选换入')
    return result
  }

  async recover() {
    const result = await this.run('recover')
    if (
      result.recoveryResult === 'restored_previous' &&
      (typeof result.restoreManifest !== 'string' ||
        !(await samePath(result.restoreManifest, activeManifest(this.appRoot))))
    )
      throw new Error('Runtime 还原清单身份不匹配')
    return result
  }

  async settle() {
    const result = await this.run('settle')
    if (typeof result.cleanupPending !== 'boolean') throw new Error('Runtime 未确认结案清理')
    return result.cleanupPending
  }

  async discardCandidate() {
    const result = await this.run('discard-candidate')
    if (result.cleanupPending !== false) throw new Error('未应用的候选环境仍有文件待清理')
  }
}
