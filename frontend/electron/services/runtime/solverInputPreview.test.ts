import { expect, it, vi } from 'vite-plus/test'
import { readReleaseMetadata } from './solverInputPreview'

const exec = vi.hoisted(() => vi.fn())
vi.mock('node:child_process', () => ({ execFile: exec }))
vi.mock('../backendConfig', () => ({ readBackendDocument: () => ({}) }))
vi.mock('../logger', () => ({ getLogger: () => ({}) }))
vi.mock('./runtimeEnv', () => ({ buildRuntimeEnv: () => ({}) }))
const source = { kind: 'offline' as const, python: 'python', repoRoot: 'repo', dataRoot: 'data' }
const response = (payload: unknown) =>
  exec.mockImplementationOnce((_exe, _argv, _options, reply) =>
    reply({ code: 1 }, JSON.stringify(payload))
  )

it.each([{ pins: [] }, { pins: [{ packageName: 'chosen', version: '2.0' }] }])(
  '一次 T15 进程同时查询现役注册表和锁定版本，空锁仍核查注册表',
  async ({ pins }) => {
    exec.mockClear()
    response({ status: 'yanked', excludedVersions: { installed: ['1.0'] }, packages: [] })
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
      excludedVersions: { installed: ['1.0'], old: ['0.9'] },
    })
    expect(exec).toHaveBeenCalledOnce()
    expect(exec.mock.calls[0][1]).toEqual([
      '-B',
      '-m',
      'app.plugin.release_query',
      'yanks',
      '--excluded',
      '{"old":["0.9"]}',
      '--registry',
      expect.stringMatching(/plugin_registry\.yaml$/),
      ...pins.flatMap(pin => ['--package', `${pin.packageName}==${pin.version}`]),
    ])
  }
)
it.each([
  ['timeout', '超时'],
  ['not_found', '404'],
  ['invalid_manifest', '清单格式无效'],
])('发行清单查询失败展示脱敏的 %s 原因', async (reason, expected) => {
  response({
    status: 'incomplete',
    attempts: [{ reason, source: 'https://invalid/?token=secret' }],
  })
  response({ status: 'ok', packages: [] })
  const error = await readReleaseMetadata(
    source,
    { excludedVersions: {} },
    { checkYanks: true, catalogTarget: { appVersion: 'v9.0.0', originAppVersion: 'v8.0.0' } },
    new AbortController().signal
  )
  expect(error).toMatchObject({
    code: 'RELEASE_CATALOG_UNAVAILABLE',
    queryIncomplete: true,
    retryable: true,
    message: expect.stringContaining(expected),
  })
  expect(error?.message).not.toMatch(/secret|https/)
  expect(exec.mock.calls.at(-1)?.[1]).not.toContain('--manifest')
})
it('部分撤包失败保留已确认的排除项和受影响包名，隐藏地址与原始错误', async () => {
  response({
    status: 'incomplete',
    excludedVersions: { old: ['1.0'] },
    packages: [
      {
        packageName: 'plugin-x',
        status: 'incomplete',
        attempts: [{ reason: 'http_error', httpStatus: 503, source: 'secret' }],
      },
      { packageName: 'x/secret', status: 'incomplete' },
    ],
  })
  const state = { excludedVersions: { old: ['0.9'] } }
  const error = await readReleaseMetadata(
    source,
    state,
    { checkYanks: true },
    new AbortController().signal
  )
  expect(error).toMatchObject({
    code: 'YANK_QUERY_INCOMPLETE',
    queryIncomplete: true,
    retryable: true,
    message: expect.stringMatching(/撤包.*plugin-x.*503/),
  })
  expect(error?.message).not.toContain('secret')
  expect(state).toMatchObject({
    excludedVersions: { old: ['0.9', '1.0'] },
    yanksStatus: 'incomplete',
  })
})

it('发行预检一次并发查询，清单失败仍保留已知撤包', async () => {
  exec.mockClear()
  response({
    status: 'incomplete',
    catalog: { status: 'incomplete', attempts: [{ reason: 'timeout' }] },
    yanks: { status: 'yanked', excludedVersions: { test: ['1.0'] } },
  })
  const state = { excludedVersions: {} }
  const error = await readReleaseMetadata(
    { ...source, preflight: true },
    state,
    { checkYanks: true, catalogTarget: { appVersion: 'v9.0.0' } },
    new AbortController().signal
  )
  expect(error?.code).toBe('RELEASE_CATALOG_UNAVAILABLE')
  expect(exec).toHaveBeenCalledOnce()
  expect(exec.mock.calls[0][1][0]).toBe('snapshot')
  expect(state.excludedVersions).toEqual({ test: ['1.0'] })
})
