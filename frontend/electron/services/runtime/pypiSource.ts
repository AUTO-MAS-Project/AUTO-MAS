import { stat } from 'node:fs/promises'
import { createRuntimeClient } from './runtimeClientFactory'
import type { RuntimeLaunchConfig } from './launchConfig'

export type PypiRuntime = Pick<RuntimeLaunchConfig, 'appRoot' | 'dataRoot' | 'runtimePath'>
export type PackageIndex = { key: string; simpleUrl: string; cooldownUntil?: number }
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
const pending = new Map<string, Promise<Plan>>()
// 仅同一启动检查点的短间隔重试复用规划。换入、回退或再次手动操作会使用新的检查点。
const recent = new WeakMap<object, { key: string; expires: number; plan: Plan }>()

function parsePlan(details: Record<string, unknown>): Plan {
  const { sources, metadataOrder, sourceState } = details
  if (details.kind !== 'package-index' || !Array.isArray(metadataOrder)) return fallback
  // 显式空顺序是有效的无源规划，不能自行补回联网地址。
  if (!metadataOrder.length) return { metadataOrder: [] }
  if (!Array.isArray(sources)) return fallback
  const directory = new Map<string, PackageIndex>()
  for (const entry of sources) {
    if (typeof entry?.key !== 'string' || typeof entry.simpleUrl !== 'string') continue
    const { key, simpleUrl } = entry
    if (!URL.canParse(simpleUrl)) continue
    const url = new URL(simpleUrl)
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash)
      continue
    if (!url.pathname.endsWith('/')) url.pathname += '/'
    const state =
      sourceState && typeof sourceState === 'object' && Object.hasOwn(sourceState, key)
        ? Reflect.get(sourceState, key)
        : undefined
    const until = typeof state?.cooldownUntil === 'string' ? Date.parse(state.cooldownUntil) : NaN
    directory.set(key, {
      key,
      simpleUrl: url.href,
      cooldownUntil: Number.isFinite(until) ? until : undefined,
    })
  }
  const order = [...new Set(metadataOrder)].flatMap(key => directory.get(key) ?? [])
  return order.length ? { metadataOrder: order } : fallback
}

async function resolvePlan(
  options: PypiRuntime & { runtimePath: string },
  signal: AbortSignal,
  checkpoint?: object
): Promise<Plan> {
  const { runtimePath, appRoot, dataRoot } = options
  const { mtimeMs, size } = await stat(runtimePath)
  signal.throwIfAborted()
  const file = JSON.stringify([runtimePath, mtimeMs, size])
  if (capability?.file === file && !capability.supported) return fallback
  const key = JSON.stringify([appRoot, dataRoot, file])
  const cached = checkpoint && recent.get(checkpoint)
  if (cached?.key === key && cached.expires > Date.now()) return cached.plan

  // 独立客户端超时清理不能取消正在持锁、求解或监督后端的会话。
  const client = createRuntimeClient(options)
  const run = async (args: string[]) => {
    const result = await client.run(args)
    signal.throwIfAborted()
    if (!result.success || result.exitCode !== 0 || result.protocolErrors.length)
      throw new Error('Runtime 发行源查询失败')
    return result.result.details
  }
  signal.addEventListener('abort', () => void client.stop(250).catch(() => {}), { once: true })
  if (capability?.file !== file) {
    const version = await run(['version'])
    capability = { file, supported: version.mirrorResolve === true }
    if (!capability.supported) return fallback
  }
  const plan = parsePlan(await run(['mirror', 'resolve', '--kind', 'package-index']))
  if (checkpoint && plan !== fallback) {
    // 冷却到期后交回 Runtime 重排，不在桌面端维护第二套排序规则。
    const now = Date.now()
    let expires = now + PLAN_CACHE_MS
    for (const { cooldownUntil } of plan.metadataOrder)
      if (cooldownUntil && cooldownUntil > now) expires = Math.min(expires, cooldownUntil)
    recent.set(checkpoint, { key, expires, plan })
  }
  return plan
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
  const budget = Math.min(RESOLVE_TIMEOUT_MS, Math.floor(deadline - performance.now()))
  if (!runtime?.runtimePath || budget <= 0 || signal?.aborted) return fallback
  const { appRoot, dataRoot, runtimePath } = runtime
  const key = JSON.stringify([appRoot, dataRoot, runtimePath])
  const controller = new AbortController()
  const stop = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal
  const timer = setTimeout(() => controller.abort(), budget)
  const cancelled = new Promise<Plan>(resolve => {
    stop.addEventListener('abort', () => resolve(fallback), { once: true })
  })
  // 同一根目录的并发查询只启动一组进程，后加入的调用仍受自己的剩余窗口限制。
  const shared = pending.get(key)
  try {
    if (shared) return await Promise.race([shared, cancelled])
    const plan = resolvePlan({ appRoot, dataRoot, runtimePath }, stop, checkpoint).catch(
      () => fallback
    )
    const bounded = Promise.race([plan, cancelled])
    pending.set(key, bounded)
    return await bounded
  } finally {
    clearTimeout(timer)
    if (!shared) pending.delete(key)
  }
}
