import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { copyFile, lstat, mkdir, rename, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { session } from 'electron'
import { downloadAndCopy } from './backendDownloadService'
import { sha256 } from './installedRelease'
import type { AppUpdateSettings } from './appUpdateTypes'
import { createRuntimeClient, type RuntimeLaunchConfig } from './runtime'
import { acquireOperationWriter } from './runtime/operationWriter'
import { activeManifest } from './operationHandoffService'
import { readJson, tag, type StartupConfig } from './startupOperation'
import { compareVersions } from './updateVersion'

const releases = 'https://github.com/AUTO-MAS-Project/AUTO-MAS-Setup/releases'
const executable = 'auto-mas-updater.exe'
const versionPattern = /^v\d+\.\d+\.\d+(?:-beta\.\d+)?$/

/** 旧 Inno 安装和便携版没有安装版本凭据，沿用整包安装器。已有凭据不能与运行中的版本矛盾。 */
export function hasInstalledVersion(root: string, current: string) {
  const marker = join(root, '.auto-mas-version')
  if (!existsSync(marker)) return false
  if (tag(readFileSync(marker, 'utf8').split(/\r?\n/, 1)[0].trim()) !== current)
    throw new Error('安装版本与当前程序不一致，请重新运行完整安装程序')
  return true
}

/** 日常查更没有新主程序时，仍可独立维护更新器。只在空闲安装上操作。 */
export async function refreshIdleUpdater(
  config: RuntimeLaunchConfig,
  input: AppUpdateSettings,
  backendUrl: string,
  signal: AbortSignal
) {
  const { mode, appRoot, dataRoot, runtimePath } = config
  const version = tag(input.currentVersion)
  if (mode !== 'managed' || !runtimePath || !hasInstalledVersion(appRoot, version)) return
  signal.throwIfAborted()
  const client = createRuntimeClient({ appRoot, dataRoot, runtimePath })
  const lost = new AbortController()
  const unlock = await acquireOperationWriter(client, appRoot, version, () => lost.abort())
  try {
    if (!unlock.installGuard || existsSync(activeManifest(appRoot))) return
    const saved = readJson<StartupConfig>(join(dataRoot, 'config/frontend_config.json'))
    if (
      !saved?.initializedVersion ||
      tag(saved.initializedVersion) !== version ||
      !hasInstalledVersion(appRoot, version)
    )
      return
    const control = AbortSignal.any([signal, lost.signal, AbortSignal.timeout(120_000)])
    await prepareUpdater(appRoot, undefined, backendUrl, input.settings.ProxyAddress, control)
  } finally {
    await unlock()
  }
}

export interface UpdaterRelease {
  updaterVersion: string
  asset: string
  size: number
  sha256: string
}

/** 不执行待核验的文件。路径只经环境变量传入，PowerShell 输出限定为签名状态、版本和占用状态。 */
const inspectScript = `
  $ErrorActionPreference = 'Stop'
  $file = $env:MAS_UPDATER_PATH
  Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security')
  $signature = Get-AuthenticodeSignature -LiteralPath $file
  $version = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($file).ProductVersion
  $busy = @(Get-Process -Name auto-mas-updater -ErrorAction SilentlyContinue |
    Where-Object { !$_.Path -or $_.Path -eq $file }).Count -gt 0
  @{signed = $signature.Status -eq 'Valid'; version = $version; busy = $busy} | ConvertTo-Json -Compress
`

async function inspect(file: string) {
  const details = await lstat(file).catch(error => {
    if (error.code !== 'ENOENT') throw error
  })
  if (!details) return
  if (!details.isFile() || details.isSymbolicLink()) throw new Error('更新器路径不是普通文件')
  const shell = join(
    process.env.SystemRoot ?? 'C:\\Windows',
    'System32/WindowsPowerShell/v1.0/powershell.exe'
  )
  const stdout = await new Promise<string>((resolve, reject) => {
    execFile(
      shell,
      ['-NoProfile', '-NonInteractive', '-Command', inspectScript],
      {
        windowsHide: true,
        timeout: 30_000,
        env: { ...process.env, MAS_UPDATER_PATH: file },
      },
      (error, output) => (error ? reject(new Error('未能核实更新器数字签名')) : resolve(output))
    )
  })
  const info = JSON.parse(stdout)
  if (info?.busy !== false) throw new Error('更新器正在运行，请等更新结束后重试')
  const version = 'v' + String(info.version).replace(/^v/, '')
  return {
    version: info.signed === true && versionPattern.test(version) ? version : null,
    size: details.size,
  }
}

/** 旧版本在 UAC 或下载窗口被用户再次打开时，不得将正在交接的记录误判为早死。 */
export async function assertUpdaterIdle(root: string) {
  await inspect(join(root, 'updater', executable))
}

async function releaseInfo(
  proxy: string | null | undefined,
  signal: AbortSignal,
  local?: string | null
) {
  const network = session.fromPartition('updater-release:' + randomUUID())
  if (proxy) await network.setProxy({ proxyRules: proxy })
  const read = async (resource: string) => {
    const response = await network.fetch(releases + '/' + resource + '/updater.json', {
      signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
      cache: 'no-store',
    })
    if (!response.ok) throw new Error('无法获取官方更新器清单，请检查网络后重试')
    const data: UpdaterRelease = await response.json()
    if (
      data?.asset !== executable ||
      typeof data.updaterVersion !== 'string' ||
      !versionPattern.test(data.updaterVersion) ||
      !Number.isSafeInteger(data.size) ||
      data.size <= 0 ||
      typeof data.sha256 !== 'string' ||
      !/^[a-f0-9]{64}$/.test(data.sha256)
    )
      throw new Error('官方更新器清单不完整')
    return data
  }
  const latest = await read('latest/download')
  if (!local || compareVersions(local, latest.updaterVersion) <= 0) return latest
  // latest 镜像滞后时不能降级，也不能只凭自报版本信任本地程序。
  const installed = await read('download/' + local)
  if (installed.updaterVersion !== local) throw new Error('无法核实本地更新器版本')
  return installed
}

/** 在操作租约内完成单独的更新器对齐。换入前始终保留原可执行文件，失败不影响原安装。 */
export async function prepareUpdater(
  root: string,
  minimum: string | undefined,
  backendUrl: string,
  proxy: string | null | undefined,
  signal: AbortSignal,
  progress?: (message: string) => void,
  bundled?: UpdaterRelease
) {
  const directory = join(root, 'updater')
  const installer = join(directory, executable)
  const staged = join(directory, randomUUID() + '.exe')
  const backup = installer + '.bak'
  const pendingBackup = staged + '.bak'
  try {
    signal.throwIfAborted()
    progress?.('正在验证本地更新器和官方发布清单')
    await mkdir(directory, { recursive: true })
    if (!(await lstat(directory)).isDirectory()) throw new Error('更新器目录无效')
    const local = await inspect(installer)
    // 主程序已用官方发行资产摘要核验清单。命中同一签名二进制时，CNB 用户无需再访问 GitHub。
    if (
      minimum &&
      bundled?.updaterVersion === minimum &&
      bundled.asset === executable &&
      local?.version === minimum &&
      bundled.size === local.size &&
      (await sha256(installer)) === bundled.sha256
    ) {
      signal.throwIfAborted()
      return { installer, hash: bundled.sha256 }
    }
    const release = await releaseInfo(proxy, signal, local?.version)
    const { updaterVersion, size, sha256: hash } = release
    if (
      minimum !== undefined &&
      (!versionPattern.test(minimum) || compareVersions(updaterVersion, minimum) < 0)
    )
      throw new Error('目标版本需要更高版本的更新器，请稍后重试或下载完整安装包')
    if (
      local?.version === updaterVersion &&
      local.size === size &&
      (await sha256(installer)) === hash
    )
      return { installer, hash }
    progress?.('正在通过下载中心更新独立更新器')
    await downloadAndCopy(
      backendUrl,
      {
        url: releases + '/download/' + updaterVersion + '/' + executable,
        rid: 'updater-' + updaterVersion,
        content_hash: hash,
      },
      staged,
      { signal }
    )
    const candidate = await inspect(staged)
    if (
      candidate?.version !== updaterVersion ||
      candidate.size !== size ||
      (await sha256(staged)) !== hash
    )
      throw new Error('更新器的数字签名、版本或 SHA-256 校验失败，已保留现有版本')
    signal.throwIfAborted()
    if (local) {
      await copyFile(installer, pendingBackup)
      await rename(pendingBackup, backup)
    }
    signal.throwIfAborted()
    // 同目录原子替换。Windows 会拒绝替换仍在运行的映像。
    await rename(staged, installer)
    if ((await sha256(installer).catch(() => undefined)) !== hash) {
      if (local) await rename(backup, installer)
      else await rm(installer)
      throw new Error('更新器换入后校验失败')
    }
    return { installer, hash }
  } catch (error) {
    if (['EACCES', 'EPERM', 'EROFS', 'EBUSY'].includes((error as NodeJS.ErrnoException).code ?? ''))
      throw new Error('更新器目录只读或正在使用。请关闭更新器后重试，或用完整安装包修复')
    throw error
  } finally {
    await Promise.all(
      [staged, pendingBackup].map(file => rm(file, { force: true }).catch(() => {}))
    )
  }
}
