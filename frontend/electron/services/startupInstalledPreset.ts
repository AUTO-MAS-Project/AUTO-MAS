import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { lstat, readFile, realpath } from 'node:fs/promises'
import { join, relative } from 'node:path'
import {
  COMMIT_PATTERN,
  HEX64_PATTERN,
  isStringArray,
  OperationFailure,
  SHA256_DIGEST_PATTERN,
  ULID_PATTERN,
} from './operationHandoffService'
import type { RuntimeSolverInput, RuntimeSolverSource } from './runtime/client'
import { compareVersions, RELEASE_VERSION, releaseTag } from './updateVersion'
import { canonicalPackage, type PluginPreviewTarget } from './runtime/pluginConflictReport'

const PRESET = 'resources/preset'
const INPUT_FILES = ['solver-input.json', 'native.uv.lock', 'evidence.json'] as const
const CATALOG = 'version-plugins.json'
const sha256 = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex')

function invalidPreset(
  message = '安装包的预置发行清单缺失、损坏或与当前版本不一致，请重新运行完整安装程序。'
) {
  return new OperationFailure('STARTUP_INSTALLER_PRESET_INVALID', 'startup.handoff', false, message)
}

async function optionalFile(path: string, maxBytes: number) {
  try {
    const stats = await lstat(path)
    if (!stats.isFile() || stats.size > maxBytes || relative(path, await realpath(path)))
      throw invalidPreset()
    const bytes = await readFile(path)
    if (bytes.length > maxBytes) throw invalidPreset()
    return bytes
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
    throw error
  }
}

export async function hashInstalledFile(root: string, name: string) {
  const path = join(root, name)
  if (!(await lstat(path)).isFile() || relative(path, await realpath(path))) throw invalidPreset()
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(path)) hash.update(chunk)
  return hash.digest('hex')
}

export async function verifyPresetFiles(root: string, hashes: Record<string, unknown>) {
  const files = new Map<string, Buffer>()
  for (const name of [CATALOG, ...INPUT_FILES]) {
    const bytes = await optionalFile(
      join(root, PRESET, name),
      (name === 'native.uv.lock' ? 16 : 4) * 1024 * 1024
    )
    if (!bytes || sha256(bytes) !== hashes[`${PRESET}/${name}`])
      throw invalidPreset('安装文件缺失或损坏，请重新运行完整安装程序')
    files.set(name, bytes)
  }
  return files
}

async function readRelease(root: string, receipt: StartupInstallReceipt) {
  const bytes = await optionalFile(join(root, PRESET, 'release.json'), 4 * 1024 * 1024)
  if (!bytes) throw invalidPreset('缺少目标版本预置清单，请重新运行完整安装程序')
  if (sha256(bytes) !== receipt.receiptSha256)
    throw invalidPreset('发行清单摘要不一致，请重新运行完整安装程序')
  const release = JSON.parse(bytes.toString('utf8'))
  if (
    release?.schemaVersion !== 1 ||
    release.appVersion !== receipt.appVersion ||
    typeof release.sdkVersion !== 'string' ||
    !release.sdkVersion
  )
    throw invalidPreset()
  return release
}

/** 同版启动与旧启动入口共用发行身份校验，不重算可能已独立更新的 Runtime。 */
export async function readInstalledIdentity(appRoot: string, version: string, expected?: string) {
  const receipt = await readStartupInstallReceipt(appRoot, version)
  if (expected && receipt?.receiptSha256 !== expected) throw invalidPreset()
  if (!receipt) return
  try {
    return await readRelease(await realpath(appRoot), receipt)
  } catch (error) {
    if (error instanceof OperationFailure) throw error
    throw invalidPreset()
  }
}

export async function readInstalledStartupSdk(appRoot: string, version: string, expected?: string) {
  return (await readInstalledIdentity(appRoot, version, expected))?.sdkVersion as string | undefined
}

/** 锁外仅识别安装收据，完整预置及二进制在拿到操作租约后读取一次。 */
export async function readStartupInstallReceipt(
  appRoot: string,
  version: string,
  initializedVersion?: string
) {
  if (initializedVersion && compareVersions(initializedVersion, version) === 0) return
  try {
    const root = await realpath(appRoot)
    const marker = await optionalFile(join(root, '.auto-mas-version'), 1024)
    const manifestPath = join(root, PRESET, 'release.json')
    if (!marker) {
      if (await optionalFile(manifestPath, 4 * 1024 * 1024)) throw invalidPreset()
      return
    }
    const [installed, expected, ...rest] = marker.toString('utf8').trim().split(/\r?\n/)
    const appVersion = releaseTag(version)
    if (
      !RELEASE_VERSION.test(installed) ||
      releaseTag(installed) !== appVersion ||
      !expected ||
      rest.length
    )
      throw invalidPreset()
    if (expected === 'legacy') return
    if (!HEX64_PATTERN.test(expected)) throw invalidPreset()
    return {
      appVersion,
      originAppVersion: initializedVersion && releaseTag(initializedVersion),
      receiptSha256: expected,
    }
  } catch (error) {
    if (error instanceof OperationFailure) throw error
    throw invalidPreset()
  }
}

export type StartupInstallReceipt = NonNullable<
  Awaited<ReturnType<typeof readStartupInstallReceipt>>
>

export async function readStartupInstalledPreset(
  appRoot: string,
  version: string,
  initializedVersion?: string
) {
  const receipt = await readStartupInstallReceipt(appRoot, version, initializedVersion)
  if (!receipt) return
  const { appVersion, receiptSha256: expected } = receipt
  try {
    const root = await realpath(appRoot)
    const release = await readRelease(root, receipt)
    const {
      sourceCommit,
      sdkVersion,
      pythonVersion,
      runtimeVersion,
      platform,
      sha256: hashes,
    } = release
    if (
      typeof sourceCommit !== 'string' ||
      !COMMIT_PATTERN.test(sourceCommit) ||
      typeof pythonVersion !== 'string' ||
      !/^\d+\.\d+\.\d+$/.test(pythonVersion) ||
      typeof runtimeVersion !== 'string' ||
      !runtimeVersion ||
      platform !== 'win32-x64' ||
      !hashes ||
      !Array.isArray(release.wheels)
    )
      throw invalidPreset()

    // Runtime 允许在初始化完成前原地更新，这里只复核当前主程序与 4 份发行预置文件。
    if ((await hashInstalledFile(root, 'AUTO-MAS.exe')) !== hashes['AUTO-MAS.exe'])
      throw invalidPreset()
    const files = await verifyPresetFiles(root, hashes)
    const catalog = JSON.parse(files.get(CATALOG)!.toString('utf8'))
    const solver = JSON.parse(files.get('solver-input.json')!.toString('utf8'))
    const evidence = JSON.parse(files.get('evidence.json')!.toString('utf8'))
    const lockSha256 = hashes[`${PRESET}/native.uv.lock`] as string
    if (
      catalog.schema !== 1 ||
      catalog.targetVersion !== appVersion ||
      !Array.isArray(catalog.presets) ||
      !catalog.presets.length ||
      !ULID_PATTERN.test(solver.operationId ?? '') ||
      solver.target?.appVersion !== appVersion ||
      solver.target.sdkVersion !== sdkVersion ||
      solver.target.pythonVersion !== pythonVersion ||
      solver.target.platform !== platform ||
      solver.target.targetSourceCommit !== sourceCommit ||
      solver.stagedSourceDir ||
      !Array.isArray(solver.sdkPinnedPackages) ||
      evidence.operationId !== solver.operationId ||
      evidence.outcome !== 'solved' ||
      evidence.lockSha256 !== lockSha256 ||
      typeof evidence.solverInputDigest !== 'string' ||
      !SHA256_DIGEST_PATTERN.test(evidence.solverInputDigest)
    )
      throw invalidPreset()
    const { hostDependencies, hostConstraints, sources } = solver
    if (
      solver.schemaVersion !== 1 ||
      !isStringArray(solver.sdkPinnedPackages) ||
      !isStringArray(solver.requirements) ||
      !isStringArray(hostDependencies) ||
      (hostConstraints !== undefined && !isStringArray(hostConstraints)) ||
      (sources !== undefined &&
        (!Array.isArray(sources) ||
          !sources.every(
            (source: RuntimeSolverSource) =>
              typeof source?.key === 'string' && typeof source.simpleUrl === 'string'
          )))
    )
      throw invalidPreset()
    const pins = new Set(solver.sdkPinnedPackages)
    const presetNames = new Set<string>()
    const requestedInstalls: PluginPreviewTarget[] = catalog.presets.map(
      (preset: { packageName?: string; pluginName?: string }) => {
        if (typeof preset?.packageName !== 'string' || typeof preset.pluginName !== 'string')
          throw invalidPreset()
        const name = canonicalPackage(preset.packageName)
        const wheels = release.wheels.filter(
          (wheel: { package?: string }) =>
            typeof wheel?.package === 'string' && canonicalPackage(wheel.package) === name
        )
        if (
          presetNames.has(name) ||
          !pins.has(name) ||
          wheels.length !== 1 ||
          typeof wheels[0].version !== 'string' ||
          typeof wheels[0].filename !== 'string' ||
          !wheels[0].filename.endsWith('.whl') ||
          !HEX64_PATTERN.test(wheels[0].sha256?.replace(/^sha256:/, '') ?? '')
        )
          throw invalidPreset()
        presetNames.add(name)
        return {
          pluginName: preset.pluginName,
          packageName: name,
          version: wheels[0].version as string,
        }
      }
    )
    return {
      appVersion,
      sdkVersion: sdkVersion as string,
      pythonVersion: pythonVersion as string,
      sourceCommit: sourceCommit as string,
      runtimeVersion: runtimeVersion as string,
      platform,
      operationId: solver.operationId as string,
      receiptSha256: expected,
      lockSha256,
      files,
      solverInput: solver as RuntimeSolverInput,
      solverHost: {
        hostDependencies,
        hostConstraints: hostConstraints as string[] | undefined,
        sources: sources as RuntimeSolverSource[] | undefined,
      },
      requestedInstalls,
      originAppVersion: receipt.originAppVersion,
    }
  } catch (error) {
    if (error instanceof OperationFailure) throw error
    throw invalidPreset()
  }
}

export type StartupInstalledPreset = NonNullable<
  Awaited<ReturnType<typeof readStartupInstalledPreset>>
>
