import { mkdtemp, readFile, rm } from 'node:fs/promises'
import os from 'node:os'
import type { RuntimeResultEvent } from '../runtime/protocol'
import path from 'node:path'
import { expect, it, vi } from 'vite-plus/test'
import { StartupHardwareLog } from './localLog'
import { StartupAttempt } from './monitor'

async function withAttempt(
  run: (attempt: StartupAttempt, log: StartupHardwareLog) => void | Promise<void>
) {
  const directory = await mkdtemp(path.join(os.tmpdir(), 'mas-hardware-progress-'))
  const log = new StartupHardwareLog(directory)
  const attempt = new StartupAttempt(null, {
    log,
    directories: [],
    graphics: async () => ({}),
    scope: 'managed',
    acceleration: 'unknown',
  })
  try {
    await run(attempt, log)
  } finally {
    attempt.stop()
    await log.drain()
    await rm(directory, { recursive: true, force: true })
  }
}

it('安装文件和后续 uv 传输合计，重复的字节进度只计算一次', () =>
  withAttempt(attempt => {
    const mib = 2 ** 20
    const transfer = attempt.beginDesktopDownload(1)!
    transfer(8 * mib, undefined)
    transfer(64 * mib, undefined)
    transfer(64 * mib, undefined)
    expect(attempt.snapshot().downloaded).toBe('16-128MiB')
    const base = { protocol: 1, operationId: 'bootstrap', timestamp: '', sequence: 1 }
    attempt.progress({
      ...base,
      type: 'hello',
      runtimeVersion: 'test',
      capabilities: [],
      command: 'bootstrap',
    })
    attempt.progress({
      ...base,
      type: 'progress',
      stage: 'uv.download',
      status: 'running',
      message: '',
      current: 64 * mib,
    })
    expect(attempt.snapshot().downloaded).toBe('128-1024MiB')
    attempt.stop()
    const switches = attempt.snapshot().source_switches
    expect(attempt.beginDesktopDownload(2)).toBeUndefined()
    expect(attempt.snapshot().source_switches).toBe(switches)
  }))

it('跨命令累计归档耗时，复用缓存和重复终态不会覆盖或重复计算', () =>
  withAttempt(attempt => {
    const archives = [
      { cached: false, downloadMs: 4_000, verifyMs: 500, unpackMs: 3_000 },
      { cached: true, downloadMs: 0, verifyMs: 0, unpackMs: 0 },
      { cached: false, downloadMs: 4_000, verifyMs: 600, unpackMs: 4_000 },
    ]
    const times = archives.map((startupArchive, i) => {
      const base = { protocol: 1, operationId: String(i), timestamp: '' }
      attempt.progress({
        ...base,
        type: 'hello',
        sequence: 1,
        command: 'bootstrap',
        capabilities: [],
        runtimeVersion: 'test',
      })
      const result: RuntimeResultEvent = {
        ...base,
        type: 'result',
        sequence: 2,
        success: true,
        code: 'OK',
        stage: 'bootstrap',
        status: 'ready_to_start',
        message: '',
        retryable: false,
        remediation: [],
        details: { startupArchive },
      }
      attempt.progress(result)
      attempt.progress(result)
      const { download_time, verify_time, unpack_time, cache_reused } = attempt.snapshot()
      return [download_time, verify_time, unpack_time, cache_reused]
    })
    expect(times).toEqual([
      ['1-5s', '<1s', '1-5s', 'no'],
      ['1-5s', '<1s', '1-5s', 'yes'],
      ['5-15s', '1-5s', '5-15s', 'yes'],
    ])
  }))

it('自动修复再次失败时保留两次现场，同一个失败传到初始化终态时只写一次', () =>
  withAttempt((attempt, log) => {
    const write = vi.spyOn(log, 'write')
    attempt.beginStage('dependency')('failure', 'PYTHON_VERSION_MISMATCH')
    attempt.beginStage('python')('failure', 'ENVIRONMENT_BROKEN')
    attempt.logResult('initialization', 'failure', 'python')
    const windows = write.mock.calls.filter(([event]) => event === '失败前15秒')
    expect(windows.map(([, row]) => row.stage)).toEqual(['dependency', 'python'])
  }))

it('停止采样后才失败时按真正的失败时刻过滤最近读数', async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'mas-hardware-expired-'))
  const log = new StartupHardwareLog(dir)
  const attempt = new StartupAttempt(null, {
    log,
    directories: [],
    graphics: async () => ({}),
    scope: 'desktop',
    acceleration: 'unknown',
  })
  try {
    attempt.stop()
    const clock = vi.spyOn(performance, 'now').mockReturnValue(attempt.started + 61_000)
    try {
      attempt.logResult('backend', 'failure')
    } finally {
      clock.mockRestore()
    }
    await log.drain()
    const rows = (await readFile(path.join(dir, 'startup-hardware.log'), 'utf8'))
      .trim()
      .split('\n')
      .map(line => JSON.parse(line))
    expect(rows.find(row => row.event === '阶段结果')).toMatchObject({
      elapsed_ms: 61000,
      readings: {},
    })
    expect(rows.find(row => row.event === '阶段结果').sample_age_ms).toBeGreaterThan(15000)
    expect(rows.find(row => row.event === '失败前15秒').samples).toEqual([])
  } finally {
    attempt.stop()
    await log.drain()
    await rm(dir, { recursive: true, force: true })
  }
})
