import { statSync } from 'node:fs'
import { createRuntimeClient } from './index'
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
let capability: { file: string; supported: boolean } | undefined
let pending: { key: string; plan: Promise<Plan> } | undefined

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
  file: string
): Promise<Plan> {
  if (capability?.file === file && !capability.supported) return fallback
  // 独立客户端超时清理不能取消正在持锁、求解或监督后端的会话。
  const client = createRuntimeClient(options)
  const run = async (args: string[]) => {
    const result = await client.run(args)
    if (!result.success || result.exitCode !== 0 || result.protocolErrors.length)
      throw new Error('Runtime 发行源查询失败')
    return result.result.details
  }
  const controller = new AbortController()
  async function discover() {
    if (capability?.file !== file) {
      const version = await run(['version'])
      controller.signal.throwIfAborted()
      capability = { file, supported: version.mirrorResolve === true }
      if (!capability.supported) return fallback
    }
    return parsePlan(await run(['mirror', 'resolve', '--kind', 'package-index']))
  }
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<Plan>(resolve => {
    timer = setTimeout(() => {
      controller.abort()
      resolve(fallback)
      void client.stop(250).catch(() => {})
    }, RESOLVE_TIMEOUT_MS)
  })
  try {
    return await Promise.race([discover(), timeout])
  } finally {
    clearTimeout(timer)
  }
}

/** 能力随二进制失效。仅合并同时进行的规划，重试时重新获取 Runtime 最新冷却和排序。 */
export async function pypiSources(runtime?: PypiRuntime): Promise<Plan> {
  if (!runtime?.runtimePath) return fallback
  const { appRoot, dataRoot, runtimePath } = runtime
  try {
    const { mtimeMs, size } = statSync(runtimePath)
    const file = JSON.stringify([runtimePath, mtimeMs, size])
    const key = JSON.stringify([appRoot, dataRoot, file])
    if (pending?.key === key) return pending.plan
    const plan = resolvePlan({ appRoot, dataRoot, runtimePath }, file)
      .catch(() => fallback)
      .finally(() => {
        if (pending?.plan === plan) pending = undefined
      })
    pending = { key, plan }
    return plan
  } catch {
    return fallback
  }
}
