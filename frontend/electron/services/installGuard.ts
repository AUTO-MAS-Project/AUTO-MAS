/**
 * 覆盖安装互斥：安装程序在复制文件期间于安装目录放 `.auto-mas-installing` 标记，并经
 * `AUTO_MAS_Installer_Mutex` 在整个安装期间持有命名互斥体（见 installer/src/windows_ops.rs）。
 *
 * 桌面端在预检、准备 Runtime 环境之前查一次：
 * - 没有标记（安装器尚未进入替换阶段）：日常路径，放行启动；
 * - 安装器持有互斥体：安装还没结束，拒绝启动，不在复制到一半的文件上准备环境；
 * - 有标记但互斥体已不存在：上次安装没有走到结束（取消、失败、断电、被强制结束），文件可能不全，
 *   拒绝启动并提示重新运行安装程序。标记只由 Rust 安装器在提交或完整回滚后删除，桌面端从不删。
 */

import { execFile } from 'child_process'
import { app } from 'electron'
import * as fs from 'fs'
import * as path from 'path'
import { inspectInstalledRelease } from './installedRelease'

export const INSTALLING_MARKER = '.auto-mas-installing'
export const SETUP_MUTEX_NAMES = [
  'AUTO_MAS_Installer_Mutex',
  'Global\\AUTO_MAS_Installer_Mutex',
] as const

export type InstallGuardResult =
  | { state: 'clear' }
  | { state: 'installing'; marker: string }
  | { state: 'incomplete'; marker: string }
  | { state: 'unknown'; marker: string; reason: string }

const PROBE_HELD = 'HELD'
const PROBE_FREE = 'FREE'

/** 探测脚本只用明确哨兵表示结果，PowerShell 的通用异常退出码不参与业务判定。 */
const PROBE_SCRIPT = [
  '$held = $false',
  `foreach ($name in @(${SETUP_MUTEX_NAMES.map(name => `'${name}'`).join(',')})) {`,
  '  try { [System.Threading.Mutex]::OpenExisting($name).Dispose(); $held = $true }',
  '  catch [System.Threading.WaitHandleCannotBeOpenedException] { }',
  '  catch [System.UnauthorizedAccessException] { $held = $true }',
  '}',
  `if ($held) { [Console]::Out.WriteLine('${PROBE_HELD}') } else { [Console]::Out.WriteLine('${PROBE_FREE}') }`,
].join('\n')

function probeSetupMutex(): Promise<'held' | 'free' | { error: string }> {
  return new Promise(resolve => {
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', PROBE_SCRIPT],
      { windowsHide: true, timeout: 15_000 },
      (error, stdout) => {
        if (error) return resolve({ error: error.message })
        const result = stdout.trim()
        if (result === PROBE_HELD) return resolve('held')
        if (result === PROBE_FREE) return resolve('free')
        resolve({ error: `探测脚本返回未知结果: ${result || '<empty>'}` })
      }
    )
  })
}

/**
 * 安装根目录（`AUTO-MAS.exe` 所在目录）。两个启动入口都用它，不从 Runtime 路径反推：
 * `AUTO_MAS_RUNTIME_EXE` 可以指向安装目录以外的 exe。开发态不经安装程序，返回 null。
 */
export function resolveInstallDir(): string | null {
  return app?.isPackaged ? path.dirname(app.getPath('exe')) : null
}

/**
 * 启动入口用：安装未结束或无法确认时返回给用户的提示，可以继续时返回 null。
 * 完整初始化和日常后端启动都检查互斥体与安装标记。旧升级入口额外传入版本，
 * 受管桌面启动通过安装收据和交接检查点单独核验发行身份。
 */
export async function installBlockMessage(
  installDir: string | null = resolveInstallDir(),
  upgrade?: { version: string; initializedVersion?: string }
): Promise<string | null> {
  if (!installDir) return null
  const install = await checkInstallInProgress(installDir)
  if (install.state === 'installing') return '安装程序正在更新 AUTO-MAS，请等安装完成后再启动'
  if (install.state === 'incomplete')
    return '上次安装没有完成，文件可能不全。请重新运行 AUTO-MAS 安装程序，完成后再启动'
  if (install.state === 'unknown')
    return `无法确认上次安装是否已完成（${install.reason}）。请重新运行 AUTO-MAS 安装程序，完成后再启动`
  if (upgrade && upgrade.version !== upgrade.initializedVersion) {
    try {
      const kind = await inspectInstalledRelease(
        installDir,
        upgrade.version,
        upgrade.initializedVersion
      )
      // 旧 bootstrap 不得越过正在等待 T10 接管的用户候选。
      if (kind === 'handoff')
        return '已保留待接管的升级记录，当前启动流程无法继续，请使用支持升级接管的版本'
    } catch (error) {
      return error instanceof Error ? error.message : '无法确认安装完整性，请重新运行安装程序'
    }
  }
  return null
}

/** `installDir` 是安装根目录（`AUTO-MAS.exe` 所在目录）。 */
export async function checkInstallInProgress(installDir: string): Promise<InstallGuardResult> {
  const marker = path.join(installDir, INSTALLING_MARKER)
  if (process.platform !== 'win32') return { state: 'clear' }
  // 安装器先提交标记，再清点并等待旧进程退出；解包尚不接触目标文件。
  try {
    await fs.promises.stat(marker)
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === 'ENOENT') return { state: 'clear' }
    return { state: 'unknown', marker, reason: String(err) }
  }
  const probe = await probeSetupMutex()
  if (probe === 'held') return { state: 'installing', marker }

  if (probe === 'free') return { state: 'incomplete', marker }

  return { state: 'unknown', marker, reason: probe.error }
}
