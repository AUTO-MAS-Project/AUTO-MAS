import { createHash } from 'node:crypto'
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { fetchCatalog, releasePreview, checkReleaseYanks, sliceCatalog } from './releaseCatalog'
import { readReleaseRegistry, retainedImpact } from './releaseRegistry'
import { readSolverInputPreview } from './solverInputPreview'
import type { RuntimeSolverInput } from './client'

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
afterEach(() => vi.unstubAllGlobals())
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
const simplePage = (links: readonly string[]) =>
  new Response(`<!DOCTYPE html><html><body>${links.join('\n')}</body></html>`, {
    status: 200,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  })

it('国内镜像 Simple HTML 识别未撤回与已撤回（含无值/空值/带原因/多文件部分撤回与同包分组）', async () => {
  const fetch = vi.fn(async (url: string) => {
    if (url.includes('pypi.org')) throw new Error('pypi unreachable')
    if (url === 'https://pypi.tuna.tsinghua.edu.cn/simple/auto-mas-test/') {
      return simplePage([
        '<a href="../../packages/auto_mas_test-1.0.0-py3-none-any.whl#sha256=aaa" data-yanked>whl</a>',
        '<a href="../../packages/auto_mas_test-1.0.0.tar.gz#sha256=bbb" data-yanked="">tar</a>',
        '<a href="../../packages/auto_mas_test-2.0.0-1-py3-none-any.whl" data-requires-python=">=3.11" data-yanked="broken >= 2.0">whl</a>',
        '<a href="../../packages/auto-mas-test-3.0.0.zip">zip</a>',
        '<a href="../../packages/auto_mas_test-3.0.0-py3-none-any.whl" data-yanked="partial">whl</a>',
      ])
    }
    return new Response(null, { status: 404 })
  })
  vi.stubGlobal('fetch', fetch)

  const result = await checkReleaseYanks(
    [
      { packageName: 'auto_mas_test', version: '1.0' },
      { packageName: 'auto-mas-test', version: '2.0.0' },
      { packageName: 'Auto.MAS.Test', version: '3.0.0' },
    ],
    signal
  )

  expect(fetch.mock.calls.map(([url]) => new URL(url).hostname)).toEqual([
    'pypi.org',
    'mirrors.aliyun.com',
    'pypi.tuna.tsinghua.edu.cn',
  ])
  expect(result).toMatchObject({
    status: 'yanked',
    excludedVersions: { 'auto-mas-test': ['1.0', '2.0.0'] },
    packages: [
      { packageName: 'auto_mas_test', version: '1.0', status: 'yanked' },
      { packageName: 'auto-mas-test', version: '2.0.0', status: 'yanked' },
      { packageName: 'Auto.MAS.Test', version: '3.0.0', status: 'ok' },
    ],
  })
})

it('主镜像 403/502/超时自动切换下一镜像，pypi.org 不可达时靠国内镜像完成', async () => {
  const calls: string[] = []
  const fetch = vi.fn(async (url: string) => {
    calls.push(url)
    if (url.startsWith('https://pypi.tuna.tsinghua.edu.cn/'))
      return new Response('forbidden', { status: 403 })
    if (url.startsWith('https://mirrors.aliyun.com/'))
      return new Response('bad gateway', { status: 502 })
    if (url.startsWith('https://mirrors.cloud.tencent.com/'))
      return simplePage(['<a href="demo_pkg-1.2.3-py3-none-any.whl">demo</a>'])
    throw new Error('pypi.org unreachable')
  })
  vi.stubGlobal('fetch', fetch)

  const result = await checkReleaseYanks([{ packageName: 'demo-pkg', version: '1.2.3' }], signal)

  expect(result).toMatchObject({
    status: 'ok',
    excludedVersions: {},
    packages: [{ packageName: 'demo-pkg', version: '1.2.3', status: 'ok' }],
  })
  expect(calls).toEqual([
    'https://pypi.org/simple/demo-pkg/',
    'https://mirrors.aliyun.com/pypi/simple/demo-pkg/',
    'https://pypi.tuna.tsinghua.edu.cn/simple/demo-pkg/',
    'https://mirrors.cloud.tencent.com/pypi/simple/demo-pkg/',
  ])
})

it('首装候选中部分撤包查询失败时保留已查明的排除项并阻断启动', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.endsWith('/simple/test/'))
        return simplePage(['<a href="test-1.0-py3-none-any.whl" data-yanked="bad">test</a>'])
      throw new DOMException('timeout', 'TimeoutError')
    })
  )
  expect(
    await checkReleaseYanks(
      [
        { packageName: 'test', version: '1.0' },
        { packageName: 'other', version: '1.0' },
      ],
      signal
    )
  ).toMatchObject({
    status: 'incomplete',
    excludedVersions: { test: ['1.0'] },
    packages: [
      { packageName: 'test', version: '1.0', status: 'yanked' },
      { packageName: 'other', version: '1.0', status: 'incomplete', reason: 'timeout' },
    ],
  })
})

it('全源断网、超时或第三方包 404 时返回未查清', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url.endsWith('/simple/local-only/')) return new Response(null, { status: 404 })
      if (url.endsWith('/simple/broken-html/')) return new Response('not a simple page')
      throw new TypeError('network down')
    })
  )

  const result = await checkReleaseYanks(
    [
      { packageName: 'local-only', version: '0.1.0' },
      { packageName: 'broken-html', version: '0.2.0' },
      { packageName: 'offline-pkg', version: '0.3.0' },
    ],
    signal
  )

  expect(result).toMatchObject({
    status: 'incomplete',
    excludedVersions: {},
    packages: [
      { packageName: 'local-only', version: '0.1.0', status: 'incomplete', reason: 'not_found' },
      {
        packageName: 'broken-html',
        version: '0.2.0',
        status: 'incomplete',
        reason: 'invalid_response',
      },
      {
        packageName: 'offline-pkg',
        version: '0.3.0',
        status: 'incomplete',
        reason: 'connection_error',
      },
    ],
  })
})

it('全源挂起时单包总耗时受控在 10 秒预算内，且尊重外部取消信号', async () => {
  vi.useFakeTimers()
  try {
    const startedAt: number[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn((_url: string, init?: RequestInit) => {
        startedAt.push(Date.now())
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener(
            'abort',
            () => reject(init.signal?.reason ?? new DOMException('aborted', 'AbortError')),
            { once: true }
          )
        })
      })
    )

    const start = Date.now()
    const pending = checkReleaseYanks([{ packageName: 'slow-pkg', version: '1.0.0' }], signal)
    await vi.advanceTimersByTimeAsync(10_000)
    const result = await pending
    const elapsed = Date.now() - start

    expect(result).toMatchObject({
      status: 'incomplete',
      excludedVersions: {},
      packages: [
        { packageName: 'slow-pkg', version: '1.0.0', status: 'incomplete', reason: 'timeout' },
      ],
    })
    expect(elapsed).toBeLessThanOrEqual(10_000)
    expect(startedAt).toHaveLength(6)

    const external = new AbortController()
    const cancelled = checkReleaseYanks(
      [{ packageName: 'abort-pkg', version: '1.0.0' }],
      external.signal
    )
    external.abort(new DOMException('user cancelled', 'AbortError'))
    await expect(cancelled).rejects.toThrow()
  } finally {
    vi.useRealTimers()
  }
})

it('桌面端独立复用首个有效源，已撤包不复核，断网不清除记录', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-index-'))
  try {
    const hosts: string[] = []
    let offline = false
    vi.stubGlobal('fetch', async (url: string) => {
      const host = new URL(url).hostname
      hosts.push(host)
      if (offline || host !== 'mirrors.aliyun.com') throw new TypeError('offline')
      return simplePage(['<a href="probe-1.tar.gz" data-yanked>old</a>'])
    })
    mkdirSync(join(root, 'runtime-state'))
    writeFileSync(join(root, 'runtime-state/pypi-source.json'), '{"lastSuccessfulSource":"ustc"}')
    const query = () => checkReleaseYanks([{ packageName: 'probe', version: '1' }], signal, root)
    expect((await query()).status).toBe('yanked')
    expect(hosts.splice(0)).toEqual(['pypi.org', 'mirrors.aliyun.com'])
    expect((await query()).status).toBe('yanked')
    expect(hosts.splice(0)).toEqual(['mirrors.aliyun.com'])
    offline = true
    expect((await query()).status).toBe('incomplete')
    expect(hosts.slice(0, 2)).toEqual(['mirrors.aliyun.com', 'pypi.org'])
    expect(new Set(hosts).size).toBe(hosts.length)
    expect(JSON.parse(readFileSync(join(root, 'pypi-source.json'), 'utf8'))).toEqual({
      lastSuccessfulSource: 'aliyun',
    })
  } finally {
    rmSync(root, { recursive: true })
  }
})
it.each([
  ['1.0.0b4', '0.1.1', '1.0.0b4'],
  ['1.0b4', '1.0beta10', '1.0b10'],
  ['1.0rc1.dev2', '1.0rc1', '1.0rc1'],
  ['1.0.dev3', '1.0a1', '1.0a1'],
  ['1.0rc9', '1.0+win', '1.0'],
  ['1.0', '1.0.0+win', '1.0.0'],
  ['1.0+win.5', '1.0.0+win.10', '1.0.0'],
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
