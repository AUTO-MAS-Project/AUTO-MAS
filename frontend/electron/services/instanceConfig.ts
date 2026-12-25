/**
 * 实例配置 - 区分开发环境与用户安装的正式版
 *
 * 两者默认共用同一个后端端口与同一个 Electron userData 目录，导致无法同时运行。
 * 本模块集中提供运行环境判定、后端端口与实例名，供主进程与后端服务复用。
 *
 * 不依赖本目录下其它服务，避免与环境或后端启动服务形成循环导入。
 */

import * as fs from 'node:fs'
import * as path from 'path'
import { app } from 'electron'
import type {
  ApplicationEnvironment,
  BackendOwnership,
} from '../../src/platform/runtime/environmentTypes'

// ==================== 常量 ====================

// 正式版固定端口；开发环境错开一位，与 main.py 的 DEFAULT_HTTP_PORT / DEV_HTTP_PORT 保持一致
const DEFAULT_HTTP_PORT = 36163
const DEV_HTTP_PORT = 36164

// 全局快捷键是系统级独占资源，两版同时运行时必须错开，否则后注册的一方静默失效
const STOP_ALL_TASKS_SHORTCUT = 'Control+Shift+Alt+M'
const DEV_STOP_ALL_TASKS_SHORTCUT = 'Control+Shift+Alt+N'

// ==================== 工具函数 ====================

/** 显式选择开发后端；不读取 .env，不根据端口或目录是否存在自动切换。 */
export function getDeveloperBackendRepo(): string | undefined {
  const configured = process.env.AUTO_MAS_BACKEND_REPO?.trim()
  return configured ? path.resolve(configured) : undefined
}

/**
 * Electron 43 起 `app.isPackaged` 对源码 `electron .` 启动也返回 true，
 * 不能再单独用来区分开发版；源码启动时 `process.defaultApp` 为 true，
 * 两个信号都指向安装版才算正式版。
 */
export function isPackagedApplication(): boolean {
  return app?.isPackaged === true && !process.defaultApp
}

// 使用开发后端的安装版也隔离端口、用户数据与遥测。
export function getApplicationEnvironment(): ApplicationEnvironment {
  return isPackagedApplication() && !getDeveloperBackendRepo() ? 'production' : 'development'
}

export function isDevelopmentEnvironment(): boolean {
  return getApplicationEnvironment() === 'development'
}

export function getRendererEnvironmentArguments(): string[] {
  return [
    `--auto-mas-environment=${getApplicationEnvironment()}`,
    `--auto-mas-backend-ownership=${getBackendOwnership()}`,
  ]
}

/** 只连接入口必须显式选择，不根据端口占用接管已有进程。 */
export function getBackendOwnership(): BackendOwnership {
  return process.argv.includes('--connect-existing-backend') ? 'external' : 'owned'
}

export function getDevelopmentServerUrl(): string | undefined {
  return !isPackagedApplication() ? process.env.VITE_DEV_SERVER_URL : undefined
}

/**
 * 桌面安装包的更新归属：只有安装版自己的安装目录才是正式升级的落点。
 *
 * - `install`：安装版，更新落点是自己所在的安装目录；
 * - `developer`：安装版切换到开发后端，安装目录仍属于自己，但沿用原有规则禁用更新；
 * - `disabled`：源码启动，安装目录是开发工作区或源码根（如 `getAppRoot()`），
 *   安装器会把那里当成安装目标，因此不恢复、不检查、不下载也不安装。
 *
 * 开发后端优先判定：源码启动同时选了开发后端也算 `developer`，
 * 但两者在调用方都同样关闭桌面更新，只影响禁用提示的措辞。
 */
export type DesktopUpdateTarget = 'install' | 'developer' | 'disabled'

export function resolveDesktopUpdateTarget(): DesktopUpdateTarget {
  if (getDeveloperBackendRepo()) return 'developer'
  return isPackagedApplication() ? 'install' : 'disabled'
}

// 解析端口号，非法值返回 undefined 交由调用方回退
function parsePort(value: string | undefined): number | undefined {
  if (!value || !/^\d+$/.test(value.trim())) {
    return undefined
  }

  const port = Number(value.trim())
  return port >= 1 && port <= 65535 ? port : undefined
}

// 解析后端 HTTP/WS 端口：环境变量优先，其次按运行环境分流
export function resolveHttpPort(): number {
  const configured = parsePort(process.env.AUTO_MAS_HTTP_PORT)
  if (configured !== undefined) {
    return configured
  }

  return isDevelopmentEnvironment() ? DEV_HTTP_PORT : DEFAULT_HTTP_PORT
}

// 停止全部任务的全局快捷键，开发环境错开以免与正式版互抢
export function resolveStopAllTasksShortcut(): string {
  return isDevelopmentEnvironment() ? DEV_STOP_ALL_TASKS_SHORTCUT : STOP_ALL_TASKS_SHORTCUT
}

// 后端默认端点，云端镜像配置未下发时使用
export function getDefaultApiEndpoints(): { local: string; websocket: string } {
  const port = resolveHttpPort()
  return {
    local: `http://127.0.0.1:${port}`,
    websocket: `ws://127.0.0.1:${port}`,
  }
}

/** 开发版使用独立的用户数据目录；正式版名称来自 package.json 的 productName。 */
export function applyInstanceIdentity(): boolean {
  if (!app || !isDevelopmentEnvironment()) {
    return false
  }

  const instanceName = `${app.getName()}-dev`
  const developerHome = process.env.AUTO_MAS_DEVELOPER_HOME?.trim()
  const userData = developerHome
    ? path.resolve(developerHome, instanceName)
    : path.join(app.getPath('appData'), instanceName)
  if (developerHome) {
    fs.mkdirSync(userData, { recursive: true })
    const profile = path.relative(fs.realpathSync(developerHome), fs.realpathSync(userData))
    if (profile !== instanceName) throw new Error('工作树用户数据目录不能链接到其他目录')
  }
  app.setPath('userData', userData)
  app.setName(instanceName)
  return Boolean(developerHome)
}
