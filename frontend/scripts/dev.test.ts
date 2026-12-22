import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { expect, test, vi } from 'vite-plus/test'

const require = createRequire(import.meta.url)
const launcher = fileURLToPath(new URL('./dev.cjs', import.meta.url))
const { ensureDevelopmentRuntime, ensureDevelopmentRdp } = require(launcher) as {
  ensureDevelopmentRdp: (root: string, env: NodeJS.ProcessEnv, platform: string) => Promise<void>
  ensureDevelopmentRuntime: (
    root: string,
    env: NodeJS.ProcessEnv,
    platform: string,
    signal?: AbortSignal,
    arch?: string
  ) => Promise<void>
  buildDesktopEnvironment: (baseEnv: NodeJS.ProcessEnv, preloadFile?: string) => NodeJS.ProcessEnv
}

test('macOS takes an explicit native executable and reports a missing Runtime before starting Electron', async () => {
  const env = { AUTO_MAS_RUNTIME_EXE: process.execPath }
  await ensureDevelopmentRuntime('', env, 'darwin', undefined, 'arm64')
  expect(env.AUTO_MAS_RUNTIME_EXE).toBe(process.execPath)
  await expect(
    ensureDevelopmentRuntime(
      '',
      { AUTO_MAS_RUNTIME_EXE: path.join(tmpdir(), 'missing', 'runtime') },
      'darwin',
      undefined,
      'arm64'
    )
  ).rejects.toThrow('AUTO_MAS_RUNTIME_EXE')
})

test('development Runtime is verified on first download and reused offline', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'auto-mas-dev-runtime-'))
  const root = path.join(directory, 'frontend')
  const binary = Buffer.from('runtime fixture')
  const checksum = createHash('sha256').update(binary).digest('hex')
  const fetchMock = vi.fn(async (url: string) =>
    url.endsWith('SHA256SUMS.txt')
      ? new Response(`${checksum}  auto-mas-runtime-v1.2.3.exe\n`)
      : new Response(binary)
  )
  vi.stubGlobal('fetch', fetchMock)
  try {
    const { mkdirSync } = await import('node:fs')
    mkdirSync(path.join(directory, 'res'))
    writeFileSync(path.join(directory, 'res/runtime-version.txt'), 'v1.2.3\n')
    const first: NodeJS.ProcessEnv = {}
    await ensureDevelopmentRuntime(root, first, 'win32')
    expect(readFileSync(first.AUTO_MAS_RUNTIME_EXE!)).toEqual(binary)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const second: NodeJS.ProcessEnv = {}
    await ensureDevelopmentRuntime(root, second, 'win32')
    expect(second.AUTO_MAS_RUNTIME_EXE).toBe(first.AUTO_MAS_RUNTIME_EXE)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const custom = { AUTO_MAS_RUNTIME_EXE: 'my-runtime.exe' }
    await ensureDevelopmentRuntime(root, custom, 'win32')
    expect(custom.AUTO_MAS_RUNTIME_EXE).toBe('my-runtime.exe')
    expect(fetchMock).toHaveBeenCalledTimes(2)
  } finally {
    vi.unstubAllGlobals()
    rmSync(directory, { recursive: true, force: true })
  }
})

test.each([
  ['checksum', false],
  ['body', false],
  ['checksum', true],
] as const)('Runtime connection reset (%s, persistent=%s)', async (stage, persistent) => {
  const directory = mkdtempSync(path.join(tmpdir(), 'auto-mas-dev-reset-'))
  const root = path.join(directory, 'frontend')
  const binary = Buffer.from('verified runtime fixture')
  const asset = 'auto-mas-runtime-v1.2.3.exe'
  const checksum = createHash('sha256').update(binary).digest('hex')
  const hits: string[] = []
  const target = stage === 'body' ? asset : 'SHA256SUMS.txt'
  const server = createServer((req, res) => {
    const name = req.url!.slice(1)
    hits.push(name)
    if (name === target && (persistent || hits.filter(item => item === target).length === 1)) {
      if (stage === 'body') {
        res.writeHead(200, { 'Content-Length': binary.length })
        res.write(binary.subarray(0, 4), () => res.destroy())
      } else {
        res.destroy()
      }
      return
    }
    res.end(name === asset ? binary : `\uFEFF${checksum}  ${asset}\n`)
  })
  try {
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
    const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
    const fetchNetwork = globalThis.fetch
    vi.stubGlobal('fetch', (url: string, init: RequestInit) =>
      fetchNetwork(origin + '/' + path.basename(new URL(url).pathname), init)
    )
    mkdirSync(path.join(directory, 'res'))
    writeFileSync(path.join(directory, 'res/runtime-version.txt'), 'v1.2.3\n')
    const env: NodeJS.ProcessEnv = {}
    const run = ensureDevelopmentRuntime(root, env, 'win32')
    if (persistent) {
      await expect(run).rejects.toThrow()
      expect(env.AUTO_MAS_RUNTIME_EXE).toBeUndefined()
      expect(existsSync(path.join(root, 'node_modules'))).toBe(false)
      expect(hits).toEqual([target, target])
    } else {
      await run
      expect(readFileSync(env.AUTO_MAS_RUNTIME_EXE!)).toEqual(binary)
      expect(hits).toEqual(
        stage === 'body' ? ['SHA256SUMS.txt', asset, asset] : [target, target, asset]
      )
    }
  } finally {
    vi.unstubAllGlobals()
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
    rmSync(directory, { recursive: true, force: true })
  }
})

test('a Runtime with an incorrect checksum is not cached', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'auto-mas-dev-runtime-'))
  const root = path.join(directory, 'frontend')
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      url.endsWith('SHA256SUMS.txt')
        ? new Response(`${'0'.repeat(64)}  auto-mas-runtime-v1.2.3.exe\n`)
        : new Response('wrong binary')
    )
  )
  try {
    const { mkdirSync } = await import('node:fs')
    mkdirSync(path.join(directory, 'res'))
    writeFileSync(path.join(directory, 'res/runtime-version.txt'), 'v1.2.3\n')
    const env: NodeJS.ProcessEnv = {}
    await expect(ensureDevelopmentRuntime(root, env, 'win32')).rejects.toThrow('SHA-256')
    expect(env.AUTO_MAS_RUNTIME_EXE).toBeUndefined()
    expect(existsSync(path.join(root, 'node_modules/.cache/auto-mas-runtime/v1.2.3'))).toBe(false)
  } finally {
    vi.unstubAllGlobals()
    rmSync(directory, { recursive: true, force: true })
  }
})

test('Windows development fills missing RDP directories without replacing local builds', async () => {
  const root = mkdtempSync(path.join(tmpdir(), 'auto-mas-dev-rdp-'))
  const resources = path.join(root, 'portable package', 'resources')
  const env = { AUTO_MAS_RDP_RESOURCES: resources }
  const output = path.join(root, 'build-native')
  const wrapper = path.join(output, 'rdp-wrapper', 'rdpwrap.ini')
  const client = path.join(output, 'local-rdp', 'licenses', 'notice')
  try {
    for (const file of [
      'rdp-wrapper/manifest.json',
      'rdp-wrapper/rdpwrap.dll',
      'rdp-wrapper/rdpwrap.ini',
      'rdp-wrapper/LICENSE.txt',
      'local-rdp/auto-mas-local-rdp.exe',
      'local-rdp/ycn_rdp.dll',
      'local-rdp/licenses/notice',
    ]) {
      const source = path.join(resources, file)
      mkdirSync(path.dirname(source), { recursive: true })
      writeFileSync(source, 'package')
    }
    await ensureDevelopmentRdp(root, env, 'darwin')
    expect(existsSync(output)).toBe(false)
    await ensureDevelopmentRdp(root, env, 'win32')
    expect(readFileSync(wrapper, 'utf8')).toBe('package')
    expect(readFileSync(client, 'utf8')).toBe('package')
    writeFileSync(wrapper, 'custom')
    rmSync(path.join(output, 'local-rdp'), { recursive: true })
    await ensureDevelopmentRdp(root, env, 'win32')
    expect(readFileSync(client, 'utf8')).toBe('package')
    writeFileSync(client, 'local')
    await ensureDevelopmentRdp(root, env, 'win32')
    expect(readFileSync(client, 'utf8')).toBe('local')
    expect(readFileSync(wrapper, 'utf8')).toBe('custom')
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
