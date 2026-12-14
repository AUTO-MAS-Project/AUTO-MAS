import { randomUUID } from 'node:crypto'
import { session } from 'electron'
import { parse } from 'smol-toml'
import type { AppUpdateSettings } from './appUpdateTypes'

export const VERSION = /^v?\d+\.\d+\.\d+(?:-beta\.\d+)?$/
export function normalizeAppVersion(value: string): string {
  // 校验正式或 beta 应用版本号，并统一补齐 v 前缀用于发行资源定位。
  if (!VERSION.test(value)) throw new Error('无效的应用版本号')
  return value.startsWith('v') ? value : `v${value}`
}

export const projectVersion = (version: string) =>
  normalizeAppVersion(version)
    .slice(1)
    .replace(/-beta\.(\d+)$/, 'b$1')
export const archiveName = (version: string) => `AUTO-MAS-Setup-${version}-x64.zip`

async function releaseSession(settings: Pick<AppUpdateSettings['settings'], 'ProxyAddress'>) {
  const network = session.fromPartition(`app-update:${randomUUID()}`)
  if (settings.ProxyAddress) await network.setProxy({ proxyRules: settings.ProxyAddress })
  return network
}

export async function queryRelease(
  input: AppUpdateSettings,
  purpose: 'check' | 'download'
): Promise<Record<string, unknown>> {
  // 按当前更新来源、渠道和凭据查询发行服务，校验响应并返回发行数据。
  const url = new URL('https://mirrorchyan.com/api/resources/AUTO_MAS/latest')
  const settings = input.settings
  for (const [key, value] of Object.entries({
    user_agent: 'AutoMasGui',
    os: 'win',
    arch: 'x64',
    current_version: input.currentVersion,
    channel: settings.Channel ?? 'stable',
  }))
    url.searchParams.set(key, value)
  if (purpose === 'download' && settings.Source === 'MirrorChyan' && settings.MirrorChyanCDK) {
    url.searchParams.set('cdk', settings.MirrorChyanCDK)
  }
  const network = await releaseSession(settings)
  const response = await network.fetch(url.toString(), { signal: AbortSignal.timeout(15_000) })
  const payload = (await response.json()) as {
    code?: unknown
    data?: Record<string, unknown>
    msg?: unknown
  }
  if (!response.ok || payload.code !== 0 || !payload.data)
    throw new Error(`查询应用发行版本失败 (${response.status}, ${String(payload.code)})`)
  return payload.data
}

export async function releaseIdentity(
  version: string,
  settings: AppUpdateSettings['settings'],
  signal: AbortSignal
) {
  const net = await releaseSession(settings)
  const get = async (path: string) => {
    const res = await net.fetch('https://api.github.com/repos/AUTO-MAS-Project/AUTO-MAS/' + path, {
      signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]),
    })
    if (!res.ok) throw new Error(`未取得目标发行信息 (${res.status})`)
    return res.json()
  }
  const [commit, release] = await Promise.all([
    get('commits/' + version),
    get('releases/tags/' + version),
  ])
  const name = archiveName(version)
  const asset = release.assets?.find((item: { name: string }) => item.name === name)
  if (
    release.tag_name !== version ||
    !/^[a-f0-9]{40}$/.test(commit.sha) ||
    !/^sha256:[a-f0-9]{64}$/.test(asset?.digest)
  )
    throw new Error('发行提交或安装包摘要不完整，请重新检查更新')
  return { targetSourceCommit: commit.sha as string, archiveSha256: asset.digest as string }
}

export async function readUpdateTargetDependencies(
  revision: string,
  expectedAppVersion: string,
  settings: { ProxyAddress?: string | null; Source?: string | null },
  signal?: AbortSignal,
  includeRelease = false
) {
  if (!/^[a-f0-9]{40}$/i.test(revision)) revision = normalizeAppVersion(revision)
  const network = await releaseSession(settings)
  const sources = [
    `https://cnb.cool/AUTO-MAS-Project/AUTO-MAS/-/git/raw/${revision}/`,
    `https://raw.githubusercontent.com/AUTO-MAS-Project/AUTO-MAS/${revision}/`,
  ]
  if (settings.Source === 'GitHub') sources.reverse()
  let lastError: unknown
  for (const url of sources) {
    try {
      signal?.throwIfAborted()
      const timeout = AbortSignal.timeout(20_000)
      const files = ['pyproject.toml', 'uv.lock', '.python-version']
      if (includeRelease)
        files.push('plugins/auto_mas_core/pyproject.toml', 'res/version-plugins.json')
      const responses = await Promise.all(
        files.map(file =>
          network.fetch(`${url}${file}`, {
            signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
          })
        )
      )
      for (const response of responses)
        if (!response.ok) throw new Error(`读取目标版本依赖失败 (${response.status})`)
      const [projectText, lockfile, pythonText, core, catalog] = await Promise.all(
        responses.map(response => response.text())
      )
      const document = parse(projectText)
      const project = document.project as { dependencies?: unknown; version?: unknown } | undefined
      if (
        !project ||
        project.version !== expectedAppVersion ||
        !Array.isArray(project.dependencies) ||
        !project.dependencies.length ||
        !project.dependencies.every(
          item =>
            /* 校验目标项目依赖列表的每个条目都是可交给后端解析的字符串。 */ typeof item ===
            'string'
        )
      )
        throw new Error('目标版本依赖声明无效')
      const python_version = pythonText.trim()
      if (!/^\d+\.\d+\.\d+$/.test(python_version)) throw new Error('目标 Python 版本声明无效')
      parse(lockfile)
      signal?.throwIfAborted()
      return {
        project: projectText,
        lockfile,
        python_version,
        ...(includeRelease ? { core, catalog } : {}),
      }
    } catch (error) {
      signal?.throwIfAborted()
      lastError = error
    }
  }
  signal?.throwIfAborted()
  throw lastError ?? new Error('无法读取目标版本依赖')
}
