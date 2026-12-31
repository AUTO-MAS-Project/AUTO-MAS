import { mkdtempSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { pypiSources } from './pypiSource'

const client = vi.hoisted(() => ({ run: vi.fn(), stop: vi.fn(async () => {}) }))
vi.mock('./runtimeClientFactory', () => ({ createRuntimeClient: () => client }))

const official = { key: 'pypi', simpleUrl: 'https://pypi.org/simple/', official: true }
const mirror = { key: 'fast', simpleUrl: 'https://fast.test/simple/', official: false }
const response = (details: object) => ({
  success: true,
  exitCode: 0,
  protocolErrors: [],
  result: { details },
})
const plan = {
  kind: 'package-index',
  sources: [official, mirror],
  metadataOrder: ['fast', 'pypi'],
  artifactOrder: ['pypi', 'fast'],
}
let runtime: { appRoot: string; dataRoot: string; runtimePath: string }

beforeEach(() => {
  const root = mkdtempSync(join(tmpdir(), 'mas-mirror-'))
  runtime = { appRoot: root, dataRoot: root, runtimePath: join(root, 'runtime.exe') }
})
afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
  rmSync(runtime.appRoot, { recursive: true, force: true })
})

it('按 version 协商，合并并发读取，短缓存过期后重新获取双顺序', async () => {
  vi.useFakeTimers()
  client.run.mockImplementation(async ([command]) =>
    response(command === 'version' ? { mirrorResolve: true } : plan)
  )
  const [first, second] = await Promise.all([pypiSources(runtime), pypiSources(runtime)])
  expect(first).toMatchObject({
    metadataOrder: [{ key: 'fast' }, { key: 'pypi' }],
    artifactOrder: [{ key: 'pypi' }, { key: 'fast' }],
  })
  expect(second).toEqual(first)
  await pypiSources(runtime)
  expect(client.run.mock.calls.map(([args]) => args)).toEqual([
    ['version'],
    ['mirror', 'resolve', '--kind', 'package-index'],
  ])
  await vi.advanceTimersByTimeAsync(180_000)
  await pypiSources(runtime)
  expect(client.run).toHaveBeenCalledTimes(4)
  expect(readdirSync(runtime.dataRoot)).toEqual([])
})

it('旧 Runtime 不执行新命令，不可用时只回退只读官方源', async () => {
  client.run.mockResolvedValueOnce(response({})).mockRejectedValueOnce(new Error('unavailable'))
  const fallback = { metadataOrder: [{ key: 'pypi', simpleUrl: official.simpleUrl }] }
  expect(await pypiSources(runtime)).toMatchObject(fallback)
  expect(client.run).toHaveBeenCalledTimes(1)
  expect(await pypiSources({ ...runtime, runtimePath: 'other.exe' })).toMatchObject(fallback)
  expect(await pypiSources()).toMatchObject(fallback)
  expect(readdirSync(runtime.dataRoot)).toEqual([])
})

it('离线空顺序不会从源目录补回官方源', async () => {
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(
      response({ ...plan, offline: true, metadataOrder: [], artifactOrder: [] })
    )
  expect(await pypiSources(runtime)).toMatchObject({ metadataOrder: [], artifactOrder: [] })
})

it('能力查询卡住时释放独立客户端，不阻塞后续撤包检查', async () => {
  vi.useFakeTimers()
  client.run.mockReturnValueOnce(new Promise(() => {}))
  const pending = pypiSources(runtime)
  await vi.advanceTimersByTimeAsync(2_000)
  expect(await pending).toMatchObject({ metadataOrder: [{ key: 'pypi' }] })
  expect(client.stop).toHaveBeenCalled()
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(response(plan))
  expect((await pypiSources(runtime)).metadataOrder[0].key).toBe('fast')
})
