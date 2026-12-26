import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import {
  clearAppearanceConfigIfCurrent,
  deferTrayPreferenceSave,
  patchConfigFile,
  pauseWindowStateSaves,
  saveWindowState,
} from './configFile'

vi.mock('fs', async importOriginal => {
  const actual = await importOriginal<typeof import('fs')>()
  return { ...actual, renameSync: vi.fn(actual.renameSync) }
})

let testRoot: string
let configPath: string

beforeEach(() => {
  testRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'auto-mas-config-patch-'))
  configPath = path.join(testRoot, 'config', 'frontend_config.json')
})

afterEach(() => {
  if (
    path.dirname(testRoot) !== path.resolve(os.tmpdir()) ||
    !path.basename(testRoot).startsWith('auto-mas-config-patch-')
  ) {
    throw new Error('测试清理目录超出临时目录')
  }
  fs.rmSync(testRoot, { recursive: true, force: true })
})

const readConfig = () => JSON.parse(fs.readFileSync(configPath, 'utf8'))

describe('主进程配置补丁写入', () => {
  it('只延迟关闭到托盘的偏好，不吞掉其他设置，也不阻塞退出', async () => {
    const tray = { confirmBeforeClose: true, lastCloseAction: 'tray' }
    expect(deferTrayPreferenceSave(configPath, tray)).toBeUndefined()
    const resume = pauseWindowStateSaves(configPath)
    expect(
      deferTrayPreferenceSave(configPath, { ...tray, lastCloseAction: 'quit' })
    ).toBeUndefined()
    expect(deferTrayPreferenceSave(configPath, { ...tray, language: 'en-US' })).toBeUndefined()
    const pending = deferTrayPreferenceSave(configPath, tray)
    expect(fs.existsSync(configPath)).toBe(false)
    patchConfigFile(configPath, { initializedVersion: 'new', UI: { maximized: true } })
    resume(true)
    await expect(pending).resolves.toBeUndefined()
    expect(readConfig()).toEqual({ initializedVersion: 'new', UI: { maximized: true }, ...tray })
  })

  it('托盘偏好写入失败会通知调用方并保留原配置', async () => {
    patchConfigFile(configPath, { lastCloseAction: 'quit' })
    const resume = pauseWindowStateSaves(configPath)
    const pending = deferTrayPreferenceSave(configPath, {
      lastCloseAction: 'tray',
      confirmBeforeClose: false,
    })
    vi.mocked(fs.renameSync).mockImplementationOnce(() => {
      throw new Error('文件占用')
    })
    expect(() => resume(true)).toThrow('文件占用')
    await expect(pending).rejects.toThrow('文件占用')
    expect(readConfig()).toEqual({ lastCloseAction: 'quit' })
  })

  it('延迟保存遇到损坏的窗口设置时保留原文件并解除暂停', () => {
    const resume = pauseWindowStateSaves(configPath)
    saveWindowState(configPath, { maximized: true })
    patchConfigFile(configPath, { UI: null })
    expect(() => resume(true)).toThrow('窗口设置')
    expect(readConfig()).toEqual({ UI: null })
    patchConfigFile(configPath, { UI: { IfShowTray: true } })
    saveWindowState(configPath, { maximized: false })
    expect(readConfig()).toEqual({ UI: { IfShowTray: true, maximized: false } })
  })

  it('损坏的配置会拒绝写入并保留原文件，修复后可重试', () => {
    const fallback = {
      UI: { location: '100,100', size: '1600,1000' },
      Runtime: { LaunchMode: 'auto' },
      custom: 'previous',
    }
    fs.mkdirSync(path.dirname(configPath), { recursive: true })
    fs.writeFileSync(configPath, '{broken', 'utf8')

    expect(() => patchConfigFile(configPath, { language: 'en-US' }, fallback)).toThrow()
    expect(fs.readFileSync(configPath, 'utf8')).toBe('{broken')
    fs.writeFileSync(
      configPath,
      JSON.stringify({
        themeColor: 'green',
        UI: { location: '200,300', size: '1200,900' },
        Runtime: { LaunchMode: 'on' },
        custom: 'latest',
      }),
      'utf8'
    )
    patchConfigFile(configPath, { language: 'en-US' }, fallback)
    expect(readConfig()).toEqual({
      language: 'en-US',
      themeColor: 'green',
      UI: { location: '200,300', size: '1200,900' },
      Runtime: { LaunchMode: 'on' },
      custom: 'latest',
    })
    expect(fs.readdirSync(path.dirname(configPath))).toEqual([path.basename(configPath)])
  })

  it.each(['[]', 'null'])('拒绝覆盖无法合并设置的 JSON %s', raw => {
    fs.mkdirSync(path.dirname(configPath), { recursive: true })
    fs.writeFileSync(configPath, raw, 'utf8')

    expect(() => patchConfigFile(configPath, { language: 'en-US' })).toThrow('JSON 对象')
    expect(() => clearAppearanceConfigIfCurrent(configPath, 'old', () => true)).toThrow('JSON 对象')
    expect(fs.readFileSync(configPath, 'utf8')).toBe(raw)
  })

  it('外观清理替换失败时保留原文件、清理临时文件，并可重试', () => {
    const original = { appearanceId: 'old', themeColor: 'green' }
    const updated = { ...original, appearanceId: null }
    fs.mkdirSync(path.dirname(configPath), { recursive: true })
    fs.writeFileSync(configPath, JSON.stringify(original), 'utf8')
    vi.mocked(fs.renameSync).mockImplementationOnce(tempPath => {
      expect(path.dirname(String(tempPath))).toBe(path.dirname(configPath))
      expect(JSON.parse(fs.readFileSync(tempPath, 'utf8'))).toEqual(updated)
      expect(readConfig()).toEqual(original)
      throw new Error('目标文件被占用')
    })

    expect(() => clearAppearanceConfigIfCurrent(configPath, 'old', () => true)).toThrow(
      '目标文件被占用'
    )
    expect(readConfig()).toEqual(original)
    expect(fs.readdirSync(path.dirname(configPath))).toEqual([path.basename(configPath)])

    expect(clearAppearanceConfigIfCurrent(configPath, 'old', () => true).cleared).toBe(true)
    expect(readConfig()).toEqual(updated)
    expect(fs.readdirSync(path.dirname(configPath))).toEqual([path.basename(configPath)])
  })
})
