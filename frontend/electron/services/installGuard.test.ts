import { execFile } from 'child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { checkInstallInProgress, installBlockMessage, INSTALLING_MARKER } from './installGuard'

vi.mock('child_process', () => ({ execFile: vi.fn() }))
const execFileMock = vi.mocked(execFile)

type Callback = (error: (Error & { code?: unknown }) | null, stdout?: string) => void

function probeExits(code: number | 'spawn-error', stdout?: string) {
  execFileMock.mockImplementation(((...args: unknown[]) => {
    const callback = args[args.length - 1] as Callback
    if (code === 0) callback(null, stdout)
    else if (code === 'spawn-error')
      callback(Object.assign(new Error('ENOENT'), { code: 'ENOENT' }))
    else callback(Object.assign(new Error(`exit ${code}`), { code }))
  }) as unknown as typeof execFile)
}

describe.runIf(process.platform === 'win32')('checkInstallInProgress', () => {
  let installDir: string
  beforeEach(() => {
    execFileMock.mockReset()
    installDir = mkdtempSync(join(tmpdir(), 'auto-mas-install-guard-'))
  })

  afterEach(() => rmSync(installDir, { recursive: true, force: true }))

  it('没有标记且没有安装程序运行时放行', async () => {
    probeExits(0, 'FREE\r\n')
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'clear' })
    expect(execFileMock).not.toHaveBeenCalled()
  })

  it('暂存解包阶段尚未覆盖任何文件，冷启动无需探测互斥体', async () => {
    probeExits(0, 'HELD\r\n')
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'clear' })
    expect(execFileMock).not.toHaveBeenCalled()
  })

  it('标记存在且安装程序仍持有互斥体时报告安装中，保留标记', async () => {
    const marker = join(installDir, INSTALLING_MARKER)
    writeFileSync(marker, '')
    probeExits(0, 'HELD\r\n')
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'installing', marker })
    expect(existsSync(marker)).toBe(true)
  })

  it('标记存在但没有安装程序在跑时报告安装未完成，保留标记并提示重装', async () => {
    const marker = join(installDir, INSTALLING_MARKER)
    writeFileSync(marker, '')
    probeExits(0, 'FREE\r\n')
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'incomplete', marker })
    expect(existsSync(marker)).toBe(true)
    expect(await installBlockMessage(installDir)).toContain('重新运行 AUTO-MAS 安装程序')
    expect(existsSync(marker)).toBe(true)
  })

  it.each([
    ['spawn-error', undefined],
    [1, undefined],
    [0, 'unexpected output'],
  ] as const)('探测退出码 %s、输出 %s 时报告无法确认，不删标记', async (code, stdout) => {
    const marker = join(installDir, INSTALLING_MARKER)
    writeFileSync(marker, '')
    probeExits(code, stdout)
    const result = await checkInstallInProgress(installDir)
    expect(result).toMatchObject({ state: 'unknown', marker })
    expect(existsSync(marker)).toBe(true)
  })
})
