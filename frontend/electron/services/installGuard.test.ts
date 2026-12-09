import { execFile } from 'child_process'
import { existsSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import { checkInstallInProgress, installBlockMessage, INSTALLING_MARKER } from './installGuard'

vi.mock('child_process', () => ({ execFile: vi.fn() }))
const execFileMock = vi.mocked(execFile)

type Callback = (error: (Error & { code?: unknown }) | null) => void

function probeExits(code: number | 'spawn-error') {
  execFileMock.mockImplementation(((...args: unknown[]) => {
    const callback = args[args.length - 1] as Callback
    if (code === 0) callback(null)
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

  it('没有标记时不起探测进程', async () => {
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'clear' })
    expect(execFileMock).not.toHaveBeenCalled()
  })

  it('标记存在且安装程序仍持有互斥体时报告安装中，保留标记', async () => {
    const marker = join(installDir, INSTALLING_MARKER)
    writeFileSync(marker, '')
    probeExits(1)
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'installing', marker })
    expect(existsSync(marker)).toBe(true)
  })

  it('标记存在但没有安装程序在跑时报告安装未完成，保留标记并提示重装', async () => {
    const marker = join(installDir, INSTALLING_MARKER)
    writeFileSync(marker, '')
    probeExits(0)
    expect(await checkInstallInProgress(installDir)).toEqual({ state: 'incomplete', marker })
    expect(existsSync(marker)).toBe(true)
    expect(await installBlockMessage(installDir)).toContain('重新运行 AUTO-MAS 安装程序')
    expect(existsSync(marker)).toBe(true)
  })

  it('探测失败时报告无法确认，不删标记', async () => {
    const marker = join(installDir, INSTALLING_MARKER)
    writeFileSync(marker, '')
    probeExits('spawn-error')
    const result = await checkInstallInProgress(installDir)
    expect(result).toMatchObject({ state: 'unknown', marker })
    expect(existsSync(marker)).toBe(true)
  })
})
