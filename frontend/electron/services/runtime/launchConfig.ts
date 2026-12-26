import {
  getDeveloperBackendRepo,
  isDevelopmentEnvironment,
  isPackagedApplication,
} from '../instanceConfig'
/**
 * Runtime 启动模式与可执行文件定位。
 *
 * 源码默认 development，安装版默认 managed。环境变量可覆盖构建默认值；
 * 旧版保存的启动方式不再参与判定。
 */

import { app } from 'electron'
import * as fs from 'fs'
import * as os from 'node:os'
import * as path from 'path'

import { getLogger } from '../logger'

const logger = getLogger('Runtime启动配置')

/** 捆绑在安装包 resources 目录下的 Runtime 文件名。 */
export const RUNTIME_EXECUTABLE_NAME = 'auto-mas-runtime.exe'

/** 启动模式的环境变量名。 */
export const RUNTIME_MODE_ENV = 'AUTO_MAS_RUNTIME_MODE'

/** 开发环境和本地验证包手动指定 Runtime 可执行文件路径的环境变量名。 */
export const RUNTIME_EXE_ENV = 'AUTO_MAS_RUNTIME_EXE'

/** 透传给 Runtime（再到后端）的本地 RDP 组件根目录环境变量名。 */
export const RUNTIME_LOCAL_RDP_ROOT_ENV = 'AUTO_MAS_LOCAL_RDP_ROOT'

/**
 * 后端启动链路。
 *
 * `development` 监督开发者自己的源码检出（要求 `<repo>/main.py`、`<repo>/pyproject.toml`
 * 与已存在的 `<repo>/.venv`，Runtime 不创建它们）；`managed` 监督 Runtime 自己维护的受管工作区。
 */
export type RuntimeLaunchMode = 'development' | 'managed'

const RUNTIME_LAUNCH_MODES: readonly RuntimeLaunchMode[] = ['development', 'managed']

/** 最终生效值的来源，供运行诊断使用。 */
export type RuntimeLaunchModeSource = 'env' | 'default'

/** 一次解析的完整结果：生效模式 + 来源。 */
export interface RuntimeLaunchModeResolution {
  mode: RuntimeLaunchMode
  source: RuntimeLaunchModeSource
}

/** 走 Runtime 监督链路时的定位信息。 */
export interface RuntimeLaunchConfig {
  mode: RuntimeLaunchMode
  /** 找不到可执行文件时为 null，由调用方按 `RUNTIME_NOT_FOUND` 处理。 */
  runtimePath: string | null
  /**
   * 传给 `--app-root` 的 Runtime 根目录：Runtime 在它下面维护 `runtime/`、`runtime-state/`、
   * `debug/runtime/`。`managed` 模式就是安装根（与 `dataRoot` 相同）；`development` 模式是仓外
   * 的独立目录（见 `resolveDevelopmentRuntimeRoot`），**不是**用户数据根，读配置不能用它。
   */
  appRoot: string
  /** `development` 模式传给 `--repo`（源码根）；`managed` 模式不传。 */
  repo?: string
  /** 显式开发入口复用 appRoot 的受管 venv。 */
  reuseManagedEnvironment?: boolean
  /**
   * 用户数据根，即传入 `resolveRuntimeLaunchConfig` 的 `getAppRoot()`：`config/Config.json`、
   * `config/frontend_config.json` 等都在它下面。凡是读用户配置的地方一律用它，不用 `appRoot`。
   */
  dataRoot: string
}

function isRuntimeLaunchMode(value: string): value is RuntimeLaunchMode {
  return (RUNTIME_LAUNCH_MODES as readonly string[]).includes(value)
}

/** 构建默认值只由打包状态决定，Runtime 缺失由启动流程显式报错。 */
function resolveBuildDefaultLaunchMode(): RuntimeLaunchMode {
  return isDevelopmentEnvironment() ? 'development' : 'managed'
}

/** 环境变量可覆盖构建默认值；存量界面设置不再参与启动模式判定。 */
export function resolveRuntimeLaunchModeDetail(): RuntimeLaunchModeResolution {
  // 显式源码路径拥有环境所有权；不能再让 managed 更新/修复这个目录。
  if (getDeveloperBackendRepo()) return { mode: 'development', source: 'env' }
  const rawEnv = process.env[RUNTIME_MODE_ENV]
  if (rawEnv !== undefined && rawEnv.trim() !== '') {
    const normalizedEnv = rawEnv.trim().toLowerCase()
    if (isRuntimeLaunchMode(normalizedEnv)) {
      return { mode: normalizedEnv, source: 'env' }
    }
    logger.warn(
      `${RUNTIME_MODE_ENV} 取值非法：${rawEnv}，改按构建默认值处理（可选值：development/managed）`
    )
  }

  return { mode: resolveBuildDefaultLaunchMode(), source: 'default' }
}

/** 只要最终生效模式时用这个；需要在界面上展示来源时用 `resolveRuntimeLaunchModeDetail`。 */
export function resolveRuntimeLaunchMode(): RuntimeLaunchMode {
  return resolveRuntimeLaunchModeDetail().mode
}

function isExistingFile(candidate: string): boolean {
  try {
    return fs.statSync(candidate).isFile()
  } catch {
    return false
  }
}

/**
 * Runtime 更新（替换线上最新版）时给旧 exe 让路用的备份后缀（`runtimeBinaryService`）。
 *
 * 定义在这里而不是那边：定位 exe 的人要认识它才能在 exe 缺失时把备份找回来，而
 * `runtimeBinaryService` 依赖本模块，反向引用会成环。
 */
export const RUNTIME_BACKUP_SUFFIX = '.old'

/**
 * exe 缺失而备份 `<exe>.old` 还在时，把备份改回正式路径。
 *
 * 只有一种情形会留下这个状态：更新 Runtime 替换 exe 时，旧文件已改名让路、新文件没挪进来、
 * 把旧文件改回去也失败（多半是安全软件正抓着它）。此时目录里没有 `auto-mas-runtime.exe`，
 * 任何依赖定位的路径（启动、第 0 步）都进不去，只有定位这一步能救——所以恢复放在这里，
 * 而不是等同步逻辑再来清理。返回是否真的恢复了。
 */
export function recoverRuntimeBackup(runtimePath: string): boolean {
  if (isExistingFile(runtimePath)) return false
  const backupPath = `${runtimePath}${RUNTIME_BACKUP_SUFFIX}`
  if (!isExistingFile(backupPath)) return false
  try {
    fs.renameSync(backupPath, runtimePath)
    logger.warn(`${runtimePath} 缺失，已用上次替换留下的备份 ${backupPath} 恢复`)
    return true
  } catch (error) {
    logger.warn(
      `${runtimePath} 缺失，且备份 ${backupPath} 无法改回: ${
        error instanceof Error ? error.message : String(error)
      }`
    )
    return false
  }
}

/** build-local-package.ps1 标记的验证包跟踪 dev 后端，也允许验证本地 Runtime。 */
export function isLocalDevelopmentPackage(): boolean {
  return (
    isPackagedApplication() &&
    !!process.resourcesPath &&
    fs.existsSync(path.join(process.resourcesPath, 'auto-mas-backend-dev'))
  )
}

/** 启动与更新共用同一覆盖规则，避免安装版继承开发者的旧构建或跳过更新。 */
export function getRuntimeExecutableOverride(): string | undefined {
  if (!isDevelopmentEnvironment() && !isLocalDevelopmentPackage()) return undefined
  return process.env[RUNTIME_EXE_ENV]?.trim()
}

/** 日常安装版只使用随包 Runtime，缺失时先尝试恢复上次更新的备份。 */
export function resolveRuntimeExecutable(): string | null {
  const configured = getRuntimeExecutableOverride()
  if (configured) {
    if (isExistingFile(configured)) {
      return path.resolve(configured)
    }
    logger.warn(`${RUNTIME_EXE_ENV} 指向的文件不存在：${configured}`)
  }

  if (process.platform === 'darwin' && app && !isPackagedApplication()) {
    if (process.arch !== 'arm64' || configured) return null
    const local = path.join(os.homedir(), '.local', 'bin', 'auto-mas-runtime')
    return isExistingFile(local) ? local : null
  }

  // 非 Electron 环境（单元测试）下 resourcesPath 不存在。
  const resourcesPath = typeof process.resourcesPath === 'string' ? process.resourcesPath : ''
  if (resourcesPath) {
    const bundled = path.join(resourcesPath, RUNTIME_EXECUTABLE_NAME)
    if (isExistingFile(bundled) || recoverRuntimeBackup(bundled)) {
      return bundled
    }
  }

  return null
}

/** `development` 模式下 Runtime 根目录在 userData 里的子目录名。 */
export const RUNTIME_DEVELOPMENT_ROOT_DIRNAME = 'auto-mas-runtime'

/**
 * `development` 模式的 Runtime 根目录（`--app-root`）。
 *
 * Runtime 明确拒绝根目录位于开发源码目录内（`INVALID_ARGUMENT`，
 * `reason=runtime_root_inside_development_repo`），而 Electron 开发态的 `getAppRoot()` 恰好就是
 * 源码仓根；源码仓也不该被 Runtime 的 `runtime/`、`runtime-state/`、`debug/runtime/` 污染。
 * 所以 Runtime 根目录放到仓外：
 * - Electron 环境：`<userData>/auto-mas-runtime`。开发态的 userData 与正式版分开
 *   （`<appData>/AUTO-MAS-dev`），两版各自一份 Runtime 布局，互不干扰；
 * - 非 Electron 环境（单元测试、脚本）：源码根的同级目录 `<父目录>/<源码根目录名>-runtime`，
 *   与源码根一一对应且可预测，不依赖任何全局状态。
 *
 * 这里只算路径，不创建目录：Runtime 要求 `--app-root` 已存在，由真正要起 Runtime 的调用方
 * （`backendService`）在首次使用前创建。
 */
export function resolveDevelopmentRuntimeRoot(dataRoot: string): string {
  const configured = process.env.AUTO_MAS_BACKEND_RUNTIME_ROOT?.trim()
  if (getDeveloperBackendRepo() && configured) return path.resolve(configured)
  if (getDeveloperBackendRepo() && isPackagedApplication()) return path.dirname(app.getPath('exe'))
  if (typeof app?.getPath === 'function') {
    return path.join(app.getPath('userData'), RUNTIME_DEVELOPMENT_ROOT_DIRNAME)
  }
  const sourceRoot = path.resolve(dataRoot)
  return path.join(path.dirname(sourceRoot), `${path.basename(sourceRoot)}-runtime`)
}

/**
 * 汇总本次启动的模式与路径。
 *
 * `appRoot` 参数是用户数据根（`getAppRoot()`）。`managed` 模式下它同时就是 Runtime 根目录；
 * `development` 模式下它是开发者跑的这份源码检出，作为 `--repo` 传给 Runtime，而 Runtime 根目录
 * 另取仓外位置（见 `resolveDevelopmentRuntimeRoot`）。
 */
export function resolveRuntimeDirectories(
  appRoot: string
): Omit<RuntimeLaunchConfig, 'runtimePath'> {
  const mode = resolveRuntimeLaunchMode()
  if (mode === 'development') {
    const developerRepo = getDeveloperBackendRepo()
    return {
      mode,
      appRoot: resolveDevelopmentRuntimeRoot(appRoot),
      repo: developerRepo ?? appRoot,
      dataRoot: developerRepo ?? appRoot,
      reuseManagedEnvironment:
        !!developerRepo &&
        (isPackagedApplication() ||
          (process.platform !== 'darwin' && !!process.env.AUTO_MAS_BACKEND_RUNTIME_ROOT?.trim())),
    }
  }

  return {
    mode,
    appRoot,
    repo: undefined,
    dataRoot: appRoot,
  }
}

export function resolveRuntimeLaunchConfig(appRoot: string): RuntimeLaunchConfig {
  return { ...resolveRuntimeDirectories(appRoot), runtimePath: resolveRuntimeExecutable() }
}

/**
 * 计算本地 RDP 组件（`local-rdp/` 与 `rdp-wrapper/`）的唯一落盘与读取根目录。
 *
 * - 打包安装版或显式 `AUTO_MAS_ENV=production`：落在安装目录的 `resources/`
 *   （安装版挂载 `AUTO_MAS_BACKEND_REPO` 时也固定指向安装目录 `resources/`，避免误写进源码仓）；
 * - 未打包源码 Electron（无论是否指定 `AUTO_MAS_BACKEND_REPO` / 复用发行版目录）：
 *   统一落在目标源码仓的 `frontend/build-native/`。
 */
export function resolveLocalRdpComponentRoot(appRoot: string): string {
  if (isPackagedApplication() || process.env.AUTO_MAS_ENV === 'production') {
    if (isPackagedApplication()) {
      const resourcesPath =
        typeof process.resourcesPath === 'string' && process.resourcesPath.trim()
          ? process.resourcesPath.trim()
          : ''
      if (resourcesPath) return path.resolve(resourcesPath)
      if (typeof app?.getPath === 'function') {
        return path.join(path.dirname(app.getPath('exe')), 'resources')
      }
    }
    return path.join(path.resolve(appRoot), 'resources')
  }
  const repoRoot = resolveRuntimeDirectories(appRoot).repo ?? appRoot
  return path.join(path.resolve(repoRoot), 'frontend', 'build-native')
}
