import { spawn, type ChildProcess } from 'node:child_process'
import { EventEmitter } from 'node:events'
import { tmpdir } from 'node:os'
import { PassThrough } from 'node:stream'
import { expect, it, vi } from 'vite-plus/test'
import { launchMacBackend } from './macBackend'

vi.mock('node:child_process', () => ({ spawn: vi.fn() }))

function mockBackendChild() {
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
    port: 54321,
    env: {},
  })
  return { backend, child }
}

it('stops the process group when shutdown is requested before spawn completes', async () => {
  const { backend, child } = mockBackendChild()
  const kill = vi.spyOn(process, 'kill').mockReturnValue(true)
  try {
    const stopping = backend.stop()
    expect(kill).not.toHaveBeenCalled()
    child.pid = 43210
    child.emit('spawn')
    await Promise.resolve()
    expect(kill).toHaveBeenCalledWith(-43210, 'SIGTERM')
    child.emit('exit', null, 'SIGTERM')
    await stopping
  } finally {
    child.emit('close')
    kill.mockRestore()
  }
})

it('同一端口返回其他实例时不发送激活或关闭命令', async () => {
  const { backend, child } = mockBackendChild()
  const fetchHealth = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'))
  const kill = vi.spyOn(process, 'kill').mockReturnValue(true)
  const write = vi.spyOn(child.stdin, 'write')
  try {
    child.pid = 43210
    child.emit('spawn')
    await expect(backend.waitReady(vi.fn())).rejects.toThrow('已被其他进程占用')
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
    fetchHealth.mockRestore()
  }
})
