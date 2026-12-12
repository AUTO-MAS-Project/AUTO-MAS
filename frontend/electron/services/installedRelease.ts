import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import type { RuntimeClient } from './runtime/client'
import { activeManifest } from './operationHandoffService'
import { compareVersions } from './updateVersion'

async function sha256(path: string) {
  const hash = createHash('sha256')
  for await (const bytes of createReadStream(path)) hash.update(bytes)
  return hash.digest('hex')
}

async function optionalFile(file: string) {
  try {
    return await readFile(file, 'utf8')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined
    throw error
  }
}

const tag = (s: string) => 'v' + s.replace(/^v/i, '')

/** T10 在持有操作锁且确认安装已结束后调用。只返回待复核的交接，不换入或写成功版本。 */
export async function inspectInstalledRelease(
  root: string,
  version: string,
  initializedVersion?: string
) {
  const target = tag(version)
  if (initializedVersion && compareVersions(target, initializedVersion) < 0)
    throw new Error('当前主程序低于上次成功初始化版本，请安装新版')
  const origin = initializedVersion ? tag(initializedVersion) : undefined
  const raw = await optionalFile(activeManifest(root))
  const record = raw === undefined ? undefined : JSON.parse(raw)
  if (raw !== undefined && (record?.schemaVersion !== 1 || record?.handoffProtocol !== 1))
    throw new Error('无法识别操作记录，已保留原操作和候选')
  const pending = record?.kind === 'full_upgrade' && record.stage === 'handoff_pending'
  const versionInfo = await optionalFile(join(root, '.auto-mas-version'))
  const [installed, expected] = versionInfo?.trim().split(/\r?\n/) ?? []
  if (versionInfo !== undefined && (!installed || tag(installed) !== target || !expected))
    throw new Error('主程序与安装版本记录不一致，请重新运行完整安装程序')
  const manifest =
    expected === 'legacy'
      ? undefined
      : await optionalFile(join(root, 'resources/preset/release.json'))
  if (manifest === undefined) {
    if (pending || (expected && expected !== 'legacy'))
      throw new Error('缺少目标版本预置清单，请重新运行完整安装程序')
    return { kind: 'legacy' as const, origin, target }
  }
  if (expected && createHash('sha256').update(manifest).digest('hex') !== expected)
    throw new Error('发行清单摘要不一致，请重新运行完整安装程序')
  const release = JSON.parse(manifest)
  if (
    release.schemaVersion !== 1 ||
    release.appVersion !== target ||
    release.platform !== 'win32-x64' ||
    !release.sdkVersion ||
    !release.pythonVersion ||
    !/^[0-9a-f]{40}$/.test(release.sourceCommit)
  )
    throw new Error('发行清单与当前安装版本不一致')
  // 仅在接管或新版本初次准备时核对随包文件。后续 Runtime 自更新不改变已验收的发行身份。
  for (const name of [
    'AUTO-MAS.exe',
    'resources/auto-mas-runtime.exe',
    'resources/preset/version-plugins.json',
    'resources/preset/native.uv.lock',
    'resources/preset/solver-input.json',
    'resources/preset/evidence.json',
  ]) {
    if (release.sha256?.[name] !== (await sha256(join(root, name))))
      throw new Error('安装文件缺失或损坏，请重新运行完整安装程序')
  }
  const catalog = join(root, 'resources/preset/version-plugins.json')
  if (!pending) return { kind: 'prepare' as const, origin, target, catalog }
  const id = record.operationId
  const lock = 'runtime-state/operations/' + id + '/native.uv.lock'
  if (
    typeof id !== 'string' ||
    !/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(id) ||
    record.status !== 'waiting_handoff' ||
    record.target?.appVersion !== target ||
    !origin ||
    record.target.originAppVersion !== origin ||
    record.baseline?.appVersion !== origin ||
    record.target.sdkVersion !== release.sdkVersion ||
    record.target.pythonVersion !== release.pythonVersion ||
    record.target.platform !== release.platform ||
    (record.target.targetSourceCommit &&
      record.target.targetSourceCommit !== release.sourceCommit) ||
    record.lock?.path !== lock ||
    record.lock.preservedVerbatim !== true ||
    record.candidate?.venvDir !== 'runtime/candidates/' + id + '/venv' ||
    !/^sha256:[0-9a-f]{64}$/.test(record.candidate?.candidateDigest) ||
    record.lock.sha256 !== (await sha256(join(root, lock)))
  ) {
    throw new Error('升级记录或候选锁与安装目标不一致，请重新预检')
  }
  return {
    kind: 'handoff' as const,
    operationId: String(id),
    origin,
    target,
    catalog,
    expectedDigest: String(record.candidate.candidateDigest),
    lockSha256: String(record.lock.sha256),
  }
}

/** T10 完成现役基线、撤包复核后，交由 T07 核验用户候选，不能用发行预置锁代替。 */
export async function verifyInstalledCandidate(
  client: Pick<RuntimeClient, 'verifyCandidate'>,
  input: Extract<Awaited<ReturnType<typeof inspectInstalledRelease>>, { kind: 'handoff' }>
) {
  const run = await client.verifyCandidate({
    operationId: input.operationId,
    expectedDigest: input.expectedDigest,
  })
  const d = run.result.details
  if (
    !run.success ||
    d.verified !== true ||
    d.operationId !== input.operationId ||
    d.lockSha256 !== input.lockSha256 ||
    d.candidateDigest !== input.expectedDigest
  )
    throw new Error('升级候选核验失败，请重新预检')
}
