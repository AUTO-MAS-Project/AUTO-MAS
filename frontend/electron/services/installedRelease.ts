import { readFile, realpath, stat } from 'node:fs/promises'
import { join } from 'node:path'
import {
  activeManifest,
  COMMIT_PATTERN,
  HEX64_PATTERN,
  SHA256_DIGEST_PATTERN,
  ULID_PATTERN,
} from './operationHandoffService'
import { compareVersions, releaseTag } from './updateVersion'
import {
  hashInstalledFile,
  readInstalledIdentity,
  verifyPresetFiles,
} from './startupInstalledPreset'

function missingFile(error: unknown): undefined {
  if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  return undefined
}

/** 只读检查安装完整性和交接归属。候选重验、换入及成功版本写入由启动接管流程负责。 */
export async function inspectInstalledRelease(
  root: string,
  version: string,
  initializedVersion?: string
): Promise<'legacy' | 'prepare' | 'handoff'> {
  const target = releaseTag(version)
  if (initializedVersion && compareVersions(target, initializedVersion) < 0)
    throw new Error('当前主程序低于上次成功初始化版本，请安装新版')
  const raw = await readFile(activeManifest(root), 'utf8').catch(missingFile)
  const record = raw === undefined ? undefined : JSON.parse(raw)
  if (raw !== undefined && (record?.schemaVersion !== 1 || record?.handoffProtocol !== 1))
    throw new Error('无法识别操作记录，已保留原操作和候选')

  const release = await readInstalledIdentity(root, target)
  if (!release) return 'legacy'
  if (
    release.platform !== 'win32-x64' ||
    !release.pythonVersion ||
    !COMMIT_PATTERN.test(release.sourceCommit) ||
    !release.sha256
  )
    throw new Error('发行清单与当前安装版本不一致')

  const realRoot = await realpath(root)
  await verifyPresetFiles(realRoot, release.sha256)

  // 直接安装可能留下其他版本的交接记录。只阻止旧 bootstrap 越过与本次安装匹配的候选。
  if (record?.kind !== 'full_upgrade' || record.stage !== 'handoff_pending') return 'prepare'
  const origin = initializedVersion && releaseTag(initializedVersion)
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
    !ULID_PATTERN.test(id)
  )
    return 'prepare'

  const lock = 'runtime-state/operations/' + id + '/native.uv.lock'
  const venv = 'runtime/candidates/' + id + '/venv'
  if (
    record.lock?.path !== lock ||
    record.lock.preservedVerbatim !== true ||
    !HEX64_PATTERN.test(record.lock.sha256) ||
    record.candidate?.venvDir !== venv ||
    !SHA256_DIGEST_PATTERN.test(record.candidate.candidateDigest) ||
    record.lock.sha256 !== (await hashInstalledFile(realRoot, lock).catch(() => undefined)) ||
    !(await stat(join(realRoot, venv)).catch(missingFile))?.isDirectory()
  )
    return 'prepare'
  return 'handoff'
}
