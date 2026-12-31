import type { RuntimeLaunchConfig } from './launchConfig'
import { createRuntimeClient } from './runtimeClientFactory'

export type PypiRuntime = Pick<RuntimeLaunchConfig, 'appRoot' | 'dataRoot' | 'runtimePath'>
export type PackageIndex = { key: string; simpleUrl: string; cooldownUntil?: number }
type Plan = { metadataOrder: readonly PackageIndex[]; artifactOrder: readonly PackageIndex[] }

const official = { key: 'pypi', simpleUrl: 'https://pypi.org/simple/' }
const fallback: Plan = { metadataOrder: [official], artifactOrder: [official] }
const offline: Plan = { metadataOrder: [], artifactOrder: [] }
const CACHE_MS = 120_000
const RESOLVE_TIMEOUT_MS = 2_000
let cache: { key: string; expires: number; plan: Promise<Plan> } | undefined

function parsePlan(details: Record<string, unknown>): Plan {
  if (details.offline === true) return offline
  const { sources, metadataOrder, artifactOrder, sourceState } = details
  const unavailable = details.mirrorOnly === true ? offline : fallback
  if (details.kind !== 'package-index' || !Array.isArray(sources)) return unavailable
  const directory = new Map<string, PackageIndex>()
  for (const entry of sources) {
    if (typeof entry?.key !== 'string' || typeof entry.simpleUrl !== 'string') continue
    const { key, simpleUrl } = entry
    if (details.mirrorOnly === true && (key === 'pypi' || entry.official)) continue
    if (!URL.canParse(simpleUrl)) continue
    const url = new URL(simpleUrl)
    if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash)
      continue
    if (!url.pathname.endsWith('/')) url.pathname += '/'
    const state =
      sourceState && typeof sourceState === 'object' && Object.hasOwn(sourceState, key)
        ? Reflect.get(sourceState, key)
        : undefined
    const cooldownUntil = state?.cooldownUntil ? Date.parse(state.cooldownUntil) : undefined
    directory.set(key, { key, simpleUrl: url.href, cooldownUntil })
  }
  const ordered = (keys: unknown) =>
    Array.isArray(keys) ? [...new Set(keys)].flatMap(key => directory.get(key) ?? []) : []
  const metadata = ordered(metadataOrder)
  return metadata.length
    ? { metadataOrder: metadata, artifactOrder: ordered(artifactOrder) }
    : unavailable
}

async function resolvePlan(appRoot: string, dataRoot: string, runtimePath: string): Promise<Plan> {
  // 使用独立客户端，超时清理不能取消正在持锁、求解或监督后端的会话。
  const client = createRuntimeClient({ appRoot, dataRoot, runtimePath })
  const run = async (args: string[]) => {
    const result = await client.run(args)
    if (!result.success || result.exitCode !== 0 || result.protocolErrors.length)
      throw new Error('Runtime 发行源查询失败')
    return result.result.details
  }
  async function discover() {
    if ((await run(['version'])).mirrorResolve !== true) return fallback
    return parsePlan(await run(['mirror', 'resolve', '--kind', 'package-index']))
  }
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error('Runtime 发行源查询超时'))
      void client.stop(250).catch(() => {})
    }, RESOLVE_TIMEOUT_MS)
  })
  try {
    return await Promise.race([discover(), timeout])
  } finally {
    clearTimeout(timer)
  }
}

/** 只缓存当次 Runtime 根的规划，不记录撤包查询结果或上次成功源。 */
export async function pypiSources(runtime?: PypiRuntime): Promise<Plan> {
  if (!runtime?.runtimePath) return fallback
  const { appRoot, dataRoot, runtimePath } = runtime
  const key = JSON.stringify([appRoot, dataRoot, runtimePath])
  if (cache?.key === key && cache.expires > Date.now()) return cache.plan
  const plan = resolvePlan(appRoot, dataRoot, runtimePath).catch(() => {
    // 冷启动超时或临时不可用时只影响当次查询，重试应能立刻恢复镜像。
    if (cache?.plan === plan) cache = undefined
    return fallback
  })
  cache = { key, expires: Date.now() + CACHE_MS, plan }
  return plan
}
