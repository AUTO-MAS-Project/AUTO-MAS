import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import AdmZip = require('adm-zip')
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { stringify } from 'yaml'
import { resolveFrameworkIssueReport } from './maafwIssueReportService'
import {
  compareNativeVersions,
  probeProjectRuntime,
  readNativeVersion,
} from './maafwProjectRuntimeProbe'

vi.mock('./logger', () => ({
  getLogger: () => ({
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
    verbose: vi.fn(),
    debug: vi.fn(),
    silly: vi.fn(),
  }),
}))

describe('MaaFW 问题包原生库版本探针', () => {
  let root: string
  let native: string

  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'mfw-probe-'))
    native = path.join(root, 'native')
    fs.mkdirSync(native)
  })

  afterEach(() => {
    fs.rmSync(root, { recursive: true, force: true })
  })

  it.each([
    ['v5.16.1', '5.16.1'],
    ['v5.13.0-beta.2', '5.13.0-beta.2'],
    ['v6.1.0-beta.2\0v6.1.0-bH', '6.1.0-beta.2'],
    ['v6.0.0-beta.3\0v6.0.0-bA', '6.0.0-beta.3'],
    ['v6.1.0-bH', null],
    ['v6.1.0-beta.2\0v6.1.0-beta.1', null],
    ['v6.1.0-beta.2\0v6.1.0-b.2', '6.1.0-beta.2'],
  ])('读取唯一有效版本 %j', (contents, expected) => {
    fs.writeFileSync(path.join(native, 'MaaFramework.dll'), `\0${contents}\0`)
    expect(readNativeVersion(native)).toBe(expected)
  })

  it('同一发行版按实际预发布版本顺序比较', () => {
    expect(compareNativeVersions('6.1.0-beta.10', '6.1.0-beta.2')).toBeGreaterThan(0)
    expect(compareNativeVersions('6.1.0-rc.1', '6.1.0-beta.10')).toBeGreaterThan(0)
    expect(compareNativeVersions('6.1.0', '6.1.0-rc.1')).toBeGreaterThan(0)
    expect(compareNativeVersions('6.1.0-beta.2', '6.1.0-b.2')).toBe(0)
    expect(compareNativeVersions('6.1.0-dev.1', '6.1.0-alpha.1')).toBeLessThan(0)
    expect(compareNativeVersions('6.1.0-post.1', '6.1.0')).toBeGreaterThan(0)
    expect(compareNativeVersions('6.1.0-1', '6.1.0-post.1')).toBe(0)
  })

  it.each([
    ['v6.1.0-beta.2', 'runtimes/win-x64/native', '6.1.0-beta.2', true],
    ['v6.1.0-beta.2\0v6.1.0-bH', 'runtimes/win-x64/native', '6.1.0-beta.2', true],
    ['v6.0.0-beta.3\0v6.0.0-bA', 'runtimes/win-x64/native', '6.0.0-beta.3', true],
    ['v6.1.0-beta.2\0v6.1.0-beta.1', 'maafw', '5.16.1', false],
  ])(
    '导出问题包时报告运行时所选的库 %j',
    async (contents, nativeDir, nativeVersion, hasAgentServer) => {
      const uid = '00000000000100000000000000000000'
      function write(relative: string, text: string) {
        const file = path.join(root, relative)
        fs.mkdirSync(path.dirname(file), { recursive: true })
        fs.writeFileSync(file, text)
      }
      write(
        'config/scripts.yaml',
        stringify({
          order: [{ uid, type: 'MaaFWConfig' }],
          data: { [uid]: { Info: { Name: 'M9A fixture', Path: path.join(root, 'source') } } },
        })
      )
      const view = `data/mfw/${uid.slice(0, 12)}`
      write(`${view}/interface.json`, '{"name":"M9A fixture"}')
      write(`${view}/maafw/MaaFramework.dll`, '\0v5.16.1\0')
      write(`${view}/runtimes/win-x64/native/MaaFramework.dll`, `\0${contents}\0`)
      write(`${view}/runtimes/win-x64/native/MaaAgentServer.dll`, '\0')

      const expected = {
        python: null,
        nativeDir,
        nativeVersion,
        nativeHasAgentServer: hasAgentServer,
        checkUsedProjectNative: false,
      }
      // 走与托管卡片导出相同的 ZIP 保存入口，只放版本字符串，不提供自带解释器或可加载的 DLL。
      const target = resolveFrameworkIssueReport(
        root,
        uid,
        { configType: 'MaaFWConfig', displayName: 'MFW', scope: 'project' },
        new Set(['MaaFWConfig'])
      )!
      const destination = path.join(root, 'report.zip')
      expect((await target.save(destination)).success).toBe(true)
      const manifest = JSON.parse(new AdmZip(destination).readAsText('manifest.json'))
      expect(manifest.scripts[0].projectRuntime).toMatchObject(expected)
      expect(await probeProjectRuntime(path.join(root, view))).toMatchObject(expected)
    }
  )
})
