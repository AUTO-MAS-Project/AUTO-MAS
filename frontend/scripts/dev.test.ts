import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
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

test('development Runtime decouples trusted checksums from proxy fallback sources', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'auto-mas-dev-runtime-'))
  const root = path.join(directory, 'frontend')
  const binary = Buffer.from('runtime fallback fixture')
  const checksum = createHash('sha256').update(binary).digest('hex')
  const requested: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      requested.push(url)
      if (url.endsWith('SHA256SUMS.txt')) {
        return url.includes('cnb.cool')
          ? new Response(`${checksum}  auto-mas-runtime-v1.2.3.exe\n`)
          : new Response('should not ask proxy for sums', { status: 500 })
      }
      if (url.includes('cnb.cool')) return new Response('unavailable', { status: 503 })
      if (url.includes('gh-proxy.com') && !url.includes('cdn.') && !url.includes('edgeone.')) {
        return new Response('tampered binary')
      }
      if (url.includes('cdn.gh-proxy.com')) return new Response(binary)
      return new Response('unexpected', { status: 500 })
    })
  )
  try {
    mkdirSync(path.join(directory, 'res'))
    writeFileSync(path.join(directory, 'res/runtime-version.txt'), 'v1.2.3\n')
    const env: NodeJS.ProcessEnv = {}
    await ensureDevelopmentRuntime(root, env, 'win32')
    expect(readFileSync(env.AUTO_MAS_RUNTIME_EXE!)).toEqual(binary)
    expect(requested.filter(url => url.endsWith('SHA256SUMS.txt'))).toHaveLength(1)
    expect(requested.some(url => url.includes('cdn.gh-proxy.com'))).toBe(true)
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
    rmSync(output, { recursive: true, force: true })
    await ensureDevelopmentRdp(root, { ...env, AUTO_MAS_LOCAL_RDP_DEV: '1' }, 'win32')
    expect(existsSync(output)).toBe(false)
    mkdirSync(output, { recursive: true })
    writeFileSync(path.join(output, '.local-rdp-dev'), '')
    await ensureDevelopmentRdp(root, env, 'win32')
    expect(existsSync(path.join(output, 'local-rdp'))).toBe(false)
    expect(existsSync(path.join(output, 'rdp-wrapper'))).toBe(false)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('工作树探测端口前拒绝随机、非法和生产端口', () => {
  const { validateWorktreePort } = require('./mac-worktree.cjs')
  for (const port of [Number('abc'), 0, 1023, 1234.5, 36163, 65536]) {
    expect(() => validateWorktreePort(port)).toThrow('端口')
  }
  expect(validateWorktreePort(36164)).toBe(36164)
})

test('Mac 工作树复用现有 Python，显式 Runtime 和本地实体环境优先', () => {
  const { worktreePython, startWorktreeBackend } = require('./mac-worktree.cjs')
  const root = mkdtempSync(path.join(tmpdir(), 'mac-worktree-'))
  try {
    const shared = path.join(root, 'shared')
    const python = path.join(shared, 'bin/python')
    mkdirSync(path.dirname(python), { recursive: true })
    writeFileSync(python, '', { mode: 0o755 })
    const env = { UV_PROJECT_ENVIRONMENT: shared }
    expect(worktreePython(root, env)).toBeUndefined()
    writeFileSync(path.join(root, '.git'), 'gitdir: test')
    expect(worktreePython(root, env)).toBe(python)
    expect(worktreePython(root, { ...env, AUTO_MAS_RUNTIME_EXE: 'runtime' })).toBeUndefined()
    expect(() => startWorktreeBackend(root, python, 36163)).toThrow('生产端口')
    mkdirSync(path.join(root, '.venv'))
    expect(worktreePython(root, env)).toBeUndefined()
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test.skipIf(process.platform === 'win32')(
  '工作树关闭保留控制管道直到后端异步落盘退出',
  async () => {
    const { stopWorktreeBackend } = require('./mac-worktree.cjs')
    const root = mkdtempSync(path.join(tmpdir(), 'mac-worktree-stop-'))
    const child = spawn(
      process.execPath,
      [
        '-e',
        `
    process.stdin.resume()
    process.stdin.on('end', () => process.exit(2))
    process.on('SIGTERM', () => setTimeout(() => {
      require('node:fs').writeFileSync('saved', 'ok')
      process.exit(0)
    }, 80))
    console.log('ready')
  `,
      ],
      { cwd: root, detached: true }
    )
    try {
      await once(child.stdout, 'data')
      await stopWorktreeBackend(child, 3000)
      expect(child.exitCode).toBe(0)
      expect(readFileSync(path.join(root, 'saved'), 'utf8')).toBe('ok')
    } finally {
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL')
      rmSync(root, { recursive: true, force: true })
    }
  }
)
