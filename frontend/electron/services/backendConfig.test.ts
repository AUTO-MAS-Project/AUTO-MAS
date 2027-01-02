import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { readBackendDocument } from './backendConfig'
import { buildRuntimeEnv } from './runtime/runtimeEnv'

// 纯配置读取测试不应启动/下载 Electron。按安装版环境验证 YAML 遥测开关，
// 避免开发态默认禁用遥测掩盖配置优先级问题。
vi.mock('electron', () => ({ app: { isPackaged: true } }))
vi.mock('./logger', () => ({ getLogger: () => ({ info: vi.fn(), warn: vi.fn() }) }))

let root: string

function write(name: string, text: string): void {
  fs.writeFileSync(path.join(root, 'config', name), text, 'utf8')
}

beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), 'mas-yaml-reader-'))
  fs.mkdirSync(path.join(root, 'config'))
})

afterEach(() => fs.rmSync(root, { recursive: true, force: true }))

describe('配置升级前后的 Electron 文件读取', () => {
  it('更新代理传入 Runtime，并记录被覆盖的用户环境供后端恢复', () => {
    const ambient = 'http://ambient.example:9999'
    vi.stubEnv('HTTP_PROXY', ambient)
    try {
      write('setting.yaml', 'Update:\n  ProxyAddress: 127.0.0.1:12450\n')
      const overrides = buildRuntimeEnv(root)
      expect(overrides.HTTP_PROXY).toBe('http://127.0.0.1:12450')
      expect(overrides.HTTPS_PROXY).toBe('http://127.0.0.1:12450')
      expect(overrides.NO_PROXY).toBe('127.0.0.1,localhost,::1')
      const baseline = Object.entries(JSON.parse(overrides.AUTO_MAS_UPDATE_PROXY_BASELINE ?? '{}'))
      expect(
        baseline.some(([key, value]) => key.toUpperCase() === 'HTTP_PROXY' && value === ambient)
      ).toBe(true)
      expect(process.env.HTTP_PROXY).toBe(ambient)
      write('setting.yaml', 'Update:\n  ProxyAddress: ""\n')
      expect(buildRuntimeEnv(root)).not.toHaveProperty('AUTO_MAS_UPDATE_PROXY_BASELINE')
    } finally {
      vi.unstubAllEnvs()
    }
  })

  it('YAML 优先于旧 JSON，遥测设置传入 Runtime', () => {
    write(
      'ScriptConfig.json',
      JSON.stringify({
        instances: [{ uid: 'script', type: 'GeneralConfig' }],
        script: {
          SubConfigsInfo: {
            UserData: {
              instances: [{ uid: 'user', type: 'GeneralUserConfig' }],
              user: { Info: { Name: 'account' } },
            },
          },
        },
      })
    )
    expect(readBackendDocument(root, 'scripts.yaml', 'ScriptConfig.json')).toEqual({
      order: [{ uid: 'script', type: 'GeneralConfig' }],
      data: {
        script: {
          UserData: {
            order: [{ uid: 'user', type: 'GeneralUserConfig' }],
            data: { user: { Info: { Name: 'account' } } },
          },
        },
      },
    })
    write('Config.json', JSON.stringify({ Function: { IfEnableTelemetry: true } }))
    write('setting.yaml', 'Function:\n  IfEnableTelemetry: false\n')
    expect(buildRuntimeEnv(root)).toMatchObject({
      AUTO_MAS_ENV: 'production',
      AUTO_MAS_TELEMETRY: 'disabled',
    })
    fs.rmSync(path.join(root, 'config', 'setting.yaml'))
    write('.config-migration-v2.json', JSON.stringify({ version: 2, complete: true }))
    write('Config.json', JSON.stringify({ Function: { IfEnableTelemetry: false } }))
    expect(readBackendDocument(root, 'setting.yaml', 'Config.json')).toBeUndefined()
    fs.rmSync(path.join(root, 'config', '.config-migration-v2.json'))
    write('setting.yaml', 'Function: [broken')
    write('Config.json', JSON.stringify({ Function: { IfEnableTelemetry: false } }))
    expect(readBackendDocument(root, 'setting.yaml', 'Config.json')).toBeUndefined()
  })
})
