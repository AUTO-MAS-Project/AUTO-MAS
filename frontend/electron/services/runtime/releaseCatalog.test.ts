import { createHash } from 'node:crypto'
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { fetchCatalog, releasePreview, checkReleaseYanks, sliceCatalog } from './releaseCatalog'
import { readReleaseRegistry, retainedImpact } from './releaseRegistry'
import { readSolverInputPreview } from './solverInputPreview'
import type { RuntimeSolverInput } from './client'

const electronFetch = vi.hoisted(() => vi.fn<typeof fetch>())
vi.mock('electron', () => ({ net: { fetch: electronFetch } }))

const run = vi.hoisted(() => vi.fn())
vi.mock('./runtimeClientFactory', () => ({
  createRuntimeClient: () => ({ run, stop: async () => {} }),
}))
// 固定文件信息，虚拟时钟只推进选源和网络请求。
vi.mock('node:fs/promises', async importOriginal => ({
  ...(await importOriginal<typeof import('node:fs/promises')>()),
  stat: async () => ({ mtimeMs: 1, size: 1 }),
}))

function runtimePlan(keys: string[]) {
  const sources = keys.map(key => ({
    key,
    official: key === 'pypi',
    simpleUrl: key === 'pypi' ? 'https://pypi.org/simple/' : 'https://' + key + '/simple/',
  }))
  run.mockImplementation(async ([command]) => ({
    success: true,
    exitCode: 0,
    protocolErrors: [],
    result: {
      details:
        command === 'version'
          ? { mirrorResolve: true }
          : {
              kind: 'package-index',
              sources: [...sources].reverse(),
              metadataOrder: keys,
              artifactOrder: [...keys].reverse(),
            },
    },
  }))
  return { runtimePath: process.execPath, appRoot: keys.join('-'), dataRoot: 'data' }
}

const table = {
  schema: 1,
  targetVersion: null,
  presets: [{ pluginName: 'test', packageName: 'auto_mas_test', minVersion: '1.1' }],
  adapters: [{ pluginName: 'new', packageName: 'auto-mas-new' }],
  companions: [{ pluginName: 'other', packageName: 'auto-mas-other' }],
  migrations: { 'v5.10.0-beta.1': ['test'], 'v5.10.0-beta.10': ['new'], 'v5.10.0': ['other'] },
  pending: ['other'],
}
const target = { appVersion: 'v5.10.0-beta.10', originAppVersion: 'v5.10.0-beta.2' }
const signal = new AbortController().signal
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  electronFetch.mockReset()
})
it('滚动字典按真实版本取区间，忽略未来及未发布节点', async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json(table))
  vi.stubGlobal('fetch', fetch)
  const result = await fetchCatalog('unused', target, signal)
  expect(fetch.mock.calls[0][0]).toBe(
    'https://data.auto-mas.top/api/v1/files/auto-mas/Client/version-plugins/download'
  )
  expect(result).toMatchObject({
    status: 'ok',
    migrations: { 'v5.10.0-beta.10': ['new'] },
    currentNode: ['new'],
  })
  expect(Object.keys(result.migrations as object)).toHaveLength(1)
})
it('数据站不可达时才使用内置表，错误或过旧的字典不能静默漏装', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-dictionary-'))
  try {
    mkdirSync(join(root, 'resources/preset'), { recursive: true })
    writeFileSync(
      join(root, 'resources/preset/version-plugins.json'),
      JSON.stringify({
        ...table,
        targetVersion: target.appVersion,
        pending: [],
        migrations: { [target.appVersion]: ['new'] },
      })
    )
    const name = 'resources/preset/version-plugins.json'
    writeFileSync(
      join(root, 'resources/preset/release.json'),
      JSON.stringify({
        appVersion: target.appVersion,
        sha256: {
          [name]: createHash('sha256')
            .update(readFileSync(join(root, name)))
            .digest('hex'),
        },
      })
    )
    const fetch = vi.fn().mockRejectedValue(new Error('offline'))
    vi.stubGlobal('fetch', fetch)
    expect(await fetchCatalog(root, target, signal)).toMatchObject({ status: 'ok' })
    expect(await fetchCatalog(root, { appVersion: 'v5.11.0' }, signal)).toMatchObject({
      status: 'incomplete',
    })
    fetch.mockResolvedValueOnce(new Response(null, { status: 503 }))
    expect(await fetchCatalog(root, target, signal)).toMatchObject({ status: 'ok' })
    fetch.mockResolvedValueOnce(new Response(null, { status: 404 }))
    expect(await fetchCatalog(root, target, signal)).toMatchObject({ reason: 'not_found' })
    fetch.mockResolvedValueOnce(Response.json({ ...table, presets: [] }))
    expect(await fetchCatalog(root, target, signal)).toMatchObject({ reason: 'invalid_manifest' })
    writeFileSync(join(root, name), ' ', { flag: 'a' })
    expect(await fetchCatalog(root, target, signal)).toMatchObject({ reason: 'invalid_manifest' })
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
it('首装无现役 Python，使用本轮清单、随包宿主约束及本机操作号', () => {
  const catalog = sliceCatalog(table, { appVersion: target.appVersion })
  const input = {
    target: { appVersion: target.appVersion },
    hostDependencies: ['dep'],
    hostConstraints: ['dep==2'],
    requirements: ['old'],
  } as RuntimeSolverInput
  expect(
    releasePreview(input, { operationId: 'local', catalog, excludedVersions: {} })
  ).toMatchObject({
    status: 'ok',
    solverInput: {
      operationId: 'local',
      hostDependencies: ['dep'],
      hostConstraints: ['dep==2'],
      allowSdkRanges: true,
      sdkPinnedPackages: ['auto-mas-test'],
      requirements: ['auto-mas-test>=1.1'],
    },
  })
})

it('通过 Electron 系统代理查撤包，官方源不可达时切换镜像', async () => {
  const runtime = runtimePlan(['pypi', 'mirrors.aliyun.com'])
  const hosts: string[] = []
  vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Node route unavailable')))
  electronFetch.mockImplementation(async url => {
    const host = new URL(String(url)).hostname
    hosts.push(host)
    if (host !== 'mirrors.aliyun.com') throw new TypeError('offline')
    return new Response(
      '<a href="demo_pkg-1.0.tar.gz" data-yanked>old</a>' +
        '<a href="demo_pkg-2.0-py3-none-any.whl" data-yanked="bad">wheel</a>' +
        '<a href="demo-pkg-2.0.zip">source</a>'
    )
  })
  const pins = [
    { packageName: 'demo_pkg', version: '1' },
    { packageName: 'Demo.Pkg', version: '2.0' },
  ]
  expect(await checkReleaseYanks(pins, signal, runtime)).toMatchObject({
    status: 'yanked',
    excludedVersions: { 'demo-pkg': ['1'] },
    packages: [{ status: 'yanked' }, { status: 'ok' }],
  })
  expect(electronFetch).toHaveBeenCalledWith(
    'https://pypi.org/simple/demo-pkg/',
    expect.objectContaining({ credentials: 'omit', cache: 'no-store' })
  )
  expect(hosts.splice(0)).toEqual(['pypi.org', 'mirrors.aliyun.com'])
  await checkReleaseYanks(pins, signal, runtime)
  expect(hosts).toEqual(['pypi.org', 'mirrors.aliyun.com'])
})

it('显式启用 Node 环境变量代理时使用 Node 网络栈', async () => {
  vi.stubEnv('NODE_USE_ENV_PROXY', '1')
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response('<a href="test-1.tar.gz">source</a>'))
  )
  electronFetch.mockRejectedValue(new TypeError('System route unavailable'))
  expect(await checkReleaseYanks([{ packageName: 'test', version: '1' }], signal)).toMatchObject({
    status: 'ok',
    packages: [{ status: 'ok' }],
  })
})

it('只换源重查尚未确认的版本，保留已知撤包', async () => {
  vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
  electronFetch
    .mockResolvedValueOnce(new Response('<a href="test-1.tar.gz" data-yanked>old</a>'))
    .mockImplementation(async () => new Response(null, { status: 404 }))
  const pins = ['1', '2'].map(version => ({ packageName: 'test', version }))
  expect(await checkReleaseYanks(pins, signal, runtimePlan(['pypi', 'backup.test']))).toMatchObject(
    {
      status: 'incomplete',
      excludedVersions: { test: ['1'] },
      packages: [{ status: 'yanked' }, { status: 'incomplete', reason: 'not_found' }],
    }
  )
})

it('同一轮逐源查询，首源超时后镜像缺版本仍保留临时错误', async () => {
  vi.useFakeTimers()
  vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
  electronFetch
    .mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValueOnce(new Response(null, { status: 404 }))
  const pins = [{ packageName: 'probe', version: '1' }]
  const pending = checkReleaseYanks(pins, signal, runtimePlan(['pypi', 'backup.test']))
  await vi.advanceTimersByTimeAsync(2999)
  expect(electronFetch).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(1)
  expect(await pending).toMatchObject({
    status: 'incomplete',
    packages: [{ reason: 'timeout' }],
  })
  expect(electronFetch).toHaveBeenCalledTimes(2)
})

it.each([400, 1500])('选源耗时 %i 毫秒也不能超出剩余一秒的重试窗口', async delay => {
  vi.useFakeTimers()
  vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
  const runtime = runtimePlan(['pypi', 'mirror.test'])
  const resolve = run.getMockImplementation()!
  run.mockImplementation(async (args: string[]) => {
    if (args[0] === 'mirror') await new Promise(done => setTimeout(done, delay))
    return resolve(args)
  })
  electronFetch.mockImplementation(() => new Promise(() => {}))
  const retry = {
    timeoutMs: 1000,
    confirmed: new Map<string, 'ok' | 'yanked'>([['done==1', 'yanked']]),
  }
  const pins = ['done', 'probe'].map(packageName => ({ packageName, version: '1' }))
  const pending = checkReleaseYanks(pins, signal, runtime, retry)
  const finished = vi.fn()
  void pending.then(finished)
  await vi.advanceTimersByTimeAsync(999)
  expect(finished).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1)
  expect(await pending).toMatchObject({
    status: 'incomplete',
    excludedVersions: { done: ['1'] },
    packages: [{ status: 'yanked' }, { reason: 'timeout' }],
  })
  expect(electronFetch).toHaveBeenCalledTimes(delay < 1000 ? 2 : 0)
  for (const [url, init] of electronFetch.mock.calls) {
    expect(String(url)).toContain('/simple/probe/')
    expect(init?.signal?.aborted).toBe(true)
  }
})

it('跨轮复用已确认版本，查清全部版本后不再选源或请求', async () => {
  vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
  const pins = ['1', '2'].map(version => ({ packageName: 'demo', version }))
  const runtime = runtimePlan(['pypi', 'mirror.test'])
  const retry = { confirmed: new Map<string, 'ok' | 'yanked'>() }
  electronFetch
    .mockResolvedValueOnce(new Response('<a href="demo-1.zip" data-yanked>old</a>'))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(new Response('<a href="demo-2.zip">ok</a>'))
  expect(await checkReleaseYanks(pins, signal, runtime, retry)).toMatchObject({
    status: 'incomplete',
    excludedVersions: { demo: ['1'] },
  })
  expect(await checkReleaseYanks(pins, signal, runtime, retry)).toMatchObject({
    status: 'yanked',
    excludedVersions: { demo: ['1'] },
    packages: [{ status: 'yanked' }, { status: 'ok' }],
  })
  run.mockClear()
  await checkReleaseYanks(pins, signal, runtime, { ...retry, timeoutMs: 0 })
  expect(run).not.toHaveBeenCalled()
  expect(electronFetch).toHaveBeenCalledTimes(3)
})

it('没有可用源时明确报告 no_source，不发网络请求', async () => {
  const pins = [{ packageName: 'test', version: '1' }]
  expect(await checkReleaseYanks(pins, signal, runtimePlan([]))).toMatchObject({
    status: 'incomplete',
    packages: [{ reason: 'no_source' }],
  })
  expect(electronFetch).not.toHaveBeenCalled()
})

it('Runtime 不可用时官方失败仍可通过镜像查清撤包', async () => {
  vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
  electronFetch
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce(new Response('<a href="probe-1.tar.gz" data-yanked>old</a>'))
  expect(await checkReleaseYanks([{ packageName: 'probe', version: '1' }], signal)).toMatchObject({
    status: 'yanked',
    packages: [{ source: 'aliyun' }],
    excludedVersions: { probe: ['1'] },
  })
})

it('Runtime 规划耗时不占用所有源共享的 10 秒网络预算', async () => {
  vi.useFakeTimers()
  try {
    vi.stubEnv('NODE_USE_ENV_PROXY', undefined)
    // 即使底层请求不响应取消，调用方也要在预算内返回。
    electronFetch.mockImplementation(() => new Promise(() => {}))
    const runtime = runtimePlan(['pypi', 'a.test', 'b.test', 'c.test', 'd.test', 'e.test'])
    const resolve = run.getMockImplementation()!
    run.mockImplementation(async (args: string[]) => {
      if (args[0] === 'mirror') await new Promise(done => setTimeout(done, 1200))
      return resolve(args)
    })
    const pending = checkReleaseYanks([{ packageName: 'slow', version: '1' }], signal, runtime)
    const settled = vi.fn()
    void pending.then(settled)
    await vi.advanceTimersByTimeAsync(11_199)
    expect(settled).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(await pending).toMatchObject({ status: 'incomplete', packages: [{ reason: 'timeout' }] })
    expect(electronFetch).toHaveBeenCalledTimes(6)
  } finally {
    vi.useRealTimers()
  }
})

it.each([
  ['1.0.0b4', '0.1.1', '1.0.0b4'],
  ['1.0b4', '1.0beta10', '1.0b10'],
  ['1.0rc1.dev2', '1.0rc1', '1.0rc1'],
  ['1.0.dev3', '1.0a1', '1.0a1'],
  ['1.0rc9', '1.0+win', '1.0'],
  ['1.0', '1.0.0+win', '1.0.0'],
  ['1.0', '1.0-2', '1.0.post2'],
  ['1!1.0.dev2', '9.0', '1!1.0.dev2'],
])('已装 %s 与目录下限 %s 合并为在线预览相同的公开版本 %s', (version, minVersion, floor) => {
  const catalog = sliceCatalog({ ...table, presets: [{ ...table.presets[0], minVersion }] }, target)
  const preview = releasePreview(
    { target, hostDependencies: [], hostConstraints: [] } as unknown as RuntimeSolverInput,
    { operationId: 'handoff', catalog },
    [{ pluginName: 'test', packageName: 'auto-mas-test', version, requiresDist: [] }]
  )
  expect(preview).toMatchObject({
    solverInput: { requirements: ['auto-mas-new', 'auto-mas-test>=' + floor] },
    plugins: expect.arrayContaining([
      expect.objectContaining({ effectiveSpecifier: 'auto-mas-test>=' + floor }),
    ]),
  })
})

it('保留登记重建沿用已装下限和跨版新增要求，必装插件不能卸载', () => {
  const catalog = sliceCatalog(table, target)
  const request = { operationId: 'rebuild', includePresets: false, catalog, excludedVersions: {} }
  const input = {
    target,
    hostDependencies: [],
    hostConstraints: [],
  } as unknown as RuntimeSolverInput
  const retained = [
    { pluginName: 'test', packageName: 'auto-mas-test', version: '2.1', requiresDist: [] },
  ]
  expect(
    releasePreview({ ...input, hostConstraints: ['auto-mas-test>=2.10'] }, request, retained)
  ).toMatchObject({
    solverInput: { requirements: ['auto-mas-new', 'auto-mas-test>=2.10'] },
    plugins: expect.arrayContaining([
      expect.objectContaining({ effectiveSpecifier: 'auto-mas-test>=2.10' }),
    ]),
  })
  expect(releasePreview(input, request, retained)).toMatchObject({
    readyToSolve: true,
    installedPackages: { 'auto-mas-test': '2.1' },
    solverInput: { requirements: ['auto-mas-new', 'auto-mas-test>=2.1'] },
    plugins: [
      expect.objectContaining({ action: 'keep', affectedData: null }),
      expect.objectContaining({ action: 'install' }),
    ],
  })
  expect(
    releasePreview(input, { ...request, confirmedUninstalls: ['test'] }, retained)
  ).toMatchObject({
    readyToSolve: true,
    solverInput: { requirements: ['auto-mas-new'] },
  })
  expect(
    releasePreview(
      input,
      { ...request, includePresets: true, confirmedUninstalls: ['test'] },
      retained
    )
  ).toMatchObject({
    readyToSolve: false,
    uninstallConflicts: [expect.objectContaining({ reason: 'required_by_release' })],
  })
})
it('无现役解释器时从保留登记和配置索引列出依赖者与受影响的数据', async () => {
  const dataRoot = mkdtempSync(join(tmpdir(), 'mas-rebuild-'))
  const directory = join(dataRoot, 'config')
  const document = (name: string, types: string[], bodies = types.map(() => ({}))) => {
    const order = types.map((type, i) => ({ uid: String(i), type }))
    writeFileSync(join(directory, name), JSON.stringify({ order, data: { ...bodies } }))
  }
  try {
    mkdirSync(directory)
    document(
      'plugin_registry.yaml',
      ['PluginRecord', 'PluginRecord'],
      [
        {
          info: {
            source: 'installed',
            plugin_name: 'test',
            package_name: 'auto_mas_test',
            version: '2.1',
            config_types: { script: 'Run', plan: 'Plan' },
          },
        },
        {
          info: {
            source: 'installed',
            plugin_name: 'other',
            package_name: 'auto-mas-other',
            version: '2.0',
            requires_dist: ['Auto.MAS.Test[extra]>=1'],
            config_types: { game: 'Game' },
          },
        },
      ]
    )
    document('scripts.yaml', ['Run', 'Run', 'Unrelated'])
    document('plans.yaml', ['Plan'])
    document('games.yaml', ['MuMuGame', 'WinProcessGame', 'UnknownGame'])
    const legacy = retainedImpact(dataRoot, [], [])
    expect(legacy.counts.get('mumu_adapter')?.games).toBe(1)
    expect(legacy.counts.get('win_process_adapter')?.games).toBe(1)
    expect(legacy.unknownGame).toBe(true)
    document('games.yaml', ['Game'])
    const source = {
      kind: 'offline' as const,
      runtimePath: null,
      dataRoot,
      appRoot: dataRoot,
      repoRoot: '',
      retained: await readReleaseRegistry(dataRoot),
      releaseInput: {
        target,
        hostDependencies: [],
        hostConstraints: [],
      } as unknown as RuntimeSolverInput,
    }
    const request = {
      target,
      operationId: 'rebuild',
      includePresets: false,
      confirmedUninstalls: ['test'],
      catalog: sliceCatalog(table, target),
      excludedVersions: {},
    }
    expect(await readSolverInputPreview(source, request)).toMatchObject({
      status: 'ok',
      plugins: expect.arrayContaining([
        expect.objectContaining({
          pluginName: 'test',
          action: 'uninstall',
          dependents: ['other'],
          affectedData: { scripts: 2, plans: 1, games: 0 },
        }),
        expect.objectContaining({
          pluginName: 'other',
          affectedData: { scripts: 0, plans: 0, games: 1 },
        }),
      ]),
    })
    writeFileSync(join(directory, 'plans.yaml'), 'order: [{uid: missing, type: Plan}]')
    expect(await readSolverInputPreview(source, request)).toMatchObject({
      status: 'error',
      code: 'CORRUPT_CONFIG',
    })
  } finally {
    rmSync(dataRoot, { recursive: true })
  }
})

it('清单保留合法版本前缀，拒绝无法作为约束的版本', () => {
  const withVersion = (minVersion: string) =>
    sliceCatalog({ ...table, presets: [{ ...table.presets[0], minVersion }] }, target)
  expect(withVersion('v1.2.3').status).toBe('ok')
  expect(() => withVersion('1..2')).toThrow()
})

it('已有缺包记录保留发行身份，只作为排除项，停用但有包的插件仍参与求解', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-missing-'))
  try {
    mkdirSync(join(root, 'config'))
    const data = {
      first: {
        info: {
          plugin_name: 'old',
          package_name: 'Old_Pkg',
          source: 'installed',
          version: '1',
          enabled: true,
          code_drift: 'package_removed',
        },
      },
      second: {
        info: {
          plugin_name: 'disabled',
          package_name: 'disabled-pkg',
          source: 'installed',
          version: '1',
          enabled: false,
        },
      },
    }
    writeFileSync(
      join(root, 'config/plugin_registry.yaml'),
      JSON.stringify({ order: Object.keys(data).map(uid => ({ type: 'PluginRecord', uid })), data })
    )
    const missing = new Map<string, string>()
    expect((await readReleaseRegistry(root, missing))?.map(p => p.pluginName)).toEqual(['disabled'])
    expect([...missing]).toEqual([['old', 'old-pkg']])
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
