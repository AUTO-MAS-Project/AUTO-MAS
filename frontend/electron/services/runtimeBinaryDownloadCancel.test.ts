import * as crypto from 'node:crypto'
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as os from 'node:os'
import * as path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'

import {
  runtimeAssetName,
  syncRuntimeBinary,
  type RuntimeBinarySyncOptions,
} from './runtimeBinaryService'
import type { ProgressCallback } from './downloadService'

vi.mock('electron', () => ({ app: { isPackaged: false } }))
vi.mock('./logger', () => ({
  getLogger: () => ({
    error: vi.fn(),
    warn: vi.fn(),
    info: vi.fn(),
    verbose: vi.fn(),
    debug: vi.fn(),
    silly: vi.fn(),
  }),
}))
const loopback = vi.hoisted(() => ({ base: '' }))
vi.mock('./downloadService', async importOriginal => {
  const actual = await importOriginal<typeof import('./downloadService')>()
  return {
    ...actual,
    SmartDownloader: class extends actual.SmartDownloader {
      override download(
        url: string,
        savePath: string,
        onProgress?: ProgressCallback,
        signal?: AbortSignal
      ) {
        // Only replace the external release origin; both transfer modes are the actual implementation.
        return super.download(
          loopback.base + '/asset?source=' + encodeURIComponent(new URL(url).hostname),
          savePath,
          onProgress,
          signal
        )
      }
    },
  }
})

const OLD = Buffer.from('old inert runtime')
const TARGET = { version: 'v0.1.33' }
const SIZE = 11 * 1024 * 1024
const PREFIX = 64 * 1024
const PAYLOAD = Buffer.alloc(SIZE, 0x5a)
const HASH = crypto.createHash('sha256').update(PAYLOAD).digest('hex')
type Scenario = 'normal' | 'stall' | 'head-stall' | 'reset' | 'status' | 'digest'
type FirstRequest = { response: http.ServerResponse; method: string }

let workspace: string
let runtimePath: string
let server: http.Server | undefined
let firstRequests: FirstRequest[]
let passedSources: Set<string>

beforeEach(() => {
  workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'mas-runtime-transfer-'))
  fs.mkdirSync(path.join(workspace, 'resources'))
  runtimePath = path.join(workspace, 'resources', 'auto-mas-runtime.exe')
  fs.writeFileSync(runtimePath, OLD)
  firstRequests = []
  passedSources = new Set()
})

afterEach(async () => {
  if (server) {
    server.closeAllConnections()
    await new Promise<void>(resolve => server!.close(() => resolve()))
    server = undefined
  }
  fs.rmSync(workspace, { recursive: true, force: true })
})

async function serve(multi: boolean, scenario: Scenario, redirect = false) {
  server = http.createServer((request, response) => {
    const address = new URL(request.url ?? '', 'http://127.0.0.1')
    const source = address.searchParams.get('source') ?? ''
    const isFirst = source === 'cnb.cool'
    if (redirect && address.pathname !== '/redirected') {
      response.writeHead(302, { Location: loopback.base + '/redirected' + address.search })
      response.end()
      return
    }
    let start = 0
    let end = SIZE - 1
    const range = /^bytes=(\d+)-(\d+)$/.exec(request.headers.range ?? '')
    if (range) {
      start = Number(range[1])
      end = Number(range[2])
    }
    if (request.method === 'GET') passedSources.add(source)
    if (isFirst && scenario === 'head-stall' && request.method === 'HEAD') {
      firstRequests.push({ response, method: 'HEAD' })
      return
    }
    if (isFirst && scenario === 'status' && request.method === 'GET') {
      response.writeHead(503, { 'Content-Length': '0' })
      response.end()
      return
    }
    const headers: Record<string, string> = {
      'Content-Type': 'application/octet-stream',
      'Content-Length': String(end - start + 1),
    }
    if (multi) headers['Accept-Ranges'] = 'bytes'
    if (range) headers['Content-Range'] = `bytes ${start}-${end}/${SIZE}`
    response.writeHead(range ? 206 : 200, headers)
    if (request.method === 'HEAD') {
      response.end()
      return
    }
    if (isFirst && (scenario === 'stall' || scenario === 'reset')) {
      firstRequests.push({ response, method: 'GET' })
      response.write(PAYLOAD.subarray(start, start + PREFIX))
      if (scenario === 'reset') setTimeout(() => response.destroy(), 15)
      return
    }
    const body = PAYLOAD.subarray(start, end + 1)
    if (isFirst && scenario === 'digest') {
      const corrupt = Buffer.from(body)
      corrupt[0] ^= 0xff
      response.end(corrupt)
      return
    }
    response.end(body)
  })
  await new Promise<void>((resolve, reject) => {
    server!.once('error', reject)
    server!.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('loopback server did not bind')
  loopback.base = 'http://127.0.0.1:' + address.port
}

function options(extra: Partial<RuntimeBinarySyncOptions> = {}): RuntimeBinarySyncOptions {
  return {
    runtimePath,
    appRoot: workspace,
    target: TARGET,
    fetchText: async () => ({ kind: 'text', text: HASH + '  ' + runtimeAssetName(TARGET.version) }),
    readVersion: async file => {
      const current = fs.readFileSync(file)
      if (current.equals(OLD)) return 'v0.1.32'
      return crypto.createHash('sha256').update(current).digest('hex') === HASH
        ? TARGET.version
        : null
    },
    sourceTimeoutMs: 3000,
    budgetMs: 10000,
    ...extra,
  }
}

function expectOriginal() {
  expect(fs.readFileSync(runtimePath)).toEqual(OLD)
  expect(fs.readdirSync(path.dirname(runtimePath))).toEqual(['auto-mas-runtime.exe'])
}

async function expectStopped() {
  await vi.waitFor(() => expect(firstRequests.every(item => item.response.destroyed)).toBe(true), {
    timeout: 1500,
  })
}

describe('Runtime default download stops before returning or switching source', () => {
  it.each([false, true])('cancel closes actual transfers (range=%s)', async multi => {
    await serve(multi, 'stall')
    let cancelled = false
    const result = syncRuntimeBinary(options({ isCancelled: () => cancelled }))
    await vi.waitFor(() => expect(firstRequests).toHaveLength(multi ? 4 : 1))
    cancelled = true
    expect((await result).status).toBe('cancelled')
    await expectStopped()
    expectOriginal()
  })

  it('cancels even before HEAD returns headers', async () => {
    await serve(true, 'head-stall')
    let cancelled = false
    const result = syncRuntimeBinary(options({ isCancelled: () => cancelled }))
    await vi.waitFor(() => expect(firstRequests).toHaveLength(1))
    cancelled = true
    expect((await result).status).toBe('cancelled')
    await expectStopped()
    expectOriginal()
  })

  it.each([false, true])(
    'timeout closes redirected source and verified fallback installs (range=%s)',
    async multi => {
      await serve(multi, 'stall', true)
      const result = await syncRuntimeBinary(options({ sourceTimeoutMs: 500 }))
      expect(result.status).toBe('upgraded')
      expect(firstRequests).toHaveLength(multi ? 4 : 1)
      await expectStopped()
      expect(passedSources).toEqual(new Set(['cnb.cool', 'gh-proxy.com']))
      expect(crypto.createHash('sha256').update(fs.readFileSync(runtimePath)).digest('hex')).toBe(
        HASH
      )
      expect(fs.readdirSync(path.dirname(runtimePath))).toEqual(['auto-mas-runtime.exe'])
    }
  )

  it.each([false, true])('successful real download is unchanged (range=%s)', async multi => {
    await serve(multi, 'normal', true)
    expect((await syncRuntimeBinary(options())).status).toBe('upgraded')
    expect(passedSources).toEqual(new Set(['cnb.cool']))
    expect(crypto.createHash('sha256').update(fs.readFileSync(runtimePath)).digest('hex')).toBe(
      HASH
    )
  })

  it.each(['reset', 'status', 'digest'] as const)(
    'failed first source (%s) still falls back with SHA verification',
    async scenario => {
      await serve(false, scenario)
      expect((await syncRuntimeBinary(options())).status).toBe('upgraded')
      expect(passedSources).toEqual(new Set(['cnb.cool', 'gh-proxy.com']))
      expect(crypto.createHash('sha256').update(fs.readFileSync(runtimePath)).digest('hex')).toBe(
        HASH
      )
      expect(fs.readdirSync(path.dirname(runtimePath))).toEqual(['auto-mas-runtime.exe'])
    }
  )
})
