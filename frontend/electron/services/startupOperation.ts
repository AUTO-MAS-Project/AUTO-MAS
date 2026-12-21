import { createHash, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { activeManifest } from './operationHandoffService'
import { createCommandId, type RuntimeSolverInput } from './runtime'
import type { PluginBatchSelection, PluginConflictReport } from './runtime/pluginConflictReport'
import type { InstalledRelease } from './installedRelease'

export const tag = (s: string) => 'v' + s.replace(/^v/i, '')
export const operationPattern = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/
export const isProtocol = (r: { schemaVersion?: unknown; handoffProtocol?: unknown } | null) =>
  r?.schemaVersion === 1 && r.handoffProtocol === 1
export function matchesRelease(op: StartupOperation, release: InstalledRelease) {
  const target = op.target
  return (
    target?.appVersion === release.appVersion &&
    target.sdkVersion === release.sdkVersion &&
    target.platform === release.platform &&
    target.pythonVersion === release.pythonVersion &&
    (target.targetSourceCommit == null || target.targetSourceCommit === release.sourceCommit)
  )
}
export function validCandidate(op: StartupOperation) {
  const { operationId: id, candidate, lock } = op
  return (
    typeof id === 'string' &&
    operationPattern.test(id) &&
    lock?.path === 'runtime-state/operations/' + id + '/native.uv.lock' &&
    lock.preservedVerbatim === true &&
    /^[a-f0-9]{64}$/.test(lock.sha256) &&
    candidate?.venvDir === 'runtime/candidates/' + id + '/venv' &&
    (!candidate.stagedSourceDir ||
      candidate.stagedSourceDir === 'runtime/candidates/' + id + '/repo') &&
    /^sha256:[a-f0-9]{64}$/.test(candidate.candidateDigest)
  )
}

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
    venvDir: string | null
    stagedSourceDir?: string | null
    installerPath?: string
    installerSha256?: string
    candidateDigest: string
    verifiedAt: string
    pluginPins?: { packageName: string; version: string }[]
  } | null
  catalogDigest?: string
  hostDigest?: string
  appliedNode?: string[]
  rebuildFromRegistry?: string
  pluginBatch?: { selection: PluginBatchSelection }
  activationPending?: boolean
  replacedRevoked?: boolean
  previousParked?: boolean
  retainedOperations?: string[]
  restoreBackupID?: string
  restoreBackupSHA256?: string
  preservedPrevious: unknown
  backup: Record<string, unknown>
  processHandoff: {
    owner: { pid: number; startedAt: string; executable: string }
    oldBackend: {
      pid: number
      startedAt: string
      timedResumeFrom?: string
      exitReason?: string
      exitedAt?: string
    } | null
    changeGateOwnerId: string | null
  }
  userDecisions: {
    confirmedUninstalls: string[]
    confirmedAt: string | null
    confirmedPlan?: string
    inFlightTaskPolicy: string | null
  }
  failureEvidence: {
    outcome: PluginConflictReport['startupOutcome'] | 'none' | 'cancelled'
    excludedVersions: Record<string, string[]>
    dataRestored?: boolean
    swapState?: string
    backup?: { id: string; completedAt: string; sha256: string }
    t02YanksStatus?: string
    recoveryResult?: PluginConflictReport['recovery']
    lastSuccessfulStage?: string
    initialFailure?: { stage: string; code: string }
    failedStage?: string
    code?: string
    retryable?: boolean
    choices?: PluginConflictReport['choices']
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
    !isProtocol(r) ||
    r.writer !== 'electron' ||
    typeof r.operationId !== 'string' ||
    !operationPattern.test(r.operationId) ||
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

export function hasStartupOperation(root: string, packaged = false) {
  // 新版托管包必须进入统一接管。缺失或损坏的预置只能由接管流程报告，不能回落旧 bootstrap。
  if (packaged) return true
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

function skippedCommitsFile(appRoot: string) {
  return join(dirname(activeManifest(appRoot)), 'skipped-commits.json')
}

/** 热更换入后启动失败并已回退的目标提交，不再自动准备。 */
export function readSkippedCommits(appRoot: string): string[] {
  const value = readJson<unknown>(skippedCommitsFile(appRoot))
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []
}

export function addSkippedCommit(appRoot: string, commit: string) {
  writeJson(skippedCommitsFile(appRoot), [...new Set([...readSkippedCommits(appRoot), commit])])
}

export interface StartupConfig {
  initializedVersion?: string
  lastOnlinePluginBatch?: { operationId: string; repreview?: true }
  initializedEnvironment?: Baseline & {
    operationId?: string
    hostOperationId?: string
    catalogDigest?: string
    hostDigest?: string
    appliedNode?: string[]
    excludedVersions: Record<string, string[]>
  }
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
  excludedVersions: Record<string, string[]>,
  probe = false
): StartupOperation {
  const now = new Date().toISOString()
  const appVersion = tag(version)
  const origin = initialized && tag(initialized)
  return {
    schemaVersion: 1,
    handoffProtocol: 1,
    writer: 'electron',
    operationId: probe ? '' : createCommandId(),
    kind: first
      ? 'first_run'
      : origin && origin !== appVersion
        ? 'full_upgrade'
        : 'existing_install_repair',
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
  op.operationId ||= createCommandId()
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
