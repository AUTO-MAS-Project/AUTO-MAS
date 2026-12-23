import { mkdir, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { expect, it, vi } from 'vite-plus/test'
import { RuntimeLifecycleLog } from './runtimeLifecycleLog'

it('将关闭诊断异步写到独立日志，并保留一份原文件轮转', async () => {
  const root = await mkdtemp(join(tmpdir(), 'auto-mas-lifecycle-log-'))
  const file = join(root, 'debug', 'frontend-lifecycle.log')
  const bytes = 2 * 1024 * 1024
  try {
    await mkdir(dirname(file), { recursive: true })
    await writeFile(file, Buffer.alloc(bytes, 'x'))
    const log = new RuntimeLifecycleLog(root)
    log.record('oversized', { data: 'x'.repeat(bytes) })
    log.record('shutdown_result', { runtimePid: 42, confirmedResult: true })
    await vi.waitFor(async () => {
      const row = JSON.parse(await readFile(file, 'utf8'))
      expect(row).toMatchObject({
        event: 'shutdown_result',
        observedAtMs: expect.any(Number),
        runtimePid: 42,
      })
    })
    expect((await stat(file + '.1')).size).toBe(bytes)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})
