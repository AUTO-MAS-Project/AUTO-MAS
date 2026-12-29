import { createHash, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { dialog } from 'electron'
import AdmZip from 'adm-zip'
import { readInstalledRelease } from './installedRelease'
import { activeManifest, OperationHandoff } from './operationHandoffService'
import { currentWriter } from './runtime/operationWriter'
import type { RuntimeClient, RuntimeLaunchConfig } from './runtime'
import { environmentDigest } from './startupCandidate'
import {
  kinds,
  operationPattern,
  readOperation,
  stages,
  statuses,
  type StartupConfig,
  type StartupOperation,
} from './startupOperation'
import { isOperationOwnerAlive } from './updateStaging'
import { assertUpdaterIdle } from './updaterBinary'

const beforeSwap = new Set(['preparing', 'draining_and_preparing', 'handoff_pending', 'backing_up'])
const retained = '交接记录与磁盘现场不符，已保留原记录和候选，请检查启动日志'

async function matchesInitialized(client: RuntimeClient, current: string, saved: StartupConfig) {
  const ready = saved.initializedEnvironment
  if (ready?.appVersion !== current || !ready.environmentDigest || !ready.sourceCommit) return false
  let matches = false
  const digest = await environmentDigest(client, workspace => {
    matches =
      workspace.healthy === true &&
      workspace.version === current &&
      workspace.commit === ready.sourceCommit
  })
  return matches && digest === ready.environmentDigest
}

/** 损坏的记录本身不可信。只导出预定义字段，不回显任意错误、下载地址或原始配置。 */
function diagnostics(directory: string, raw: Buffer, record?: Partial<StartupOperation>) {
  let id = record?.operationId
  let source = record?.provenance
  if (!id) {
    const unresolved = readdirSync(directory).filter(
      name =>
        operationPattern.test(name) &&
        !existsSync(join(directory, 'history', name + '.json')) &&
        !existsSync(join(directory, 'history', name + '.aborted.json')) &&
        existsSync(join(directory, name, 'trace.ndjson'))
    )
    // 原文已损坏时只展示唯一未结案的轨迹，多个候选不能猜测来源。
    if (unresolved.length === 1) id = unresolved[0]
  }
  const trace = []
  if (typeof id === 'string' && operationPattern.test(id)) {
    const file = join(directory, id, 'trace.ndjson')
    if (existsSync(file)) {
      for (const line of readFileSync(file, 'utf8').trim().split('\n').slice(-20)) {
        try {
          const step = JSON.parse(line)
          if (
            stages.includes(step.stage) &&
            statuses.includes(step.status) &&
            typeof step.at === 'string' &&
            Number.isFinite(Date.parse(step.at)) &&
            Number.isSafeInteger(step.writerPid)
          ) {
            source ??= step
            trace.push({
              at: new Date(step.at).toISOString(),
              stage: step.stage,
              status: step.status,
              pid: step.writerPid,
            })
          }
        } catch {
          // 进程中断可能留下未写完的一行。
        }
      }
    }
  }
  const provenance = {
    initiator:
      typeof source?.initiator === 'string' && kinds.some(kind => kind === source?.initiator)
        ? source.initiator
        : undefined,
    writerPid: Number.isSafeInteger(source?.writerPid) ? source?.writerPid : undefined,
    writerAppVersion:
      typeof source?.writerAppVersion === 'string' &&
      /^v\d+\.\d+\.\d+(-beta\.\d+)?$/.test(source.writerAppVersion)
        ? source.writerAppVersion
        : undefined,
    writerStartedAt:
      typeof source?.writerStartedAt === 'string' &&
      Number.isFinite(Date.parse(source.writerStartedAt))
        ? new Date(source.writerStartedAt).toISOString()
        : undefined,
  }
  return { sha256: createHash('sha256').update(raw).digest('hex'), provenance, trace }
}

async function confirmQuarantine(evidence: ReturnType<typeof diagnostics>, signal: AbortSignal) {
  const { provenance, trace } = evidence
  const detail = [
    '已核对上次成功启动的源码和环境。移入隔离区后会重新执行启动检查。',
    `写入来源 ${provenance.initiator ?? '未知'}　版本 ${provenance.writerAppVersion ?? '未知'}　进程 ${provenance.writerPid ?? '未知'}`,
    ...trace.slice(-3).map(step => `${step.at}　${step.stage} / ${step.status}`),
  ].join('\n')
  for (;;) {
    signal.throwIfAborted()
    const { response } = await dialog.showMessageBox({
      type: 'warning',
      message: '上次启动留下的交接记录无法使用',
      detail,
      buttons: ['保留记录并停止启动', '移入隔离区并继续启动', '导出诊断包'],
      defaultId: 0,
      cancelId: 0,
    })
    signal.throwIfAborted()
    if (response === 1) return
    if (response !== 2) throw new Error(retained)
    const target = await dialog.showSaveDialog({
      defaultPath: 'AUTO-MAS-handoff.zip',
      filters: [{ name: 'ZIP', extensions: ['zip'] }],
    })
    if (!target.canceled && target.filePath) {
      const zip = new AdmZip()
      zip.addFile('handoff.json', Buffer.from(JSON.stringify(evidence, null, 2)))
      zip.writeZip(target.filePath)
    }
  }
}

function hasPendingMutation(root: string, directory: string, id?: string) {
  const previous = join(root, 'runtime/previous')
  if (id && operationPattern.test(id))
    return existsSync(join(previous, id)) || existsSync(join(directory, id, 'lifecycle.json'))
  if (existsSync(previous) && readdirSync(previous).length) return true
  return readdirSync(directory).some(
    name =>
      operationPattern.test(name) &&
      !existsSync(join(directory, 'history', name + '.json')) &&
      existsSync(join(directory, name, 'lifecycle.json'))
  )
}

/** 正常的待接管与已经开始换入的操作继续原流程。只有旧环境完好、未涉及不可逆操作才可旁路。 */
export async function inspectHandoff(
  client: RuntimeClient,
  config: RuntimeLaunchConfig,
  current: string,
  origin: string | undefined,
  saved: StartupConfig,
  signal: AbortSignal,
  retry: boolean,
  installGuard: boolean
) {
  const { appRoot, dataRoot } = config
  const file = activeManifest(appRoot)
  const directory = dirname(file)
  let raw: Buffer | undefined
  try {
    raw = readFileSync(file)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  let record: Partial<StartupOperation> | undefined
  let active: StartupOperation | undefined
  if (raw) {
    try {
      record = JSON.parse(raw.toString('utf8'))
      active = readOperation(record)
    } catch {
      // 协议升级不属于坏记录。不能用旧程序隔离新版本正在使用的状态。
      if (
        (record?.schemaVersion !== undefined && record.schemaVersion !== 1) ||
        (record?.handoffProtocol !== undefined && record.handoffProtocol !== 1)
      )
        throw new Error('无法识别操作记录，已保留原操作和候选')
    }
  }
  const installed = await readInstalledRelease(appRoot, current, origin, { record: active })
  if (!raw) return { installed, active }
  if (active && (await isOperationOwnerAlive(active.processHandoff.owner, client)))
    throw new Error('上次操作仍由另一个进程持有，请退出旧版后重试')
  if (active?.candidate?.updateManifestSha256 && current !== active.target.appVersion)
    await assertUpdaterIdle(appRoot)
  if (active && !beforeSwap.has(active.stage)) return { installed, active }
  if (record?.preservedPrevious) throw new Error(retained)
  if (
    record?.previousParked ||
    record?.activationPending ||
    record?.backup?.lifecycle ||
    record?.restoreBackupID ||
    record?.replacedRevoked ||
    (record?.stage && !beforeSwap.has(record.stage))
  ) {
    if (!active) throw new Error(retained)
    return { installed, active }
  }
  const stale =
    active &&
    ((active.kind === 'first_run' && !active.rebuildFromRegistry) ||
      (active.kind === 'full_upgrade' && active.target.appVersion !== current) ||
      (active.kind === 'existing_install_repair' &&
        active.stage === 'preparing' &&
        active.status === 'in_progress' &&
        !active.lock &&
        !active.candidate &&
        !active.userDecisions.confirmedAt))
  const inconsistent = active && !stale && active.target.appVersion !== current
  if (active && !(stale || inconsistent)) return { installed, active }
  if (retry || !installGuard || current !== origin || !saved.initializedEnvironment) {
    if (!active) throw new Error(retained)
    return { installed, active }
  }
  if (hasPendingMutation(appRoot, directory, active?.operationId)) throw new Error(retained)
  if (!(await matchesInitialized(client, current, saved))) {
    // 同版环境修复正是由旧摘要失配触发，修复准备期间中断应继续求解，不能归档或拦截。
    if (active?.kind === 'existing_install_repair' && active.target.appVersion === current)
      return { installed, active }
    throw new Error(retained)
  }
  signal.throwIfAborted()
  const evidence = diagnostics(directory, raw, record)
  if (evidence.trace.some(step => !beforeSwap.has(step.stage))) throw new Error(retained)
  if (stale && active) {
    const handoff = new OperationHandoff(client, dataRoot, active.operationId)
    if (active.processHandoff.oldBackend) await handoff.verifyTakeover()
    if (existsSync(join(appRoot, 'runtime/candidates', active.operationId)))
      await handoff.discardCandidate()
  } else {
    await confirmQuarantine(evidence, signal)
  }
  signal.throwIfAborted()
  currentWriter(appRoot, 'startup')
  if (!raw.equals(readFileSync(file))) throw new Error(retained)
  const folder = join(directory, stale ? 'history' : 'quarantine')
  const name = stale && active ? active.operationId + '.aborted.json' : randomUUID() + '.json'
  mkdirSync(folder, { recursive: true })
  const destination = join(folder, name)
  if (existsSync(destination)) throw new Error(retained)
  renameSync(file, destination)
  return {
    installed,
    active: undefined,
    receiptId: stale && active?.kind === 'full_upgrade' ? active.operationId : undefined,
  }
}
