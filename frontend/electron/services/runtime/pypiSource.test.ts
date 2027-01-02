import { mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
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
  writeFileSync(runtime.runtimePath, 'old')
})
afterEach(() => {
  vi.useRealTimers()
  vi.resetAllMocks()
  rmSync(runtime.appRoot, { recursive: true, force: true })
})

it('同一程序只协商一次，并发共享规划，重试时读取最新顺序与冷却', async () => {
  client.run.mockImplementation(async ([command]) =>
    response(command === 'version' ? { mirrorResolve: true } : plan)
  )
  const [first, second] = await Promise.all([pypiSources(runtime), pypiSources(runtime)])
  expect(first).toMatchObject({
    metadataOrder: [{ key: 'fast' }, { key: 'pypi' }],
  })
  expect(second).toEqual(first)
  expect(client.run.mock.calls.map(([args]) => args)).toEqual([
    ['version'],
    ['mirror', 'resolve', '--kind', 'package-index'],
  ])
  client.run.mockResolvedValueOnce(
    response({
      ...plan,
      metadataOrder: ['pypi', 'fast'],
      sourceState: { fast: { cooldownUntil: 'invalid' } },
    })
  )
  const { metadataOrder } = await pypiSources(runtime)
  expect(metadataOrder.map(s => s.key)).toEqual(['pypi', 'fast'])
  expect(metadataOrder[1]).toEqual({ key: 'fast', simpleUrl: mirror.simpleUrl })
  expect(client.run.mock.calls.slice(2).map(([args]) => args)).toEqual([
    ['mirror', 'resolve', '--kind', 'package-index'],
  ])
  expect(readdirSync(runtime.dataRoot)).toEqual(['runtime.exe'])
})

it('旧版或缺少 Runtime 时保留六源兜底，原地升级后立即协商新能力', async () => {
  client.run.mockResolvedValueOnce(response({}))
  const fallback = await pypiSources()
  expect(fallback.metadataOrder.map(s => s.key)).toEqual([
    'pypi',
    'aliyun',
    'tsinghua',
    'tencent',
    'ustc',
    'huawei',
  ])
  expect(await pypiSources(runtime)).toEqual(fallback)
  expect(await pypiSources(runtime)).toEqual(fallback)
  expect(client.run).toHaveBeenCalledTimes(1)
  writeFileSync(runtime.runtimePath, 'upgraded')
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(response(plan))
  expect((await pypiSources(runtime)).metadataOrder[0].key).toBe('fast')
  expect(readdirSync(runtime.dataRoot)).toEqual(['runtime.exe'])
})

it('离线空顺序不会从源目录补回官方源', async () => {
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(
      response({ ...plan, offline: true, metadataOrder: [], artifactOrder: [] })
    )
  expect(await pypiSources(runtime)).toMatchObject({ metadataOrder: [] })
})

it('能力查询卡住时释放独立客户端，不阻塞后续撤包检查', async () => {
  vi.useFakeTimers()
  client.run.mockReturnValueOnce(new Promise(() => {}))
  const pending = pypiSources(runtime)
  await vi.waitFor(() => expect(client.run).toHaveBeenCalled())
  await vi.advanceTimersByTimeAsync(4_000)
  const joined = pypiSources(runtime)
  await vi.advanceTimersByTimeAsync(1_000)
  expect((await pending).metadataOrder).toHaveLength(6)
  expect(await joined).toEqual(await pending)
  expect(client.stop).toHaveBeenCalledOnce()
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(response(plan))
  expect((await pypiSources(runtime)).metadataOrder[0].key).toBe('fast')
})

it('冷启动和规划可合用 5 秒，后续规划超时不缓存降级结果', async () => {
  vi.useFakeTimers()
  client.run.mockImplementation(async ([command]) => {
    await new Promise(done => setTimeout(done, 2100))
    return response(command === 'version' ? { mirrorResolve: true } : plan)
  })
  const cold = pypiSources(runtime)
  await vi.waitFor(() => expect(client.run).toHaveBeenCalled())
  await vi.advanceTimersByTimeAsync(4200)
  expect((await cold).metadataOrder[0].key).toBe('fast')
  client.run.mockReturnValueOnce(new Promise(() => {}))
  const stalled = pypiSources(runtime)
  await vi.waitFor(() => expect(client.run).toHaveBeenCalledTimes(3))
  await vi.advanceTimersByTimeAsync(5000)
  expect(await stalled).toEqual(await pypiSources())
  client.run.mockResolvedValueOnce(response(plan))
  expect((await pypiSources(runtime)).metadataOrder[0].key).toBe('fast')
  expect(client.run.mock.calls.map(([args]) => args[0])).toEqual([
    'version',
    'mirror',
    'mirror',
    'mirror',
  ])
})

it('不同根的并发规划互不覆盖，只有同一检查点在短时间内复用结果', async () => {
  client.run.mockImplementation(async ([command]) =>
    response(command === 'version' ? { mirrorResolve: true } : plan)
  )
  const checkpoint = new Map()
  const first = pypiSources(runtime)
  const other = pypiSources({ ...runtime, appRoot: join(runtime.appRoot, 'another') })
  await Promise.all([first, other, pypiSources(runtime, { checkpoint })])
  const resolves = () => client.run.mock.calls.filter(([args]) => args[0] === 'mirror').length
  expect(resolves()).toBe(2)
  await pypiSources(runtime, { checkpoint })
  expect(resolves()).toBe(2)
  await pypiSources(runtime, { checkpoint: new Map() })
  expect(resolves()).toBe(3)
})

it.each(['取消', '到期'])('首个调用%s不影响另一检查点的查询和缓存', async mode => {
  vi.useFakeTimers()
  const owner = new AbortController()
  const checkpoint = new Map()
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockImplementationOnce(async () => {
      await new Promise(done => setTimeout(done, 500))
      return response(plan)
    })

  const short = pypiSources(runtime, {
    signal: owner.signal,
    deadline: performance.now() + 200,
  })
  const other = pypiSources(runtime, { checkpoint })
  await vi.waitFor(() => expect(client.run).toHaveBeenCalledTimes(2))
  if (mode === '取消') owner.abort()
  else await vi.advanceTimersByTimeAsync(200)
  expect(await short).toEqual(await pypiSources())
  expect(client.stop).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(500)
  expect((await other).metadataOrder[0].key).toBe('fast')
  expect(await pypiSources(runtime, { checkpoint })).toEqual(await other)
  expect(client.run).toHaveBeenCalledTimes(2)
})

it('最后一个等待者取消才停止进程，下一次查询可以立即重新发起', async () => {
  const a = new AbortController()
  const b = new AbortController()
  client.run.mockReturnValueOnce(new Promise(() => {}))
  const first = pypiSources(runtime, { signal: a.signal })
  const second = pypiSources(runtime, { signal: b.signal })
  await vi.waitFor(() => expect(client.run).toHaveBeenCalledOnce())
  b.abort()
  await second
  expect(client.stop).not.toHaveBeenCalled()
  a.abort()
  await first
  expect(client.stop).toHaveBeenCalledOnce()
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(response(plan))
  const next = new AbortController()
  expect((await pypiSources(runtime, { signal: next.signal })).metadataOrder[0].key).toBe('fast')
  next.abort()
  expect(client.stop).toHaveBeenCalledOnce()
})

it('只按有效冷却时间提前刷新检查点，返回的源不携带内部状态', async () => {
  vi.useFakeTimers()
  const checkpoint = new Map()
  const now = Date.now()
  client.run
    .mockResolvedValueOnce(response({ mirrorResolve: true }))
    .mockResolvedValueOnce(
      response({
        ...plan,
        metadataOrder: ['pypi', 'fast'],
        sourceState: {
          pypi: { cooldownUntil: 'invalid' },
          fast: { cooldownUntil: new Date(now + 1000).toISOString() },
        },
      })
    )
    .mockResolvedValueOnce(response(plan))
  const first = await pypiSources(runtime, { checkpoint })
  expect(first.metadataOrder[1]).toEqual({ key: 'fast', simpleUrl: mirror.simpleUrl })
  vi.setSystemTime(now + 999)
  expect(await pypiSources(runtime, { checkpoint })).toEqual(first)
  vi.setSystemTime(now + 1000)
  expect((await pypiSources(runtime, { checkpoint })).metadataOrder[0].key).toBe('fast')
})
