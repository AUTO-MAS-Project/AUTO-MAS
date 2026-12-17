import { createHash } from 'node:crypto'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { expect, test, vi } from 'vite-plus/test'

const require = createRequire(import.meta.url)
const launcher = fileURLToPath(new URL('./dev.cjs', import.meta.url))
const { ensureDevelopmentRuntime } = require(launcher) as {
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
