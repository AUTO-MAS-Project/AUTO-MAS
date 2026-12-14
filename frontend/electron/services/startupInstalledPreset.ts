import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { lstat, readFile, realpath } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { OperationFailure } from './operationHandoffService'
import type { RuntimeSolverSource } from './runtime/client'
import { compareVersions } from './updateVersion'
import { canonicalPackage, type PluginPreviewTarget } from './runtime/pluginConflictReport'

const PRESET = 'resources/preset'
const INPUT_FILES = ['solver-input.json', 'native.uv.lock', 'evidence.json'] as const
const CATALOG = 'version-plugins.json'
const DIGEST = /^[a-f0-9]{64}$/
const COMMIT = /^[a-f0-9]{40}$/
const ULID = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/
const VERSION = /^v?\d+\.\d+\.\d+(?:-beta\.\d+)?$/
const releaseTag = (version: string) => 'v' + version.replace(/^v/i, '')
const sha256 = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex')

function invalidPreset() {
  return new OperationFailure(
    'STARTUP_INSTALLER_PRESET_INVALID',
    'startup.handoff',
    false,
    '安装包的预置发行清单缺失、损坏或与当前版本不一致，请重新运行完整安装程序。'
  )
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

async function hashInstalledFile(root: string, name: string) {
  const path = join(root, name)
  if (!(await lstat(path)).isFile() || relative(path, await realpath(path))) throw invalidPreset()
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(path)) hash.update(chunk)
  return hash.digest('hex')
}

/** 同版启动只核对持久发行身份，允许 Runtime 和同 SDK 源码独立升级。 */
export async function readInstalledStartupSdk(
  appRoot: string,
  version: string,
  receiptSha256?: string
) {
  try {
    const root = await realpath(appRoot)
    const marker = await optionalFile(join(root, '.auto-mas-version'), 1024)
    if (!marker) return
    const [installed, expected, ...rest] = marker.toString('utf8').trim().split(/\r?\n/)
    if (expected === 'legacy' && !receiptSha256) return
    if (
      !VERSION.test(installed) ||
      releaseTag(installed) !== releaseTag(version) ||
      !expected ||
      !DIGEST.test(expected) ||
      rest.length ||
      (receiptSha256 && receiptSha256 !== expected)
    )
      throw invalidPreset()
    const receipt = await optionalFile(join(root, PRESET, 'release.json'), 4 * 1024 * 1024)
    if (!receipt || sha256(receipt) !== expected) throw invalidPreset()
    const release = JSON.parse(receipt.toString('utf8'))
    if (
      release.schemaVersion !== 1 ||
      release.appVersion !== releaseTag(version) ||
      typeof release.sdkVersion !== 'string' ||
      !release.sdkVersion
    )
      throw invalidPreset()
    return release.sdkVersion as string
  } catch (error) {
    if (error instanceof OperationFailure) throw error
    throw invalidPreset()
  }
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
      !VERSION.test(installed) ||
      releaseTag(installed) !== appVersion ||
      !expected ||
      rest.length
    )
      throw invalidPreset()
    if (expected === 'legacy') return
    if (!DIGEST.test(expected)) throw invalidPreset()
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
    const manifest = await optionalFile(join(root, PRESET, 'release.json'), 4 * 1024 * 1024)
    if (!manifest || sha256(manifest) !== expected) throw invalidPreset()
    const release = JSON.parse(manifest.toString('utf8'))
    const {
      sourceCommit,
      sdkVersion,
      pythonVersion,
      runtimeVersion,
      platform,
      sha256: hashes,
    } = release
    if (
      release.schemaVersion !== 1 ||
      release.appVersion !== appVersion ||
      typeof sourceCommit !== 'string' ||
      !COMMIT.test(sourceCommit) ||
      typeof sdkVersion !== 'string' ||
      !sdkVersion ||
      typeof pythonVersion !== 'string' ||
      !/^\d+\.\d+\.\d+$/.test(pythonVersion) ||
      typeof runtimeVersion !== 'string' ||
      !runtimeVersion ||
      platform !== 'win32-x64' ||
      !hashes ||
      !Array.isArray(release.wheels)
    )
      throw invalidPreset()

    for (const file of ['AUTO-MAS.exe', 'resources/auto-mas-runtime.exe']) {
      if ((await hashInstalledFile(root, file)) !== hashes[file]) throw invalidPreset()
    }
    const files = new Map<string, Buffer>()
    for (const name of [CATALOG, ...INPUT_FILES]) {
      const bytes = await optionalFile(
        join(root, PRESET, name),
        (name === 'native.uv.lock' ? 16 : 4) * 1024 * 1024
      )
      if (!bytes || sha256(bytes) !== hashes[`${PRESET}/${name}`]) throw invalidPreset()
      files.set(name, bytes)
    }
    const catalog = JSON.parse(files.get(CATALOG)!.toString('utf8'))
    const solver = JSON.parse(files.get('solver-input.json')!.toString('utf8'))
    const evidence = JSON.parse(files.get('evidence.json')!.toString('utf8'))
    const lockSha256 = hashes[`${PRESET}/native.uv.lock`] as string
    if (
      catalog.schema !== 1 ||
      catalog.targetVersion !== appVersion ||
      !Array.isArray(catalog.presets) ||
      !catalog.presets.length ||
      !ULID.test(solver.operationId ?? '') ||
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
      !/^sha256:[a-f0-9]{64}$/.test(evidence.solverInputDigest)
    )
      throw invalidPreset()
    const strings = (values: unknown): values is string[] =>
      Array.isArray(values) && values.every(value => typeof value === 'string')
    const { hostDependencies, hostConstraints, sources } = solver
    if (
      solver.schemaVersion !== 1 ||
      !strings(solver.sdkPinnedPackages) ||
      !strings(hostDependencies) ||
      (hostConstraints !== undefined && !strings(hostConstraints)) ||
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
          !DIGEST.test(wheels[0].sha256?.replace(/^sha256:/, '') ?? '')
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
