import { createHash, randomUUID } from 'node:crypto'
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join } from 'node:path'
import { activeManifest } from './operationHandoffService'
import { createCommandId, type RuntimeSolverInput } from './runtime'
import type {
  LifecyclePlan,
  LifecycleResult,
  PluginBatchSelection,
  PluginConflictReport,
} from './runtime/pluginConflictReport'
import type { InstalledRelease } from './installedRelease'
import { currentWriter } from './runtime/operationWriter'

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

export const stages = [
  'preparing',
  'draining_and_preparing',
  'handoff_pending',
  'backing_up',
  'swapping',
  'verifying_boot',
  'rolling_back',
  'completed',
] as const
export const kinds = [
  'first_run',
  'existing_install_repair',
  'full_upgrade',
  'same_sdk_hot_update',
  'online_plugin_batch',
] as const
export const statuses = [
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
  provenance?: ReturnType<typeof currentWriter>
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
    updateManifestSha256?: string
    candidateDigest: string
    verifiedAt: string
    pluginPins?: { packageName: string; version: string }[]
  } | null
  catalogDigest?: string
  hostDigest?: string
  appliedNode?: string[]
  rebuildFromRegistry?: string
  pluginBatch?: {
    selection: PluginBatchSelection
    lifecycle?: LifecyclePlan
    results?: LifecycleResult[]
    lifecycleError?: string
    cleanupErrors?: string[]
    cleanupPending?: boolean
  }
  rollbackPins?: { packageName: string; version: string }[]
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
    allowedCascade?: string[]
    explicitUninstalls?: string[]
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
    diagnostics?: PluginConflictReport['diagnostics']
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
    !r.backup ||
    typeof r.backup !== 'object' ||
    Array.isArray(r.backup) ||
    (r.rollbackPins !== undefined &&
      (!Array.isArray(r.rollbackPins) ||
        !r.rollbackPins.every(
          p => typeof p?.packageName === 'string' && typeof p.version === 'string'
        ))) ||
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
  try {
    writeFileSync(tmp, JSON.stringify(value, null, 2) + '\n', { flag: 'wx', flush: true })
    renameSync(tmp, file)
  } finally {
    rmSync(tmp, { force: true })
  }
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
  if (!operationPattern.test(op.operationId)) throw new Error('无法识别操作编号')
  const writer = currentWriter(root, op.kind)
  op.provenance ??= writer
  op.processHandoff.owner = owner
  op.updatedAt = new Date().toISOString()
  op.stage = stage
  op.status = status
  const active = activeManifest(root)
  const directory = join(dirname(active), op.operationId)
  mkdirSync(directory, { recursive: true })
  // 写前记录意图，跨进程接管时保留首位写者；恢复决策仍以活跃记录和实际目录为准。
  const event = { at: op.updatedAt, stage, status, ...writer }
  appendFileSync(join(directory, 'trace.ndjson'), JSON.stringify(event) + '\n', { flush: true })
  writeJson(active, op)
}

export function archive(root: string, op: StartupOperation) {
  currentWriter(root, op.kind)
  const file = activeManifest(root)
  const history = join(dirname(file), 'history')
  mkdirSync(history, { recursive: true })
  renameSync(file, join(history, op.operationId + '.json'))
}

/** 预备回执原子替换后才允许调用钩子，未知状态不可当作未执行。 */
export function readLifecycleReceipt(root: string, op: StartupOperation) {
  const plan = op.pluginBatch?.lifecycle
  const value = readJson<{
    operationId: string
    digest: string
    phase?: string
    success: boolean
    postDigest?: string
    items: LifecycleResult[]
    error?: string
    cleanupErrors?: string[]
  }>(join(root, 'runtime-state', 'operations', op.operationId, 'lifecycle.json'))
  if (!plan || !value || value.operationId !== op.operationId || value.digest !== plan.digest)
    throw new Error('本批生命周期记录缺失或身份不符，请保留现场并修复')
  if (
    value.phase === 'prepared' &&
    Object.keys(value).length === 3 &&
    !op.backup.postDigest &&
    op.stage === 'handoff_pending'
  )
    return { phase: 'prepared' as const }
  const expected = plan.items.filter(item => !['install', 'restore'].includes(item.action))
  if (
    value.phase !== undefined ||
    typeof value.success !== 'boolean' ||
    !Array.isArray(value.items) ||
    expected.length !== value.items.length ||
    value.items.some(
      (item, i) =>
        !item ||
        item.name !== expected[i].name ||
        item.action !== expected[i].action ||
        !['pending', 'checking', 'started', 'failed', 'done'].includes(item.status) ||
        (value.success && item.status !== 'done')
    ) ||
    (value.error !== undefined && typeof value.error !== 'string') ||
    (op.backup.postDigest && value.postDigest !== op.backup.postDigest) ||
    (value.postDigest !== undefined && !/^sha256:[a-f0-9]{64}$/.test(value.postDigest)) ||
    (value.cleanupErrors !== undefined &&
      (!Array.isArray(value.cleanupErrors) || value.cleanupErrors.some(e => typeof e !== 'string')))
  )
    throw new Error('插件拆卸进度与预览不一致，请保留现场并修复')
  return { ...value, phase: 'executing' as const }
}
