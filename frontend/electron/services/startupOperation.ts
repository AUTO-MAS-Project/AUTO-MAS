import { createHash, randomUUID } from 'node:crypto'
import {
  existsSync,
  mkdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  writeFileSync,
} from 'node:fs'
import { createServer } from 'node:net'
import { dirname, join } from 'node:path'
import { activeManifest } from './operationHandoffService'
import { createCommandId, type RuntimeSolverInput } from './runtime'
import type { PluginConflictReport } from './runtime/pluginConflictReport'
import { tag, type InstalledRelease } from './installedRelease'

const stages = [
  'preparing',
  'draining_and_preparing',
  'handoff_pending',
  'backing_up',
  'swapping',
  'verifying_boot',
  'rolling_back',
  'completed',
] as const
const kinds = [
  'first_run',
  'existing_install_repair',
  'full_upgrade',
  'same_sdk_hot_update',
  'online_plugin_batch',
] as const
const statuses = [
  'in_progress',
  'waiting_handoff',
  'needs_repair',
  'ready',
  'rolled_back',
  'cancelled',
] as const
export const commitPattern = /^[a-f0-9]{40}$/

type Baseline = RuntimeSolverInput['baseline']
export interface StartupOperation {
  schemaVersion: 1
  handoffProtocol: 1
  operationId: string
  writer: 'electron'
  kind: (typeof kinds)[number]
  stage: (typeof stages)[number]
  status: (typeof statuses)[number]
  createdAt: string
  updatedAt: string
  target: RuntimeSolverInput['target'] & {
    originAppVersion?: string | null
    lastSuccessfulAppVersion?: string | null
  }
  baseline: Baseline & { capturedAt?: string }
  lock: {
    path: string
    sha256: string
    sizeBytes: number
    uvVersion: string
    preservedVerbatim: true
    generatedAt: string
  } | null
  candidate: {
    venvDir: string
    stagedSourceDir?: string | null
    candidateDigest: string
    verifiedAt: string
    pluginPins?: { packageName: string; version: string }[]
  } | null
  preservedPrevious: unknown
  backup: Record<string, unknown>
  processHandoff: {
    owner: { pid: number; startedAt: string; executable: string }
    oldBackend: {
      pid: number
      startedAt: string
      timedResumeFrom?: string
      exitReason?: string
    } | null
    changeGateOwnerId: string | null
  }
  userDecisions: {
    confirmedUninstalls: string[]
    confirmedAt: string | null
    inFlightTaskPolicy: string | null
  }
  failureEvidence: {
    outcome: PluginConflictReport['startupOutcome'] | 'none' | 'cancelled'
    excludedVersions: Record<string, string[]>
    t02YanksStatus?: string
    recoveryResult?: PluginConflictReport['recovery']
    failedStage?: string
    code?: string
    retryable?: boolean
    conflicts?: PluginConflictReport['conflicts']
    missingPackages?: unknown[]
    revokedPackages?: { packageName: string; version: string }[]
    evidencePath?: string | null
  }
}

export function readOperation(value: unknown): StartupOperation | undefined {
  if (value === undefined) return
  const r = value as StartupOperation
  if (
    r?.schemaVersion !== 1 ||
    r.handoffProtocol !== 1 ||
    r.writer !== 'electron' ||
    typeof r.operationId !== 'string' ||
    !/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(r.operationId) ||
    !stages.includes(r.stage) ||
    !statuses.includes(r.status) ||
    !kinds.includes(r.kind) ||
    typeof r.target?.appVersion !== 'string' ||
    typeof r.baseline?.appVersion !== 'string' ||
    (r.candidate?.pluginPins !== undefined &&
      (!Array.isArray(r.candidate.pluginPins) ||
        !r.candidate.pluginPins.every(
          p => typeof p?.packageName === 'string' && typeof p.version === 'string'
        ))) ||
    !Number.isSafeInteger(r.processHandoff?.owner?.pid) ||
    r.processHandoff.owner.pid <= 0 ||
    !Number.isFinite(Date.parse(r.processHandoff.owner.startedAt)) ||
    !Array.isArray(r.userDecisions?.confirmedUninstalls) ||
    !r.userDecisions.confirmedUninstalls.every(v => typeof v === 'string') ||
    !r.failureEvidence?.excludedVersions ||
    typeof r.failureEvidence.excludedVersions !== 'object' ||
    Array.isArray(r.failureEvidence.excludedVersions) ||
    !Object.values(r.failureEvidence.excludedVersions).every(
      versions => Array.isArray(versions) && versions.every(v => typeof v === 'string')
    )
  )
    throw new Error('无法识别启动操作，已保留原记录和候选')
  return r
}

export function digest(value: unknown) {
  return 'sha256:' + createHash('sha256').update(JSON.stringify(value)).digest('hex')
}

export function hasStartupOperation(root: string) {
  if (
    existsSync(activeManifest(root)) ||
    existsSync(join(root, 'runtime/environment/venv/auto-mas-managed-plugins.marker'))
  )
    return true
  // T12 在提供预置的安装包里绑定清单哈希。缺文件也必须进入完整性检查。
  const marker = join(root, '.auto-mas-version')
  if (existsSync(marker)) {
    try {
      return readFileSync(marker, 'utf8').trim().split(/\r?\n/)[1] !== 'legacy'
    } catch {
      return true
    }
  }
  return existsSync(join(root, 'resources/preset/release.json'))
}

export function writeJson(file: string, value: unknown) {
  mkdirSync(dirname(file), { recursive: true })
  const tmp = file + '.' + randomUUID() + '.tmp'
  writeFileSync(tmp, JSON.stringify(value, null, 2) + '\n', { flag: 'wx' })
  renameSync(tmp, file)
}

export function readJson<T>(file: string): T | undefined {
  try {
    return JSON.parse(readFileSync(file, 'utf8'))
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
}

export interface StartupConfig {
  initializedVersion?: string
  initializedEnvironment?: Baseline & { excludedVersions: Record<string, string[]> }
}

const owner = {
  pid: process.pid,
  startedAt: new Date(performance.timeOrigin).toISOString(),
  executable: process.execPath,
}

export function newOperation(
  version: string,
  initialized: string | undefined,
  release: InstalledRelease | undefined,
  first: boolean,
  excludedVersions: Record<string, string[]>
): StartupOperation {
  const now = new Date().toISOString()
  const appVersion = tag(version)
  const origin = initialized && tag(initialized)
  return {
    schemaVersion: 1,
    handoffProtocol: 1,
    writer: 'electron',
    operationId: createCommandId(),
    // 直接覆盖没有旧进程的交接身份，由 Runtime 走停稳修复，仍按原区间补装。
    kind: first ? 'first_run' : 'existing_install_repair',
    stage: 'preparing',
    status: 'in_progress',
    createdAt: now,
    updatedAt: now,
    target: {
      appVersion,
      originAppVersion: origin && origin !== appVersion ? origin : null,
      lastSuccessfulAppVersion: origin ?? null,
      sdkVersion: release?.sdkVersion ?? '',
      platform: release?.platform ?? process.platform + '-' + process.arch,
      pythonVersion: release?.pythonVersion ?? '',
      targetSourceCommit: release?.sourceCommit,
    },
    baseline: { appVersion: origin || appVersion, sdkVersion: '' },
    candidate: null,
    lock: null,
    preservedPrevious: null,
    userDecisions: { confirmedUninstalls: [], confirmedAt: null, inFlightTaskPolicy: null },
    processHandoff: { owner, oldBackend: null, changeGateOwnerId: null },
    backup: {
      executor: 'none',
      directories: ['config', 'data', 'history'],
      verifiedAtStop: 'pending',
    },
    failureEvidence: { outcome: 'none', excludedVersions, recoveryResult: 'not_needed' },
  }
}

export function checkpoint(
  root: string,
  op: StartupOperation,
  stage = op.stage,
  status: StartupOperation['status'] = 'in_progress'
) {
  op.processHandoff.owner = owner
  op.updatedAt = new Date().toISOString()
  op.stage = stage
  op.status = status
  writeJson(activeManifest(root), op)
}

export function archive(root: string, op: StartupOperation) {
  const file = activeManifest(root)
  const history = join(dirname(file), 'history')
  mkdirSync(history, { recursive: true })
  renameSync(file, join(history, op.operationId + '.json'))
}

/** 安装版用规范根目录对应的命名管道持锁，进程退出即释放，不靠删除过期文件抢锁。 */
export async function lockOperation(root: string) {
  const directory = dirname(activeManifest(root))
  mkdirSync(directory, { recursive: true })
  const key = join(realpathSync.native(directory), 'operation.lock')
  const path =
    process.platform === 'win32'
      ? '\\\\.\\pipe\\auto-mas-operation-' + digest(key.toLowerCase()).slice(7)
      : key
  const server = createServer(socket => socket.destroy())
  await new Promise<void>((resolve, reject) => {
    server.once('error', () => reject(new Error('启动操作被占用，请关闭另一个实例后重试')))
    server.listen({ path, exclusive: true }, resolve)
  })
  return () => server.close()
}
