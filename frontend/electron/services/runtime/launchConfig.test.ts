import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { app } from 'electron'
import {
  getApplicationEnvironment,
  getDevelopmentServerUrl,
  resolveDesktopUpdateTarget,
} from '../instanceConfig'
import { getAppRoot } from '../environmentService'

import {
  RUNTIME_BACKUP_SUFFIX,
  RUNTIME_EXECUTABLE_NAME,
  RUNTIME_EXE_ENV,
  RUNTIME_LOCAL_RDP_ROOT_ENV,
  RUNTIME_MODE_ENV,
  resolveLocalRdpComponentRoot,
  resolveRuntimeExecutable,
  resolveRuntimeLaunchConfig,
} from './launchConfig'
import { buildRuntimeEnv } from './runtimeEnv'

const warn = vi.fn()

vi.mock('../logger', () => ({
  getLogger: () => ({
    error: vi.fn(),
    warn: (...args: unknown[]) => warn(...args),
    info: vi.fn(),
    verbose: vi.fn(),
    debug: vi.fn(),
    silly: vi.fn(),
  }),
}))

vi.mock('electron', () => ({ app: { isPackaged: false } }))

/** 每个用例一个独立目录，避免真实文件系统读写互相污染。 */
let appRoot: string

beforeEach(() => {
  warn.mockClear()
  vi.stubEnv('AUTO_MAS_BACKEND_REPO', undefined)
  delete process.env[RUNTIME_MODE_ENV]
  delete process.env[RUNTIME_EXE_ENV]
  appRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'auto-mas-launch-config-'))
})

afterEach(() => {
  vi.unstubAllEnvs()
  delete process.env.AUTO_MAS_BACKEND_RUNTIME_ROOT
  delete process.env.VITE_DEV_SERVER_URL
  Object.defineProperty(app, 'isPackaged', { value: false, configurable: true })
  Reflect.deleteProperty(app, 'getPath')
  delete process.env[RUNTIME_MODE_ENV]
  delete process.env[RUNTIME_EXE_ENV]
  fs.rmSync(appRoot, { recursive: true, force: true })
})

describe('安装版使用开发后端', () => {
  it('显式选择源码后隔离数据和应用环境，取消选择恢复正式模式', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
    const source = path.join(appRoot, 'source')
    const installed = path.join(appRoot, 'installed')
    Object.defineProperty(app, 'getPath', {
      value: () => path.join(installed, 'AUTO-MAS.exe'),
      configurable: true,
    })
    process.env.AUTO_MAS_BACKEND_REPO = source
    process.env[RUNTIME_EXE_ENV] = process.execPath
    process.env[RUNTIME_MODE_ENV] = 'managed'
    process.env.VITE_DEV_SERVER_URL = 'http://127.0.0.1:5173'
    const config = resolveRuntimeLaunchConfig(installed)
    expect(config).toMatchObject({
      mode: 'development',
      repo: source,
      dataRoot: source,
      appRoot: installed,
      reuseManagedEnvironment: true,
      runtimePath: process.execPath,
    })
    expect(getAppRoot()).toBe(source)
    expect(getApplicationEnvironment()).toBe('development')
    // 安装包仍加载自己的页面，不因切换后端而加载外部页面。
    expect(getDevelopmentServerUrl()).toBeUndefined()
    delete process.env.AUTO_MAS_BACKEND_REPO
    expect(resolveRuntimeLaunchConfig(installed)).toMatchObject({
      mode: 'managed',
      dataRoot: installed,
    })
    expect(getApplicationEnvironment()).toBe('production')
  })
})

describe('源码启动判定', () => {
  afterEach(() => {
    // 本组用例自己设置源码选择与开发服务器变量，统一在组内清理，避免泄漏到后续用例。
    Reflect.deleteProperty(process, 'defaultApp')
    delete process.env.AUTO_MAS_BACKEND_REPO
    delete process.env.VITE_DEV_SERVER_URL
  })

  // Electron 43 起源码 `electron .` 启动时 app.isPackaged 也为 true，只能靠 process.defaultApp 区分。
  it('Electron 43 源码启动仍按开发环境处理', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
    Object.defineProperty(process, 'defaultApp', { value: true, configurable: true })
    process.env.VITE_DEV_SERVER_URL = 'http://127.0.0.1:5173'
    process.env[RUNTIME_EXE_ENV] = process.execPath

    expect(getApplicationEnvironment()).toBe('development')
    expect(resolveRuntimeExecutable()).toBe(process.execPath)
    expect(getDevelopmentServerUrl()).toBe('http://127.0.0.1:5173')
    // 源码启动的安装目录是开发工作区，任一情况下都不能用于正式安装。
    expect(resolveDesktopUpdateTarget()).toBe('disabled')
  })

  it('安装版无 defaultApp 标记时保持正式环境', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })

    expect(getApplicationEnvironment()).toBe('production')
    expect(getDevelopmentServerUrl()).toBeUndefined()
    expect(resolveDesktopUpdateTarget()).toBe('install')
  })

  // 安装版切开发后端时安装目录仍属于自己的安装目录，只按原有规则禁用更新。
  it('安装版切开发后端时不开放桌面更新', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
    process.env.AUTO_MAS_BACKEND_REPO = path.join(appRoot, 'source')

    expect(resolveDesktopUpdateTarget()).toBe('developer')
  })

  // 源码启动同时选了开发后端也不能把开发工作区当安装目标。
  it('源码启动选开发后端后也不开放桌面更新', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
    Object.defineProperty(process, 'defaultApp', { value: true, configurable: true })
    process.env.AUTO_MAS_BACKEND_REPO = path.join(appRoot, 'source')

    // 开发后端优先判定为 developer，但调用方同样关闭桌面更新。
    expect(resolveDesktopUpdateTarget()).toBe('developer')
  })
})

describe('resolveRuntimeExecutable', () => {
  describe('捆绑位置', () => {
    /** 非 Electron 环境没有 resourcesPath，用例自己指一个临时目录。 */
    let resourcesPath: string | undefined
    const processWithResources = process as NodeJS.Process & { resourcesPath?: string }

    beforeEach(() => {
      Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
      resourcesPath = processWithResources.resourcesPath
      processWithResources.resourcesPath = path.join(appRoot, 'resources')
      fs.mkdirSync(processWithResources.resourcesPath, { recursive: true })
    })

    afterEach(() => {
      if (resourcesPath === undefined) {
        delete processWithResources.resourcesPath
      } else {
        processWithResources.resourcesPath = resourcesPath
      }
    })

    it('安装版缺少随包 Runtime 时不借用开发构建，本地验证包仍可指定路径', () => {
      process.env[RUNTIME_EXE_ENV] = process.execPath
      expect(resolveRuntimeLaunchConfig(appRoot).runtimePath).toBeNull()

      fs.writeFileSync(path.join(appRoot, 'resources', 'auto-mas-backend-dev'), '')
      expect(resolveRuntimeLaunchConfig(appRoot).runtimePath).toBe(process.execPath)
    })

    // 恢复真实备份后，后端启动使用的配置也必须能重新定位它。
    it('exe 缺失但上次更新 Runtime 留下的备份还在时，先把备份改回来再用', () => {
      process.env[RUNTIME_EXE_ENV] = process.execPath
      const bundled = path.join(appRoot, 'resources', RUNTIME_EXECUTABLE_NAME)
      fs.writeFileSync(`${bundled}${RUNTIME_BACKUP_SUFFIX}`, 'previous', 'utf8')
      expect(fs.existsSync(bundled)).toBe(false)

      expect(resolveRuntimeExecutable()).toBe(bundled)
      expect(resolveRuntimeLaunchConfig(appRoot).runtimePath).toBe(bundled)
      expect(fs.readFileSync(bundled, 'utf8')).toBe('previous')
      expect(fs.existsSync(`${bundled}${RUNTIME_BACKUP_SUFFIX}`)).toBe(false)
      expect(fs.readdirSync(path.dirname(bundled))).toEqual([RUNTIME_EXECUTABLE_NAME])
      expect(warn).toHaveBeenCalledOnce()
    })
  })
})

describe('本地 RDP 组件根目录与 Runtime 环境变量透传一致', () => {
  afterEach(() => {
    Reflect.deleteProperty(process, 'defaultApp')
    delete process.env.AUTO_MAS_BACKEND_REPO
    delete process.env.AUTO_MAS_BACKEND_RUNTIME_ROOT
    delete process.env.AUTO_MAS_ENV
  })

  it('未打包 Electron 显式挂载开发后端并复用发行目录时，下载落点与透传根目录均指向源码 build-native', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
    Object.defineProperty(process, 'defaultApp', { value: true, configurable: true })
    const source = path.join(appRoot, 'source')
    const installed = path.join(appRoot, 'installed')
    fs.mkdirSync(path.join(installed, 'resources', 'local-rdp'), { recursive: true })
    fs.mkdirSync(path.join(source, 'frontend', 'build-native', 'local-rdp'), { recursive: true })

    process.env.AUTO_MAS_BACKEND_REPO = source
    process.env.AUTO_MAS_BACKEND_RUNTIME_ROOT = installed
    const config = resolveRuntimeLaunchConfig(installed)
    const downloadRoot = resolveLocalRdpComponentRoot(getAppRoot())
    const runtimeEnv = buildRuntimeEnv(config.dataRoot)
    const expected = path.join(source, 'frontend', 'build-native')

    expect(config.appRoot).toBe(installed)
    expect(downloadRoot).toBe(expected)
    expect(runtimeEnv[RUNTIME_LOCAL_RDP_ROOT_ENV]).toBe(expected)
  })

  it('打包安装版挂载开发后端时，下载落点与透传根目录均指向安装目录 resources', () => {
    Object.defineProperty(app, 'isPackaged', { value: true, configurable: true })
    const source = path.join(appRoot, 'source')
    const installed = path.join(appRoot, 'installed')
    Object.defineProperty(app, 'getPath', {
      value: () => path.join(installed, 'AUTO-MAS.exe'),
      configurable: true,
    })
    const processWithResources = process as NodeJS.Process & { resourcesPath?: string }
    const previousResources = processWithResources.resourcesPath
    delete processWithResources.resourcesPath
    try {
      process.env.AUTO_MAS_BACKEND_REPO = source
      const config = resolveRuntimeLaunchConfig(installed)
      const downloadRoot = resolveLocalRdpComponentRoot(getAppRoot())
      const runtimeEnv = buildRuntimeEnv(config.dataRoot)
      const expected = path.join(installed, 'resources')

      expect(downloadRoot).toBe(expected)
      expect(runtimeEnv[RUNTIME_LOCAL_RDP_ROOT_ENV]).toBe(expected)
    } finally {
      if (previousResources !== undefined) {
        processWithResources.resourcesPath = previousResources
      }
    }
  })
})
