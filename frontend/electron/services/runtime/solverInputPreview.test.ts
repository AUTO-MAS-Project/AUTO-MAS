import { afterEach, expect, it, vi } from 'vite-plus/test'
import { readReleaseMetadata } from './solverInputPreview'
import * as preview from './startupPreview'

const exec = vi.hoisted(() => vi.fn())
vi.mock('node:child_process', () => ({ execFile: exec }))
vi.mock('electron', () => ({
  app: undefined,
  net: { fetch: (...args: Parameters<typeof fetch>) => globalThis.fetch(...args) },
}))
vi.mock('../logger', () => ({ getLogger: () => ({}) }))
const source = {
  kind: 'offline' as const,
  runtimePath: null,
  appRoot: 'app',
  repoRoot: 'repo',
  dataRoot: 'data',
  retained: [
    {
      pluginName: 'test',
      packageName: 'installed',
      version: '1.0',
      requiresDist: [],
      enabled: false,
    },
  ],
}
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function revoked(url: string, versions = ['1.0', '2.0']) {
  const name = url.replace(/\/$/, '').split('/').at(-1)!
  const dist = name.replace(/-/g, '_')
  const links = versions
    .map(v => `<a href="${dist}-${v}-py3-none-any.whl" data-yanked="revoked">${dist}-${v}.whl</a>`)
    .join('\n')
  return new Response(`<!DOCTYPE html><html><body>${links}</body></html>`, {
    status: 200,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  })
}

it.each([{ pins: [] }, { pins: [{ packageName: 'chosen', version: '2.0' }] }])(
  '启动撤包查询覆盖停用的已装插件和锁定版本，不运行后端',
  async ({ pins }) => {
    const fetch = vi.fn(async (url: string) => revoked(url))
    vi.stubGlobal('fetch', fetch)
    const state = { excludedVersions: { old: ['0.9'] } }
    await expect(
      readReleaseMetadata(
        source,
        state,
        { checkYanks: true, requestedInstalls: pins, pinsOnly: false },
        new AbortController().signal
      )
    ).resolves.toBeUndefined()
    expect(state).toMatchObject({
      yanksStatus: 'yanked',
      excludedVersions: {
        installed: ['1.0'],
        old: ['0.9'],
        ...(pins.length ? { chosen: ['2.0'] } : {}),
      },
    })
    expect(fetch).toHaveBeenCalledTimes(1 + pins.length)
    expect(exec).not.toHaveBeenCalled()
  }
)

it('部分撤包查询失败时保留已确认的排除项并返回 YANK_QUERY_INCOMPLETE', async () => {
  vi.stubGlobal('fetch', async (url: string) =>
    url.includes('/simple/plugin-x/') ? new Response('secret', { status: 503 }) : revoked(url)
  )
  const state = { excludedVersions: { installed: ['0.9'] } }
  const options = {
    checkYanks: true,
    requestedInstalls: [{ packageName: 'plugin-x', version: '2.0' }],
    retry: { confirmed: new Map<string, 'ok' | 'yanked'>() },
  }
  const signal = new AbortController().signal
  const error = await readReleaseMetadata(source, state, options, signal)
  expect(error).toMatchObject({
    code: 'YANK_QUERY_INCOMPLETE',
    queryIncomplete: true,
    retryable: true,
    message: expect.stringMatching(/撤包.*plugin-x.*503/),
    queryIssues: [
      { packageName: 'plugin-x', version: '2.0', reason: 'http_error', httpStatus: 503 },
    ],
  })
  expect(error?.message).not.toContain('secret')
  expect(state).toMatchObject({
    excludedVersions: { installed: ['0.9', '1.0'] },
    yanksStatus: 'incomplete',
  })
  const recovered = vi.fn(
    async () => new Response('<a href="plugin_x-2.0-py3-none-any.whl">whl</a>')
  )
  vi.stubGlobal('fetch', recovered)
  expect(await readReleaseMetadata(source, state, options, signal)).toBeUndefined()
  expect(recovered).toHaveBeenCalledTimes(1)
  expect(state).toMatchObject({
    yanksChecked: true,
    yanksStatus: 'yanked',
    excludedVersions: { installed: ['0.9', '1.0'] },
  })
})

it.each(['pypi.org', 'mirrors.huaweicloud.com'])(
  '同一版本的暂时失败来自 %s 时，其他镜像缺版本不应盖掉重试依据',
  async host => {
    vi.stubGlobal('fetch', async (url: string) => {
      if (new URL(url).hostname === host) return new Response(null, { status: 503 })
      if (url.includes('aliyun')) return revoked(url, ['0.9'])
      return new Response(null, { status: 404 })
    })
    const error = await readReleaseMetadata(
      source,
      { excludedVersions: {} },
      { checkYanks: true },
      new AbortController().signal
    )
    expect(error?.queryIssues).toEqual([
      { packageName: 'installed', version: '1.0', reason: 'http_error', httpStatus: 503 },
    ])
  }
)

it('撤包超时、断网、404 与无效响应均返回未查清', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.includes('/simple/pkg-timeout/')) throw new DOMException('secret', 'TimeoutError')
      if (url.includes('/simple/pkg-offline/')) throw new TypeError('secret')
      if (url.includes('/simple/pkg-missing/')) return new Response(null, { status: 404 })
      return new Response('secret')
    })
  )
  const requestedInstalls = [
    { packageName: 'pkg-timeout', version: '1.0.0b4' },
    { packageName: 'pkg-offline', version: '2' },
    { packageName: 'pkg-missing', version: '3' },
    { packageName: 'pkg-invalid', version: '4' },
  ]
  const state = { excludedVersions: {} }
  const error = await readReleaseMetadata(
    source,
    state,
    { checkYanks: true, pinsOnly: true, requestedInstalls },
    new AbortController().signal
  )
  expect(error?.code).toBe('YANK_QUERY_INCOMPLETE')
  expect(error?.queryIssues?.map(issue => issue.reason)).toEqual([
    'timeout',
    'connection_error',
    'not_found',
    'invalid_response',
  ])
  expect(JSON.stringify(error)).not.toContain('secret')
  expect(state).toMatchObject({
    excludedVersions: {},
    yanksStatus: 'incomplete',
  })
})

it('发行预检一次并发查询，清单失败仍保留已知撤包', async () => {
  vi.stubGlobal('fetch', async (url: string) =>
    url.includes('/simple/') ? revoked(url) : Response.json({})
  )
  const state = { excludedVersions: {} }
  const error = await readReleaseMetadata(
    source,
    state,
    { checkYanks: true, catalogTarget: { appVersion: 'v9.0.0' } },
    new AbortController().signal
  )
  expect(error?.code).toBe('RELEASE_CATALOG_UNAVAILABLE')
  expect(error?.queryIssues).toEqual([{ reason: 'invalid_manifest' }])
  expect(exec).not.toHaveBeenCalled()
  expect(state.excludedVersions).toEqual({ installed: ['1.0'] })
})

it('运行中按业务快照和新锁的不同版本合并为单次包查询，不另起后端', async () => {
  exec.mockClear()
  try {
    const fetch = vi.fn(async (url: string) => revoked(url, ['1.0', '2.0']))
    vi.stubGlobal('fetch', fetch)
    const state = { excludedVersions: {} }
    const onlinePlugins = [{ packageName: 'auto_mas_test', version: '1.0' }]
    const error = await readReleaseMetadata(
      { ...source, onlinePlugins },
      state,
      {
        checkYanks: true,
        requestedInstalls: [{ packageName: 'auto-mas-test', version: '2.0' }],
      },
      new AbortController().signal
    )
    expect(error).toBeUndefined()
    expect(exec).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(state).toMatchObject({
      yanksStatus: 'yanked',
      excludedVersions: { 'auto-mas-test': expect.arrayContaining(['1.0', '2.0']) },
    })
  } finally {
    vi.unstubAllGlobals()
  }
})

it.each(['EBUSY', 'EAGAIN'])(
  '受管重试向上透传本地 %s，同时失败时保留清单与登记错误',
  async code => {
    const local = Object.assign(new Error('busy'), { code })
    vi.spyOn(preview, 'readLocalPackages').mockRejectedValue(local)
    const options = { checkYanks: true, retry: { confirmed: new Map<string, 'ok' | 'yanked'>() } }
    const signal = new AbortController().signal
    await expect(
      readReleaseMetadata(source, { excludedVersions: {} }, options, signal)
    ).rejects.toBe(local)
    vi.stubGlobal('fetch', async () => new Response(null, { status: 503 }))
    const failure = await readReleaseMetadata(
      source,
      { excludedVersions: {} },
      { ...options, catalogTarget: { appVersion: 'v9.0.0' } },
      signal
    )
    expect(failure).toMatchObject({
      code: 'RELEASE_CATALOG_UNAVAILABLE',
      queryIssues: [{ reason: 'http_error', httpStatus: 503 }, { reason: 'invalid_registry' }],
    })
  }
)
