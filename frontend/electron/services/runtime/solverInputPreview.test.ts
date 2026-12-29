import { afterEach, expect, it, vi } from 'vite-plus/test'
import { readReleaseMetadata, type ReleaseMetadata } from './solverInputPreview'

const exec = vi.hoisted(() => vi.fn())
vi.mock('node:child_process', () => ({ execFile: exec }))
vi.mock('electron', () => ({
  app: undefined,
  net: { fetch: (...args: Parameters<typeof fetch>) => globalThis.fetch(...args) },
}))
vi.mock('../logger', () => ({ getLogger: () => ({}) }))
const source = {
  kind: 'offline' as const,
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
afterEach(() => vi.unstubAllGlobals())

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
  const error = await readReleaseMetadata(
    source,
    state,
    { checkYanks: true, requestedInstalls: [{ packageName: 'plugin-x', version: '2.0' }] },
    new AbortController().signal
  )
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
})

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

it.each([404, 503])('登录自启第一源明确 HTTP %s，随后断网，不重试整轮', async status => {
  let count = 0
  const fetch = vi.fn(async () => {
    if (++count === 1) return new Response(null, { status })
    throw new TypeError('offline')
  })
  vi.stubGlobal('fetch', fetch)
  const onYankRetry = vi.fn()
  const signal = new AbortController().signal
  const error = await readReleaseMetadata(
    { ...source, onlinePlugins: [{ packageName: 'installed', version: '1.0' }] },
    { excludedVersions: {} },
    { checkYanks: true, onYankRetry },
    signal
  )
  expect(error?.code).toBe('YANK_QUERY_INCOMPLETE')
  expect(onYankRetry).not.toHaveBeenCalled()
  expect(fetch).toHaveBeenCalledTimes(6)
})

it.each(['ok', 'yanked', 'offline'] as const)(
  '整轮传输失败只重查一次，最终状态仍为 %s',
  async final => {
    let retrying = false
    const fetch = vi.fn(async (url: string) => {
      if (!retrying || final === 'offline') throw new TypeError('offline')
      return final === 'yanked'
        ? revoked(url, ['1.0'])
        : new Response('<a href="installed-1.0.tar.gz">source</a>')
    })
    vi.stubGlobal('fetch', fetch)
    const state: ReleaseMetadata = { excludedVersions: { previous: ['1.0'] } }
    const onYankRetry = vi.fn(() => {
      expect(state.yanksChecked).toBeUndefined()
      retrying = true
    })
    const error = await readReleaseMetadata(
      { ...source, onlinePlugins: [{ packageName: 'installed', version: '1.0' }] },
      state,
      { checkYanks: true, onYankRetry },
      new AbortController().signal
    )
    expect(onYankRetry).toHaveBeenCalledOnce()
    expect(fetch).toHaveBeenCalledTimes(final === 'offline' ? 12 : 7)
    expect(state.excludedVersions.previous).toEqual(['1.0'])
    if (final === 'offline') {
      expect(error?.code).toBe('YANK_QUERY_INCOMPLETE')
      expect(state.yanksChecked).toBeUndefined()
      expect(state.yanksStatus).toBe('incomplete')
    } else {
      expect(error).toBeUndefined()
      expect(state.yanksChecked).toBe(true)
      expect(state.yanksStatus).toBe(final)
      expect(state.excludedVersions.installed).toEqual(final === 'yanked' ? ['1.0'] : undefined)
    }
  },
  8_000
)

it('登录自启等待期间取消，不能再发请求或放行', async () => {
  const fetch = vi.fn(async () => {
    throw new TypeError('offline')
  })
  vi.stubGlobal('fetch', fetch)
  const controller = new AbortController()
  const onYankRetry = vi.fn(() => controller.abort())
  const state = { excludedVersions: {} }
  await expect(
    readReleaseMetadata(
      { ...source, onlinePlugins: [{ packageName: 'installed', version: '1.0' }] },
      state,
      { checkYanks: true, onYankRetry },
      controller.signal
    )
  ).rejects.toThrow()
  expect(onYankRetry).toHaveBeenCalledOnce()
  expect(fetch).toHaveBeenCalledTimes(6)
  expect(state).toEqual({ excludedVersions: {} })
})

it('已有有效撤回结果加剩余连接失败，不开启整轮重试', async () => {
  const fetch = vi.fn(async (url: string) => {
    if (url.endsWith('/installed/')) return revoked(url, ['1.0'])
    throw new TypeError('offline')
  })
  vi.stubGlobal('fetch', fetch)
  const state = { excludedVersions: {} }
  const onYankRetry = vi.fn()
  const error = await readReleaseMetadata(
    {
      ...source,
      onlinePlugins: [
        { packageName: 'installed', version: '1.0' },
        { packageName: 'unreachable', version: '2.0' },
      ],
    },
    state,
    { checkYanks: true, onYankRetry },
    new AbortController().signal
  )
  expect(error?.code).toBe('YANK_QUERY_INCOMPLETE')
  expect(onYankRetry).not.toHaveBeenCalled()
  expect(fetch).toHaveBeenCalledTimes(7)
  expect(state).toMatchObject({
    yanksStatus: 'incomplete',
    excludedVersions: { installed: ['1.0'] },
  })
})

it('普通手动查询没有额外重试', async () => {
  const fetch = vi.fn(async () => {
    throw new TypeError('offline')
  })
  vi.stubGlobal('fetch', fetch)
  const error = await readReleaseMetadata(
    { ...source, onlinePlugins: [{ packageName: 'installed', version: '1.0' }] },
    { excludedVersions: {} },
    { checkYanks: true },
    new AbortController().signal
  )
  expect(error?.code).toBe('YANK_QUERY_INCOMPLETE')
  expect(fetch).toHaveBeenCalledTimes(6)
})
