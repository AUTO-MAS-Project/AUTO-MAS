import AdmZip from 'adm-zip'
import { spawn } from 'node:child_process'
import { createReadStream } from 'node:fs'
import { createHash } from 'node:crypto'
import { lstat, mkdir, readFile, readdir, realpath, writeFile } from 'node:fs/promises'
import { join, relative } from 'node:path'
import type { FullUpgrade } from './fullUpgrade'
import { checkSelectedVersions } from './pluginPreviewService'
import { type RuntimeClient, type RuntimeRunResult } from './runtime'
import { canonicalPackage } from './runtime/pluginConflictReport'

export type ConfirmedUpgrade = ReturnType<FullUpgrade['confirmed']>

const digest = (bytes: Buffer) => 'sha256:' + createHash('sha256').update(bytes).digest('hex')

/** 先校验官方 ZIP 字节，再从同一份字节读取固定名称的收据和安装器。 */
export async function prepareInstaller(plan: ConfirmedUpgrade, file: string, signal: AbortSignal) {
  const {
    target,
    proof,
    review: { operationId },
  } = plan
  const bytes = await readFile(file, { signal })
  if (digest(bytes) !== target.archiveSha256) throw new Error('安装包 SHA-256 与发行摘要不一致')
  const zip = new AdmZip(bytes)
  const entry = (name: string) => {
    const entries = zip.getEntries().filter(item => item.entryName === name && !item.isDirectory)
    if (entries.length !== 1) throw new Error(`安装包缺少唯一的 ${name}`)
    return entries[0]
  }
  const receipt = JSON.parse(entry('release.json').getData().toString('utf8'))
  if (
    receipt.schemaVersion !== 1 ||
    receipt.appVersion !== target.appVersion ||
    receipt.platform !== 'win32-x64' ||
    receipt.sourceCommit !== target.targetSourceCommit ||
    receipt.sdkVersion !== target.sdkVersion ||
    receipt.pythonVersion !== target.pythonVersion
  )
    throw new Error('安装包发行清单与确认的升级目标不一致')
  const exe = entry('AUTO-MAS-Setup.exe')
  const installer = await new Promise<Buffer>((resolve, reject) => {
    exe.getDataAsync((data, error) => (error ? reject(error) : resolve(data)))
  })
  signal.throwIfAborted()
  if (!installer.length) throw new Error('安装程序为空')
  const dir = `runtime/candidates/${operationId}/installer`
  const root = await realpath(proof.config.appRoot)
  const parent = join(root, dir, '..')
  if (relative(parent, await realpath(parent))) throw new Error('安装暂存目录指向其他位置')
  await mkdir(join(root, dir))
  const installerPath = dir + '/AUTO-MAS-Setup.exe'
  await writeFile(join(root, installerPath), installer, { flag: 'wx', signal })
  return { installerPath, installerSha256: digest(installer) }
}

export type UpgradeCandidate = Awaited<ReturnType<typeof prepareInstaller>> &
  Awaited<ReturnType<typeof prepareEnvironment>>['candidate']

/** 只使用本轮生成的路径。收尾可能很长，启动前重新核对实际落盘的文件。 */
export async function verifyHandoffFiles(
  plan: ConfirmedUpgrade,
  candidate: UpgradeCandidate,
  signal: AbortSignal
) {
  const {
    proof,
    review: { operationId },
  } = plan
  const root = await realpath(proof.config.appRoot)
  const installation = join(root, candidate.installerPath)
  const dir = join(installation, '..')
  const check = async (path: string, directory = false) => {
    const info = await lstat(path)
    if ((directory ? !info.isDirectory() : !info.isFile()) || relative(path, await realpath(path)))
      throw new Error('升级文件路径已变化，请重新预检')
  }
  const native = join(root, 'runtime-state', 'operations', operationId, 'native.uv.lock')
  await Promise.all([
    check(installation),
    check(native),
    check(join(root, candidate.venvDir), true),
    check(join(root, candidate.stagedSourceDir), true),
  ])
  const lock = await readFile(native, { signal })
  if (lock.length !== proof.lock.sizeBytes || digest(lock) !== 'sha256:' + proof.lock.sha256)
    throw new Error('原生锁已变化，请重新预检')
  const hash = createHash('sha256')
  for await (const bytes of createReadStream(installation, { signal })) hash.update(bytes)
  if (
    'sha256:' + hash.digest('hex') !== candidate.installerSha256 ||
    (await readdir(dir)).length !== 1
  )
    throw new Error('安装器或所在目录已变化，请重新预检')
  return installation
}

export function startInstaller(installer: string, root: string, operationId?: string) {
  const child = spawn(
    installer,
    [
      '/SP-',
      '/SILENT',
      '/NOCANCEL',
      ...(operationId
        ? ['/WAITFOREXIT', '/OPERATION_ID=' + operationId]
        : ['/FORCECLOSEAPPLICATIONS']),
      '/LANG=Chinese',
      '/DIR=' + root,
    ],
    { detached: true, windowsHide: true, stdio: 'ignore' }
  )
  const started = new Promise<void>((resolve, reject) => {
    child.once('spawn', resolve)
    child.once('error', reject)
  })
  return { child, started }
}

function candidateReceipt(run: RuntimeRunResult, plan: ConfirmedUpgrade) {
  const {
    review: { operationId },
    proof: { lock },
  } = plan
  if (!run.success || run.protocolErrors.length)
    throw new Error(run.result.message || '候选环境准备失败')
  const details = run.result.details
  if (
    run.hello.operationId !== operationId ||
    run.result.operationId !== operationId ||
    details.operationId !== operationId ||
    details.lockSha256 !== lock.sha256 ||
    details.stagedSourceDir !== `runtime/candidates/${operationId}/repo`
  )
    throw new Error('候选环境与本次操作、源码或原生锁不一致')
  return details
}

export async function prepareEnvironment(
  plan: ConfirmedUpgrade,
  client: RuntimeClient,
  signal: AbortSignal
) {
  const {
    target,
    review: { operationId },
    proof,
  } = plan
  signal.throwIfAborted()
  const prepared = candidateReceipt(await client.prepareCandidate({ operationId }), plan)
  const { venvDir, candidateDigest } = prepared
  if (
    venvDir !== `runtime/candidates/${operationId}/venv` ||
    prepared.lockSizeBytes !== proof.lock.sizeBytes ||
    typeof candidateDigest !== 'string' ||
    !/^sha256:[0-9a-f]{64}$/.test(candidateDigest)
  )
    throw new Error('候选环境路径、锁大小或摘要无效')
  signal.throwIfAborted()
  const checked = candidateReceipt(
    await client.verifyCandidate({ operationId, expectedDigest: candidateDigest }),
    plan
  )
  if (
    checked.verified !== true ||
    checked.candidateDigest !== candidateDigest ||
    checked.platform !== 'win32-x64' ||
    checked.pythonVersion !== target.pythonVersion ||
    checked.sdkVersion !== target.sdkVersion ||
    checked.targetSourceCommit !== target.targetSourceCommit ||
    !Array.isArray(checked.wheels)
  )
    throw new Error('候选环境未通过目标版本复核')
  const versions = new Map(
    proof.plugins.map(item => [canonicalPackage(item.packageName), item.installedVersion])
  )
  for (const change of plan.review.changes)
    versions.set(canonicalPackage(change.packageName), change.version)
  const selected: { packageName: string; version: string }[] = []
  for (const wheel of checked.wheels) {
    if (typeof wheel?.package !== 'string' || typeof wheel.version !== 'string' || !wheel.version)
      throw new Error('候选包信息不完整')
    const packageName = canonicalPackage(wheel.package)
    if (!versions.has(packageName)) continue
    if (versions.get(packageName) !== wheel.version) throw new Error('候选插件版本与本次确认不一致')
    selected.push({ packageName, version: wheel.version })
    versions.delete(packageName)
  }
  if ([...versions.values()].some(version => version !== null))
    throw new Error('候选环境缺少确认保留的插件')
  return {
    candidate: {
      venvDir,
      stagedSourceDir: `runtime/candidates/${operationId}/repo`,
      candidateDigest,
      verifiedAt: new Date().toISOString(),
    },
    selected,
  }
}

export async function verifySelection(
  plan: ConfirmedUpgrade,
  selected: Awaited<ReturnType<typeof prepareEnvironment>>['selected'],
  signal: AbortSignal
) {
  const { proof } = plan
  const metadata = { excludedVersions: structuredClone(proof.excludedVersions) }
  const failure = await checkSelectedVersions(proof.config, metadata, selected, signal)
  if (failure) throw new Error(failure.message)
  await proof.verify(signal)
}
