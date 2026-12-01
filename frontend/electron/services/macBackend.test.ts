import { spawn, type ChildProcess } from 'node:child_process'
import { EventEmitter, once } from 'node:events'
import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { PassThrough } from 'node:stream'
import { expect, it, vi } from 'vite-plus/test'
import { launchMacBackend } from './macBackend'

vi.mock('node:child_process', () => ({ spawn: vi.fn() }))

function mockBackendChild(port = 54321) {
  const onWarning = vi.fn()
  const child = Object.assign(new EventEmitter(), {
    pid: undefined as number | undefined,
    stdin: new PassThrough(),
    stdout: new PassThrough(),
    stderr: new PassThrough(),
  })
  const stdio = [child.stdin, child.stdout, child.stderr]
  vi.mocked(spawn).mockReturnValue(Object.assign(child, { stdio }) as unknown as ChildProcess)
  const backend = launchMacBackend({
    source: tmpdir(),
    data: tmpdir(),
    python: 'python',
    port,
    onWarning,
    env: {},
  })
  return { backend, child, onWarning }
}

it('stops the process group when shutdown is requested before spawn completes', async () => {
  const { backend, child } = mockBackendChild()
  const kill = vi.spyOn(process, 'kill').mockReturnValue(true)
  try {
    const stopping = backend.stop()
    expect(kill).not.toHaveBeenCalled()
    expect(backend.pid).toBeUndefined()
    child.pid = 43210
    child.emit('spawn')
    await Promise.resolve()
    expect(backend.pid).toBe(43210)
    expect(kill).toHaveBeenCalledWith(-43210, 'SIGTERM')
    child.emit('exit', null, 'SIGTERM')
    await stopping
  } finally {
    child.emit('close')
    kill.mockRestore()
  }
})

it('同一端口返回其他实例时不发送激活或关闭命令', async () => {
  let probes = 0
  const server = createServer((_request, response) => {
    probes++
    response.end('{}')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const { backend, child } = mockBackendChild((server.address() as AddressInfo).port)
  const kill = vi.spyOn(process, 'kill').mockReturnValue(true)
  const write = vi.spyOn(child.stdin, 'write')
  try {
    child.pid = 43210
    child.emit('spawn')
    await expect(backend.waitReady(vi.fn())).rejects.toThrow('已被其他进程占用')
    expect(probes).toBe(1)
    const stopping = backend.stop()
    await Promise.resolve()
    expect(kill).toHaveBeenCalledWith(-43210, 'SIGTERM')
    expect(write).not.toHaveBeenCalled()
    child.emit('exit', null, 'SIGTERM')
    await stopping
  } finally {
    child.emit('close')
    write.mockRestore()
    kill.mockRestore()
    await new Promise<void>(resolve => server.close(() => resolve()))
  }
})

it('清理超时会报告强制结束，并保留分流的启动日志', async () => {
  vi.useFakeTimers()
  const { backend, child, onWarning } = mockBackendChild()
  const kill = vi.spyOn(process, 'kill').mockReturnValue(true)
  try {
    child.pid = 43210
    child.emit('spawn')
    child.stdout.write('读取')
    child.stderr.write('失败')
    child.stdout.write('配置')
    expect(backend.logs()).toBe('[stdout]\n读取配置\n\n[stderr]\n失败')
    const stopping = backend.stop()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(kill).toHaveBeenCalledWith(-43210, 'SIGKILL')
    child.emit('exit', null, 'SIGKILL')
    const result = await stopping
    expect(result.success).toBe(false)
    expect(onWarning).toHaveBeenCalledExactlyOnceWith(result.error)
  } finally {
    child.emit('close')
    kill.mockRestore()
    vi.useRealTimers()
  }
})
