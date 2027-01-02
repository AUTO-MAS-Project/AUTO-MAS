import { stat } from 'node:fs/promises'
import { createRuntimeClient } from './runtimeClientFactory'
import type { RuntimeLaunchConfig } from './launchConfig'

export type PypiRuntime = Pick<RuntimeLaunchConfig, 'appRoot' | 'dataRoot' | 'runtimePath'>
export type PackageIndex = { key: string; simpleUrl: string }
type Plan = { metadataOrder: readonly PackageIndex[] }

// 仅兼容旧版或暂不可用的 Runtime，与 package_indexes.py 的只读目录保持一致。
const fallback: Plan = {
  metadataOrder: [
    { key: 'pypi', simpleUrl: 'https://pypi.org/simple/' },
    { key: 'aliyun', simpleUrl: 'https://mirrors.aliyun.com/pypi/simple/' },
    { key: 'tsinghua', simpleUrl: 'https://pypi.tuna.tsinghua.edu.cn/simple/' },
    { key: 'tencent', simpleUrl: 'https://mirrors.cloud.tencent.com/pypi/simple/' },
    { key: 'ustc', simpleUrl: 'https://pypi.mirrors.ustc.edu.cn/simple/' },
    { key: 'huawei', simpleUrl: 'https://mirrors.huaweicloud.com/repository/pypi/simple/' },
  ],
}
const RESOLVE_TIMEOUT_MS = 5_000
const PLAN_CACHE_MS = 5_000
let capability: { file: string; supported: boolean } | undefined
type CachedPlan = { key: string; expires: number; plan: Plan }
type RuntimeOptions = PypiRuntime & { runtimePath: string }
const pending = new Map<string, ReturnType<typeof startQuery>>()
// 仅同一启动检查点的短间隔重试复用规划。换入、回退或再次手动操作会使用新的检查点。
const recent = new WeakMap<object, CachedPlan>()

function parsePlan(details: Record<string, unknown>, key: string): CachedPlan | undefined {
  const { sources, metadataOrder, sourceState } = details
  if (details.kind !== 'package-index' || !Array.isArray(metadataOrder)) return
  const now = Date.now()
  let expires = now + PLAN_CACHE_MS
  // 显式空顺序是有效的无源规划，不能自行补回联网地址。
  if (!metadataOrder.length) return { key, expires, plan: { metadataOrder: [] } }
  if (!Array.isArray(sources)) return
  const directory = new Map<string, PackageIndex>()
  for (const entry of sources) {
    if (typeof entry?.key !== 'string' || typeof entry.simpleUrl !== 'string') continue
    if (!URL.canParse(entry.simpleUrl)) continue
    const url = new URL(entry.simpleUrl)
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash)
      continue
    if (!url.pathname.endsWith('/')) url.pathname += '/'
    directory.set(entry.key, { key: entry.key, simpleUrl: url.href })
  }
  const order = [...new Set(metadataOrder)].flatMap(id => directory.get(id) ?? [])
  if (!order.length) return
  // 冷却只影响缓存有效期，到期后交回 Runtime 重排。
  if (sourceState && typeof sourceState === 'object') {
    for (const source of order) {
      if (!Object.hasOwn(sourceState, source.key)) continue
      const until = Reflect.get(sourceState, source.key)?.cooldownUntil
      const time = typeof until === 'string' ? Date.parse(until) : NaN
      if (Number.isFinite(time) && time > now) expires = Math.min(expires, time)
    }
  }
  return { key, expires, plan: { metadataOrder: order } }
}

async function resolvePlan(
  options: RuntimeOptions,
  file: string,
  key: string,
  signal: AbortSignal
) {
  if (capability?.file === file && !capability.supported) return
  // 独立客户端超时清理不能取消正在持锁、求解或监督后端的会话。
  const client = createRuntimeClient(options)
  const run = async (args: string[]) => {
    const result = await client.run(args)
    signal.throwIfAborted()
    if (!result.success || result.exitCode !== 0 || result.protocolErrors.length)
      throw new Error('Runtime 发行源查询失败')
    return result.result.details
  }
  const stop = () => void client.stop(250).catch(() => {})
  signal.addEventListener('abort', stop, { once: true })
  try {
    if (capability?.file !== file) {
      const version = await run(['version'])
      signal.throwIfAborted()
      capability = { file, supported: version.mirrorResolve === true }
      if (!capability.supported) return
    }
    return parsePlan(await run(['mirror', 'resolve', '--kind', 'package-index']), key)
  } finally {
    signal.removeEventListener('abort', stop)
  }
}

// 共享文件检查和在途的 Runtime 请求。各检查点独立读写缓存，不继承先到者的期限或取消信号。
function startQuery(options: RuntimeOptions) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), RESOLVE_TIMEOUT_MS)
  const info = stat(options.runtimePath)
  let request: Promise<CachedPlan | undefined> | undefined
  return {
    waiters: 0,
    signal: controller.signal,
    async read(checkpoint?: object) {
      const { mtimeMs, size } = await info
      controller.signal.throwIfAborted()
      const file = JSON.stringify([options.runtimePath, mtimeMs, size])
      const key = JSON.stringify([options.appRoot, options.dataRoot, file])
      const cached = checkpoint && recent.get(checkpoint)
      if (cached?.key === key && cached.expires > Date.now()) return cached
      request ??= resolvePlan(options, file, key, controller.signal)
      return request
    },
    close() {
      clearTimeout(timer)
      controller.abort()
    },
  }
}

export async function pypiSources(
  runtime?: PypiRuntime,
  {
    deadline = Infinity,
    checkpoint,
    signal,
  }: {
    deadline?: number
    checkpoint?: object
    signal?: AbortSignal
  } = {}
): Promise<Plan> {
  const budget = Math.floor(deadline - performance.now())
  if (!runtime?.runtimePath || budget <= 0 || signal?.aborted) return fallback
  const { appRoot, dataRoot, runtimePath } = runtime
  const key = JSON.stringify([appRoot, dataRoot, runtimePath])
  const query = pending.get(key) ?? startQuery({ appRoot, dataRoot, runtimePath })
  pending.set(key, query)
  query.waiters++
  const stop = signal ? AbortSignal.any([signal, query.signal]) : query.signal
  let cancel!: () => void
  const cancelled = new Promise<undefined>(resolve => {
    cancel = () => resolve(undefined)
  })
  stop.addEventListener('abort', cancel, { once: true })
  const timer = budget < RESOLVE_TIMEOUT_MS ? setTimeout(cancel, budget) : undefined
  try {
    const result = await Promise.race([query.read(checkpoint), cancelled])
    if (!result || stop.aborted) return fallback
    if (checkpoint) recent.set(checkpoint, result)
    return result.plan
  } catch {
    return fallback
  } finally {
    clearTimeout(timer)
    stop.removeEventListener('abort', cancel)
    if (--query.waiters === 0) {
      pending.delete(key)
      query.close()
    }
  }
}
