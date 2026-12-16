import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { readFile, stat } from 'node:fs/promises'
import { join } from 'node:path'
import { activeManifest } from './operationHandoffService'
import { compareVersions } from './updateVersion'

function missingFile(error: unknown): undefined {
  if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  return undefined
}

export async function sha256(path: string) {
  const hash = createHash('sha256')
  try {
    for await (const bytes of createReadStream(path)) hash.update(bytes)
    return hash.digest('hex')
  } catch (error) {
    return missingFile(error)
  }
}

export const tag = (s: string) => 'v' + s.replace(/^v/i, '')

export function checkStartupVersion(version: string, initializedVersion?: string) {
  if (initializedVersion && compareVersions(version, initializedVersion) < 0)
    throw new Error(
      `当前主程序 ${tag(version)} 低于上次成功初始化版本 ${tag(initializedVersion)}，请安装对应版本或更新版本后重试`
    )
}

export interface InstalledRelease {
  appVersion: string
  sdkVersion: string
  pythonVersion: string
  platform: string
  sourceCommit: string
}

/** 只读检查安装完整性和交接归属。候选重验、换入及成功版本写入由启动接管流程负责。 */
export async function inspectInstalledRelease(
  root: string,
  version: string,
  initializedVersion?: string
): Promise<'legacy' | 'prepare' | 'handoff'> {
  return (await readInstalledRelease(root, version, initializedVersion)).kind
}

export async function readInstalledRelease(
  root: string,
  version: string,
  initializedVersion?: string
): Promise<{
  kind: 'legacy' | 'prepare' | 'handoff'
  release?: InstalledRelease
  record?: unknown
}> {
  const target = tag(version)
  checkStartupVersion(version, initializedVersion)
  const raw = await readFile(activeManifest(root), 'utf8').catch(missingFile)
  const record = raw === undefined ? undefined : JSON.parse(raw)
  if (raw !== undefined && (record?.schemaVersion !== 1 || record?.handoffProtocol !== 1))
    throw new Error('无法识别操作记录，已保留原操作和候选')

  const versionInfo = await readFile(join(root, '.auto-mas-version'), 'utf8').catch(missingFile)
  const [installed, expected] = versionInfo?.trim().split(/\r?\n/) ?? []
  if (versionInfo !== undefined && (!installed || tag(installed) !== target || !expected))
    throw new Error('主程序与安装版本记录不一致，请重新运行完整安装程序')
  if (expected === 'legacy') return { kind: 'legacy', record }
  const manifest = await readFile(join(root, 'resources/preset/release.json'), 'utf8').catch(
    missingFile
  )
  if (manifest === undefined) {
    if (expected) throw new Error('缺少目标版本预置清单，请重新运行完整安装程序')
    return { kind: 'legacy', record }
  }
  if (expected && createHash('sha256').update(manifest).digest('hex') !== expected)
    throw new Error('发行清单摘要不一致，请重新运行完整安装程序')
  const release = JSON.parse(manifest)
  if (
    release?.schemaVersion !== 1 ||
    release.appVersion !== target ||
    release.platform !== 'win32-x64' ||
    !release.sdkVersion ||
    !release.pythonVersion ||
    !/^[0-9a-f]{40}$/.test(release.sourceCommit)
  )
    throw new Error('发行清单与当前安装版本不一致')

  // 两个可执行文件已由安装器校验。初始化完成前 Runtime 就可能原地更新，重试时只复核发行预置。
  for (const name of [
    'resources/preset/version-plugins.json',
    'resources/preset/native.uv.lock',
    'resources/preset/solver-input.json',
    'resources/preset/evidence.json',
  ]) {
    const digest = release.sha256?.[name]
    if (!digest || digest !== (await sha256(join(root, name))))
      throw new Error('安装文件缺失或损坏，请重新运行完整安装程序')
  }

  // 直接安装可能留下其他版本的交接记录。只阻止旧 bootstrap 越过与本次安装匹配的候选。
  const prepare = { kind: 'prepare' as const, release, record }
  if (record?.kind !== 'full_upgrade' || record.stage !== 'handoff_pending') return prepare
  const origin = initializedVersion && tag(initializedVersion)
  const id = record.operationId
  if (
    !origin ||
    record.status !== 'waiting_handoff' ||
    record.target?.appVersion !== target ||
    record.target.originAppVersion !== origin ||
    record.baseline?.appVersion !== origin ||
    record.target.sdkVersion !== release.sdkVersion ||
    record.target.pythonVersion !== release.pythonVersion ||
    record.target.platform !== release.platform ||
    (record.target.targetSourceCommit != null &&
      record.target.targetSourceCommit !== release.sourceCommit) ||
    typeof id !== 'string' ||
    !/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(id)
  )
    return prepare

  const lock = 'runtime-state/operations/' + id + '/native.uv.lock'
  const venv = 'runtime/candidates/' + id + '/venv'
  if (
    record.lock?.path !== lock ||
    record.lock.preservedVerbatim !== true ||
    !/^[0-9a-f]{64}$/.test(record.lock.sha256) ||
    record.candidate?.venvDir !== venv ||
    !/^sha256:[0-9a-f]{64}$/.test(record.candidate.candidateDigest) ||
    record.lock.sha256 !== (await sha256(join(root, lock))) ||
    !(await stat(join(root, venv)).catch(missingFile))?.isDirectory()
  )
    return prepare
  return { kind: 'handoff', release, record }
}
