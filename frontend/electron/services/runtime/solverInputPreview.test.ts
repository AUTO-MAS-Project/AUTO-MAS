import { afterEach, expect, it, vi } from 'vite-plus/test'
import { readReleaseMetadata } from './solverInputPreview'

const exec = vi.hoisted(() => vi.fn())
vi.mock('node:child_process', () => ({ execFile: exec }))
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

function revoked(url: string) {
  const [, name, version] = url.split('/').slice(-4)
  return Response.json({ info: { name, version }, urls: [{ yanked: true }] })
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

it('部分撤包失败保留已确认的排除项和受影响包名，隐藏地址与原始错误', async () => {
  vi.stubGlobal('fetch', async (url: string) =>
    url.includes('plugin-x') ? new Response('secret', { status: 503 }) : revoked(url)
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

it('撤包超时、无法连接和无效响应分别标识版本，不传递原始异常', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockRejectedValueOnce(new DOMException('secret', 'TimeoutError'))
      .mockRejectedValueOnce(new TypeError('secret'))
      .mockResolvedValueOnce(new Response('secret'))
      .mockResolvedValueOnce(
        Response.json({ info: { name: 'other', version: '4' }, urls: [{ yanked: true }] })
      )
  )
  const requestedInstalls = ['1.0.0b4', '2', '3', '4'].map(version => ({
    packageName: 'plugin-x',
    version,
  }))
  const error = await readReleaseMetadata(
    source,
    { excludedVersions: {} },
    { checkYanks: true, pinsOnly: true, requestedInstalls },
    new AbortController().signal
  )
  expect(error?.queryIssues).toEqual(
    requestedInstalls.map((pin, i) => ({
      ...pin,
      reason: ['timeout', 'connection_error', 'invalid_response', 'invalid_response'][i],
    }))
  )
  expect(JSON.stringify(error)).not.toContain('secret')
})

it('发行预检一次并发查询，清单失败仍保留已知撤包', async () => {
  vi.stubGlobal('fetch', async (url: string) =>
    url.includes('pypi.org') ? revoked(url) : Response.json({})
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

it('运行中按业务快照和新锁的不同版本同时查撤包，不另起后端', async () => {
  exec.mockClear()
  try {
    const fetch = vi.fn(async (url: string) =>
      Response.json({
        info: { name: 'auto-mas-test', version: url.split('/').at(-2) },
        urls: [{ yanked: true }],
      })
    )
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
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(state).toMatchObject({
      yanksStatus: 'yanked',
      excludedVersions: { 'auto-mas-test': expect.arrayContaining(['1.0', '2.0']) },
    })
  } finally {
    vi.unstubAllGlobals()
  }
})
