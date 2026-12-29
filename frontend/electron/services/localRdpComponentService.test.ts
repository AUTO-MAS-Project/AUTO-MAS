import * as crypto from 'node:crypto'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import yazl from 'yazl'
import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import {
  createLocalRdpComponentService,
  LOCAL_RDP_DEV_MARKER_FILE,
  LOCAL_RDP_MANIFEST_FILE,
} from './localRdpComponentService'
import type { OnlineFetch, OnlineResponseLike } from './onlineAppearanceService'

const tempDirs: string[] = []

function makeTempDir(prefix: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix))
  tempDirs.push(dir)
  return dir
}

afterEach(() => {
  while (tempDirs.length) {
    fs.rmSync(tempDirs.pop()!, { recursive: true, force: true })
  }
})

function sha256Hex(data: Buffer | string): string {
  return crypto.createHash('sha256').update(data).digest('hex')
}

async function createZipBuffer(entries: Record<string, Buffer | string>): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const zip = new yazl.ZipFile()
    for (const [name, content] of Object.entries(entries)) {
      zip.addBuffer(Buffer.isBuffer(content) ? content : Buffer.from(content, 'utf8'), name)
    }
    const chunks: Buffer[] = []
    zip.outputStream.on('data', (chunk: Buffer) => chunks.push(chunk))
    zip.outputStream.on('end', () => resolve(Buffer.concat(chunks)))
    zip.outputStream.on('error', reject)
    zip.end()
  })
}

async function createValidBundleZip(
  version: string,
  extraEntries: Record<string, Buffer | string> = {},
  manifestOverride?: Record<string, unknown>
): Promise<Buffer> {
  const files: Record<string, Buffer> = {
    'local-rdp/auto-mas-local-rdp.exe': Buffer.from(`exe-${version}`),
    'local-rdp/ycn_rdp.dll': Buffer.from(`dll-${version}`),
    'local-rdp/ycn_rdp.capabilities.json': Buffer.from('{"version":1}\n'),
    'local-rdp/native-deps.lock.json': Buffer.from('{"deps":[]}\n'),
    'local-rdp/build-origin.json': Buffer.from('{"origin":"ci"}\n'),
    'local-rdp/THIRD-PARTY.md': Buffer.from('# Notice\n'),
    'rdp-wrapper/rdpwrap.dll': Buffer.from(`wrap-${version}`),
    'rdp-wrapper/rdpwrap.ini': Buffer.from('[Main]\r\n'),
    'rdp-wrapper/LICENSE.txt': Buffer.from('MIT\n'),
    'rdp-wrapper/manifest.json': Buffer.from('{"architecture":"x64"}\n'),
  }
  const fileHashes = Object.fromEntries(
    Object.entries(files).map(([name, data]) => [name, sha256Hex(data)])
  )
  const manifest = manifestOverride ?? {
    schemaVersion: 1,
    version,
    architecture: 'x64',
    platform: 'win32',
    files: fileHashes,
  }
  return createZipBuffer({
    'manifest.json': `${JSON.stringify(manifest, null, 2)}\n`,
    ...files,
    ...extraEntries,
  })
}

function bufferResponse(
  status: number,
  body: Buffer | string | null,
  headers: Record<string, string> = {}
): OnlineResponseLike {
  const normalized = new Map(Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v]))
  const buf = body === null ? null : Buffer.isBuffer(body) ? body : Buffer.from(body, 'utf8')
  let sent = false
  return {
    status,
    headers: { get: name => normalized.get(name.toLowerCase()) ?? null },
    body: buf
      ? {
          getReader: () => ({
            read: async () => {
              if (sent) return { done: true }
              sent = true
              return { done: false, value: new Uint8Array(buf) }
            },
            cancel: async () => undefined,
          }),
          cancel: async () => undefined,
        }
      : null,
  }
}

describe('localRdpComponentService', () => {
  it('按目录状态、版本号与开发端标记准确报告组件状态', () => {
    const root = makeTempDir('auto-mas-rdp-status-')
    const targetBase = path.join(root, 'resources')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.writeFileSync(versionFile, 'v0.1.0\n')

    let env: NodeJS.ProcessEnv = {}
    const service = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: vi.fn(),
      env: () => env,
      platform: 'win32',
      arch: 'x64',
    })

    expect(service.getStatus()).toMatchObject({
      status: 'missing',
      requiredVersion: 'v0.1.0',
      installedVersion: null,
      filesReady: false,
      devLocked: false,
    })

    // 放入必需文件但缺少版本清单 -> outdated
    for (const rel of [
      'local-rdp/auto-mas-local-rdp.exe',
      'local-rdp/ycn_rdp.dll',
      'rdp-wrapper/rdpwrap.dll',
      'rdp-wrapper/rdpwrap.ini',
      'rdp-wrapper/LICENSE.txt',
      'rdp-wrapper/manifest.json',
    ]) {
      const full = path.join(targetBase, rel)
      fs.mkdirSync(path.dirname(full), { recursive: true })
      fs.writeFileSync(full, 'ok')
    }
    expect(service.getStatus()).toMatchObject({
      status: 'outdated',
      requiredVersion: 'v0.1.0',
      installedVersion: null,
      filesReady: true,
    })

    // 写入匹配的版本清单 -> ready
    fs.writeFileSync(
      path.join(targetBase, LOCAL_RDP_MANIFEST_FILE),
      JSON.stringify({ schemaVersion: 1, version: 'v0.1.0', architecture: 'x64', files: {} })
    )
    expect(service.getStatus()).toMatchObject({
      status: 'ready',
      requiredVersion: 'v0.1.0',
      installedVersion: 'v0.1.0',
      filesReady: true,
    })

    // 版本号文件升级到 v0.2.0 -> outdated
    fs.writeFileSync(versionFile, 'v0.2.0\n')
    expect(service.getStatus()).toMatchObject({
      status: 'outdated',
      requiredVersion: 'v0.2.0',
      installedVersion: 'v0.1.0',
    })

    // 设置环境变量开发端标记 -> dev
    env = { AUTO_MAS_LOCAL_RDP_DEV: '1' }
    expect(service.getStatus()).toMatchObject({
      status: 'dev',
      devLocked: true,
      devReason: 'env',
      filesReady: true,
    })

    // 改用标记文件 -> dev (file)
    env = {}
    fs.writeFileSync(path.join(targetBase, LOCAL_RDP_DEV_MARKER_FILE), '')
    expect(service.getStatus()).toMatchObject({
      status: 'dev',
      devLocked: true,
      devReason: 'file',
      filesReady: true,
    })
  })

  it('从 data 站按精确版本号下载、跟随 HTTPS 跳转、校验并原子安装', async () => {
    const root = makeTempDir('auto-mas-rdp-download-')
    const targetBase = path.join(root, 'resources')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.writeFileSync(versionFile, 'v0.1.0\n')

    const zipBytes = await createValidBundleZip('v0.1.0')
    const zipHash = sha256Hex(zipBytes)

    const fetchMock = vi.fn<OnlineFetch>(async url => {
      if (url === 'https://data.auto-mas.top/api/v1/files/auto-mas/Resource/local-rdp/versions') {
        return bufferResponse(307, null, {
          location: 'https://data2.auto-mas.top/api/v1/files/auto-mas/Resource/local-rdp/versions',
        })
      }
      if (url === 'https://data2.auto-mas.top/api/v1/files/auto-mas/Resource/local-rdp/versions') {
        return bufferResponse(
          200,
          JSON.stringify({
            code: 0,
            message: 'ok',
            data: [
              {
                version_no: 2,
                file_size: zipBytes.length,
                sha256: zipHash,
                change_note: 'v0.1.0',
              },
              {
                version_no: 1,
                file_size: 123,
                sha256: '0'.repeat(64),
                change_note: 'v0.0.9',
              },
            ],
          })
        )
      }
      if (
        url ===
        'https://data.auto-mas.top/api/v1/files/auto-mas/Resource/local-rdp/download?version_no=2'
      ) {
        return bufferResponse(200, zipBytes, { 'content-length': String(zipBytes.length) })
      }
      return bufferResponse(404, 'not found')
    })

    const service = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: fetchMock,
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })

    const phases: string[] = []
    const status = await service.downloadComponent(progress => {
      if (!phases.includes(progress.phase)) phases.push(progress.phase)
    })

    expect(status).toMatchObject({
      status: 'ready',
      requiredVersion: 'v0.1.0',
      installedVersion: 'v0.1.0',
      filesReady: true,
      downloading: false,
    })
    expect(phases).toEqual(['metadata', 'downloading', 'verifying', 'extracting', 'installing'])
    expect(
      fs.readFileSync(path.join(targetBase, 'local-rdp', 'auto-mas-local-rdp.exe'), 'utf8')
    ).toBe('exe-v0.1.0')
    expect(fs.readFileSync(path.join(targetBase, 'rdp-wrapper', 'rdpwrap.dll'), 'utf8')).toBe(
      'wrap-v0.1.0'
    )
  })

  it('按安装清单核验全部依赖 DLL，缺失依赖文件时不再误报 Ready 且可重新下载修复', async () => {
    const root = makeTempDir('auto-mas-rdp-manifest-deps-')
    const targetBase = path.join(root, 'resources')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.writeFileSync(versionFile, 'v0.1.0\n')

    const files: Record<string, Buffer> = {
      'local-rdp/auto-mas-local-rdp.exe': Buffer.from('exe'),
      'local-rdp/ycn_rdp.dll': Buffer.from('bridge'),
      'local-rdp/freerdp3.dll': Buffer.from('freerdp'),
      'rdp-wrapper/rdpwrap.dll': Buffer.from('wrap'),
      'rdp-wrapper/rdpwrap.ini': Buffer.from('[Main]\r\n'),
      'rdp-wrapper/LICENSE.txt': Buffer.from('MIT\n'),
      'rdp-wrapper/manifest.json': Buffer.from('{"architecture":"x64"}\n'),
    }
    const manifest = {
      schemaVersion: 1,
      version: 'v0.1.0',
      architecture: 'x64',
      platform: 'win32',
      files: Object.fromEntries(Object.entries(files).map(([k, v]) => [k, sha256Hex(v)])),
    }
    const zipBytes = await createZipBuffer({
      'manifest.json': `${JSON.stringify(manifest, null, 2)}\n`,
      ...files,
    })
    const zipHash = sha256Hex(zipBytes)

    const fetchMock = vi.fn<OnlineFetch>(async url => {
      if (url.endsWith('/versions')) {
        return bufferResponse(
          200,
          JSON.stringify({
            code: 0,
            data: [
              {
                version_no: 1,
                file_size: zipBytes.length,
                sha256: zipHash,
                change_note: 'v0.1.0',
              },
            ],
          })
        )
      }
      return bufferResponse(200, zipBytes, { 'content-length': String(zipBytes.length) })
    })

    const service = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: fetchMock,
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })

    await service.downloadComponent()
    expect(service.getStatus()).toMatchObject({
      status: 'ready',
      localRdpReady: true,
      filesReady: true,
    })

    // 删除清单声明的运行依赖 freerdp3.dll -> 不再返回 ready，允许重新下载修复。
    fs.unlinkSync(path.join(targetBase, 'local-rdp', 'freerdp3.dll'))
    expect(service.getStatus()).toMatchObject({
      status: 'missing',
      localRdpReady: false,
      rdpWrapperReady: true,
      filesReady: false,
    })

    const repaired = await service.downloadComponent()
    expect(repaired).toMatchObject({ status: 'ready', localRdpReady: true, filesReady: true })
    expect(fs.existsSync(path.join(targetBase, 'local-rdp', 'freerdp3.dll'))).toBe(true)
  })

  it('开发端标记生效时拒绝远端下载并保护本地开发文件', async () => {
    const root = makeTempDir('auto-mas-rdp-dev-lock-')
    const targetBase = path.join(root, 'build-native')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.mkdirSync(path.join(targetBase, 'local-rdp'), { recursive: true })
    fs.writeFileSync(path.join(targetBase, 'local-rdp', 'auto-mas-local-rdp.exe'), 'dev-local')
    fs.writeFileSync(path.join(targetBase, LOCAL_RDP_DEV_MARKER_FILE), 'locked\n')
    fs.writeFileSync(versionFile, 'v0.1.0\n')

    const fetchMock = vi.fn<OnlineFetch>()
    const service = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: fetchMock,
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })

    await expect(service.downloadComponent()).rejects.toThrow('local_rdp_dev_locked')
    expect(fetchMock).not.toHaveBeenCalled()
    expect(
      fs.readFileSync(path.join(targetBase, 'local-rdp', 'auto-mas-local-rdp.exe'), 'utf8')
    ).toBe('dev-local')
  })

  it('拒绝校验和不匹配、未匹配版本号与降级 HTTP 重定向', async () => {
    const root = makeTempDir('auto-mas-rdp-security-')
    const targetBase = path.join(root, 'resources')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.writeFileSync(versionFile, 'v0.2.0\n')

    // 1. 降级到 http 重定向 -> network error
    const downgradeService = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: vi.fn(async () =>
        bufferResponse(302, null, { location: 'http://data2.auto-mas.top/evil' })
      ),
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })
    await expect(downgradeService.downloadComponent()).rejects.toThrow(
      'local_rdp_component_network_error'
    )

    // 2. data 站缺少目标版本号 -> version not found
    const missingVersionService = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: vi.fn(async () =>
        bufferResponse(
          200,
          JSON.stringify({
            code: 0,
            data: [
              { version_no: 1, file_size: 100, sha256: 'a'.repeat(64), change_note: 'v0.1.0' },
            ],
          })
        )
      ),
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })
    await expect(missingVersionService.downloadComponent()).rejects.toThrow(
      'local_rdp_component_version_not_found'
    )

    // 3. 压缩包 SHA-256 不匹配 -> checksum mismatch
    const zipBytes = await createValidBundleZip('v0.2.0')
    const badHashService = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: vi.fn(async url => {
        if (url.endsWith('/versions')) {
          return bufferResponse(
            200,
            JSON.stringify({
              code: 0,
              data: [
                {
                  version_no: 3,
                  file_size: zipBytes.length,
                  sha256: 'f'.repeat(64),
                  change_note: 'v0.2.0',
                },
              ],
            })
          )
        }
        return bufferResponse(200, zipBytes)
      }),
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })
    await expect(badHashService.downloadComponent()).rejects.toThrow(
      'local_rdp_component_checksum_mismatch'
    )
    expect(fs.existsSync(path.join(targetBase, 'local-rdp'))).toBe(false)
  })

  it('拒绝压缩包内未声明文件或清单版本号不匹配', async () => {
    const root = makeTempDir('auto-mas-rdp-invalid-zip-')
    const targetBase = path.join(root, 'resources')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.writeFileSync(versionFile, 'v0.1.0\n')

    const tamperedZip = await createValidBundleZip('v0.1.0', {
      'local-rdp/unexpected.exe': 'evil',
    })
    const tamperedHash = sha256Hex(tamperedZip)
    const service = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: vi.fn(async url => {
        if (url.endsWith('/versions')) {
          return bufferResponse(
            200,
            JSON.stringify({
              code: 0,
              data: [
                {
                  version_no: 1,
                  file_size: tamperedZip.length,
                  sha256: tamperedHash,
                  change_note: 'v0.1.0',
                },
              ],
            })
          )
        }
        return bufferResponse(200, tamperedZip)
      }),
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })
    await expect(service.downloadComponent()).rejects.toThrow('local_rdp_component_invalid_package')
    expect(fs.existsSync(path.join(targetBase, 'local-rdp'))).toBe(false)
  })

  it('assertIdle 异步空窗期间的并发下载复用同一任务，并支持等待期取消', async () => {
    const root = makeTempDir('auto-mas-rdp-singleflight-')
    const targetBase = path.join(root, 'resources')
    const versionFile = path.join(root, 'local-rdp-version.txt')
    fs.writeFileSync(versionFile, 'v0.1.0\n')

    const zipBytes = await createValidBundleZip('v0.1.0')
    const zipHash = sha256Hex(zipBytes)

    let releaseFirstIdle!: () => void
    let idleCalls = 0
    const assertIdle = vi.fn(async () => {
      idleCalls += 1
      if (idleCalls === 1) {
        await new Promise<void>(resolve => {
          releaseFirstIdle = resolve
        })
      }
    })

    const fetchMock = vi.fn<OnlineFetch>(async url => {
      if (url.endsWith('/versions')) {
        return bufferResponse(
          200,
          JSON.stringify({
            code: 0,
            data: [
              {
                version_no: 1,
                file_size: zipBytes.length,
                sha256: zipHash,
                change_note: 'v0.1.0',
              },
            ],
          })
        )
      }
      return bufferResponse(200, zipBytes, { 'content-length': String(zipBytes.length) })
    })

    const service = createLocalRdpComponentService({
      targetBaseDir: () => targetBase,
      versionFilePaths: () => [versionFile],
      fetch: fetchMock,
      assertIdle,
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })

    const phases1: string[] = []
    const phases2: string[] = []
    const first = service.downloadComponent(p => {
      if (!phases1.includes(p.phase)) phases1.push(p.phase)
    })
    const second = service.downloadComponent(p => {
      if (!phases2.includes(p.phase)) phases2.push(p.phase)
    })
    expect(second).toBe(first)
    expect(service.getStatus().downloading).toBe(true)

    // 放行首次 assertIdle 后只发起一次版本查询与一次归档下载
    await Promise.resolve()
    releaseFirstIdle()
    const [status1, status2] = await Promise.all([first, second])
    expect(status1).toMatchObject({
      status: 'ready',
      installedVersion: 'v0.1.0',
      downloading: false,
    })
    expect(status2).toEqual(status1)
    expect(assertIdle).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(phases1).toEqual(['metadata', 'downloading', 'verifying', 'extracting', 'installing'])
    expect(phases2).toEqual(phases1)

    // 等待 assertIdle 期间触发取消时不会发起任何网络请求
    let releaseCancelIdle!: () => void
    const cancelFetchMock = vi.fn<OnlineFetch>()
    const cancelService = createLocalRdpComponentService({
      targetBaseDir: () => path.join(root, 'resources-cancel'),
      versionFilePaths: () => [versionFile],
      fetch: cancelFetchMock,
      assertIdle: async () => {
        await new Promise<void>(resolve => {
          releaseCancelIdle = resolve
        })
      },
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
    })
    const pending = cancelService.downloadComponent()
    await Promise.resolve()
    cancelService.cancelDownload()
    releaseCancelIdle()
    await expect(pending).rejects.toThrow('local_rdp_component_cancelled')
    expect(cancelFetchMock).not.toHaveBeenCalled()
    expect(cancelService.getStatus().downloading).toBe(false)
  })
})

function interruptedZipResponse(zipBytes: Buffer, prefix: number): OnlineResponseLike {
  let delivered = false
  return {
    status: 200,
    headers: {
      get: name => (name.toLowerCase() === 'content-length' ? String(zipBytes.length) : null),
    },
    body: {
      getReader: () => ({
        read: async () => {
          if (!delivered) {
            delivered = true
            return { done: false, value: new Uint8Array(zipBytes.subarray(0, prefix)) }
          }
          throw new Error('网络中断')
        },
        cancel: async () => undefined,
      }),
      cancel: async () => undefined,
    },
  }
}

function resumeFixture(zipBytes: Buffer) {
  const root = makeTempDir('auto-mas-rdp-resume-')
  const target = path.join(root, 'resources')
  const cache = path.join(root, 'profile', '.local-rdp-download')
  const versionFile = path.join(root, 'local-rdp-version.txt')
  fs.writeFileSync(versionFile, 'v0.1.0\n')
  const existing = path.join(target, 'local-rdp', 'auto-mas-local-rdp.exe')
  fs.mkdirSync(path.dirname(existing), { recursive: true })
  fs.writeFileSync(existing, 'old-component')
  const metadata = {
    version_no: 3,
    file_size: zipBytes.length,
    sha256: sha256Hex(zipBytes),
    change_note: 'v0.1.0',
  }
  const ranges: (string | null)[] = []
  let download: OnlineFetch
  const fetch: OnlineFetch = async (url, init) => {
    if (url.endsWith('/versions')) {
      return bufferResponse(200, JSON.stringify({ code: 0, data: [metadata] }))
    }
    ranges.push(init.headers.Range ?? null)
    expect(init.headers['Accept-Encoding']).toBe('identity')
    return download(url, init)
  }
  const service = (assertIdle?: () => void) =>
    createLocalRdpComponentService({
      targetBaseDir: () => target,
      downloadCacheDir: () => cache,
      versionFilePaths: () => [versionFile],
      fetch,
      env: () => ({}),
      platform: 'win32',
      arch: 'x64',
      assertIdle,
    })
  const partFiles = () =>
    fs.existsSync(cache) ? fs.readdirSync(cache).filter(name => name.endsWith('.part')) : []
  const part = () => {
    const names = partFiles()
    expect(names).toHaveLength(1)
    return path.join(cache, names[0])
  }
  const interrupted = async (prefix: number) => {
    download = async () => interruptedZipResponse(zipBytes, prefix)
    await expect(service().downloadComponent()).rejects.toThrow('local_rdp_component_network_error')
    expect(fs.readFileSync(part())).toEqual(zipBytes.subarray(0, prefix))
    expect(fs.readFileSync(existing, 'utf8')).toBe('old-component')
  }
  return {
    target,
    cache,
    existing,
    versionFile,
    metadata,
    ranges,
    service,
    partFiles,
    part,
    interrupted,
    setDownload: (fn: OnlineFetch) => {
      download = fn
    },
  }
}

describe('localRdpComponentService 固定安装包断点', () => {
  it.each([206, 200])('中断后新服务复用前缀，服务端返回 %s 时正确安装', async status => {
    const zip = await createValidBundleZip('v0.1.0')
    const f = resumeFixture(zip)
    const prefix = Math.floor(zip.length / 2)
    await f.interrupted(prefix)
    f.setDownload(async (_url, init) => {
      expect(init.headers.Range).toBe('bytes=' + prefix + '-')
      if (status === 200) return bufferResponse(200, zip, { 'content-length': String(zip.length) })
      return bufferResponse(206, zip.subarray(prefix), {
        'content-range': 'bytes ' + prefix + '-' + (zip.length - 1) + '/' + zip.length,
        'content-length': String(zip.length - prefix),
      })
    })
    const seen: number[] = []
    expect(
      (
        await f.service().downloadComponent(p => {
          if (p.phase === 'downloading') seen.push(p.loadedBytes)
        })
      ).status
    ).toBe('ready')
    expect(seen[0]).toBe(status === 206 ? prefix : 0)
    expect(seen.at(-1)).toBe(zip.length)
    expect(f.ranges).toEqual([null, 'bytes=' + prefix + '-'])
    expect(fs.readFileSync(f.existing, 'utf8')).toBe('exe-v0.1.0')
    expect(f.partFiles()).toEqual([])
  })

  it.each([200, 416, 503])('Range 被 416 拒绝时，同源仅回退一次整包：%s', async freshStatus => {
    const zip = await createValidBundleZip('v0.1.0')
    const f = resumeFixture(zip)
    const prefix = Math.floor(zip.length / 2)
    await f.interrupted(prefix)
    f.setDownload(async (_url, init) => {
      if (init.headers.Range) return bufferResponse(416, null)
      expect(fs.readFileSync(f.part())).toEqual(zip.subarray(0, prefix))
      return freshStatus === 200 ? bufferResponse(200, zip) : bufferResponse(freshStatus, null)
    })
    if (freshStatus === 200) {
      expect((await f.service().downloadComponent()).status).toBe('ready')
      expect(f.partFiles()).toEqual([])
    } else {
      await expect(f.service().downloadComponent()).rejects.toThrow(
        'local_rdp_component_network_error'
      )
      expect(fs.readFileSync(f.part())).toEqual(zip.subarray(0, prefix))
      expect(fs.readFileSync(f.existing, 'utf8')).toBe('old-component')
    }
    expect(f.ranges).toEqual([null, 'bytes=' + prefix + '-', null])
  })

  it.each(['offset', 'total', 'end', 'length', 'encoding', 'corrupt-prefix'])(
    '坏断点响应或前缀 %s 不得进入组件安装',
    async kind => {
      const zip = await createValidBundleZip('v0.1.0')
      const f = resumeFixture(zip)
      const prefix = Math.floor(zip.length / 2)
      await f.interrupted(prefix)
      if (kind === 'corrupt-prefix') fs.writeFileSync(f.part(), Buffer.alloc(prefix, 0x7f))
      f.setDownload(async () => {
        const headers: Record<string, string> = {
          'content-range': 'bytes ' + prefix + '-' + (zip.length - 1) + '/' + zip.length,
          'content-length': String(zip.length - prefix),
        }
        if (kind === 'offset')
          headers['content-range'] =
            'bytes ' + (prefix - 1) + '-' + (zip.length - 1) + '/' + zip.length
        if (kind === 'total')
          headers['content-range'] =
            'bytes ' + prefix + '-' + (zip.length - 1) + '/' + (zip.length + 1)
        if (kind === 'end')
          headers['content-range'] = 'bytes ' + prefix + '-' + (zip.length - 2) + '/' + zip.length
        if (kind === 'length') headers['content-length'] = String(zip.length - prefix - 1)
        if (kind === 'encoding') headers['content-encoding'] = 'gzip'
        return bufferResponse(206, zip.subarray(prefix), headers)
      })
      await expect(f.service().downloadComponent()).rejects.toThrow(
        'local_rdp_component_checksum_mismatch'
      )
      expect(f.partFiles()).toEqual([])
      expect(fs.readFileSync(f.existing, 'utf8')).toBe('old-component')
      f.setDownload(async () => bufferResponse(200, zip))
      expect((await f.service().downloadComponent()).status).toBe('ready')
      expect(f.ranges).toEqual([null, 'bytes=' + prefix + '-', null])
    }
  )

  it('显式取消保留已落盘前缀但不安装、不记失败，重新下载可续传', async () => {
    const zip = await createValidBundleZip('v0.1.0')
    const f = resumeFixture(zip)
    const prefix = Math.floor(zip.length / 2)
    let delivered = false
    let reached!: () => void
    const paused = new Promise<void>(resolve => {
      reached = resolve
    })
    f.setDownload(async (_url, init) => ({
      status: 200,
      headers: { get: name => (name === 'content-length' ? String(zip.length) : null) },
      body: {
        getReader: () => ({
          read: async () => {
            if (!delivered) {
              delivered = true
              return { done: false, value: new Uint8Array(zip.subarray(0, prefix)) }
            }
            reached()
            return new Promise<never>((_resolve, reject) => {
              if (init.signal.aborted) reject(new Error('已取消'))
              else
                init.signal.addEventListener('abort', () => reject(new Error('已取消')), {
                  once: true,
                })
            })
          },
          cancel: async () => undefined,
        }),
        cancel: async () => undefined,
      },
    }))
    const service = f.service()
    const pending = service.downloadComponent()
    await paused
    service.cancelDownload()
    await expect(pending).rejects.toThrow('local_rdp_component_cancelled')
    expect(service.getStatus().downloading).toBe(false)
    expect(service.getStatus().error).toBeUndefined()
    expect(fs.readFileSync(f.part())).toEqual(zip.subarray(0, prefix))
    expect(fs.readFileSync(f.existing, 'utf8')).toBe('old-component')
    f.setDownload(async () =>
      bufferResponse(206, zip.subarray(prefix), {
        'content-range': 'bytes ' + prefix + '-' + (zip.length - 1) + '/' + zip.length,
      })
    )
    expect((await f.service().downloadComponent()).status).toBe('ready')
  })

  it('新固定包身份淘汰旧断点，只清理专用缓存中的受管分片', async () => {
    const zip = await createValidBundleZip('v0.1.0')
    const f = resumeFixture(zip)
    await f.interrupted(Math.floor(zip.length / 2))
    const previous = f.part()
    const marker = path.join(f.cache, 'keep.txt')
    fs.writeFileSync(marker, 'unrelated')
    const newZip = await createValidBundleZip('v0.1.1')
    fs.writeFileSync(f.versionFile, 'v0.1.1\n')
    Object.assign(f.metadata, {
      version_no: 4,
      file_size: newZip.length,
      sha256: sha256Hex(newZip),
      change_note: 'v0.1.1',
    })
    f.setDownload(async (_url, init) => {
      expect(init.headers.Range).toBeUndefined()
      expect(fs.existsSync(previous)).toBe(false)
      expect(fs.readFileSync(marker, 'utf8')).toBe('unrelated')
      return bufferResponse(200, newZip)
    })
    expect((await f.service().downloadComponent()).installedVersion).toBe('v0.1.1')
    expect(f.partFiles()).toEqual([])
    expect(fs.readFileSync(marker, 'utf8')).toBe('unrelated')
  })

  it('已校验完整包遇到安装占用后，可在下次安装直接复用', async () => {
    const zip = await createValidBundleZip('v0.1.0')
    const f = resumeFixture(zip)
    f.setDownload(async () => bufferResponse(200, zip))
    let checks = 0
    await expect(
      f
        .service(() => {
          if (++checks === 2) throw new Error('local_session_mode_busy')
        })
        .downloadComponent()
    ).rejects.toThrow('local_session_mode_busy')
    expect(fs.readFileSync(f.part())).toEqual(zip)
    expect(fs.readFileSync(f.existing, 'utf8')).toBe('old-component')
    expect((await f.service().downloadComponent()).status).toBe('ready')
    expect(f.ranges).toEqual([null])
    expect(f.partFiles()).toEqual([])
  })

  it('内部清单不合格的完整安装包不留在持久缓存中', async () => {
    const zip = await createValidBundleZip('v0.1.0', { 'unexpected.txt': 'bad' })
    const f = resumeFixture(zip)
    f.setDownload(async () => bufferResponse(200, zip))
    await expect(f.service().downloadComponent()).rejects.toThrow(
      'local_rdp_component_invalid_package'
    )
    expect(f.partFiles()).toEqual([])
    expect(fs.readFileSync(f.existing, 'utf8')).toBe('old-component')
  })

  it('缓存分片若是其他文件的硬链接，拒绝写入且原组件及文件不变', async () => {
    const zip = await createValidBundleZip('v0.1.0')
    const f = resumeFixture(zip)
    const prefix = Math.floor(zip.length / 2)
    await f.interrupted(prefix)
    const part = f.part()
    const other = path.join(f.cache, 'unrelated.bin')
    fs.renameSync(part, other)
    fs.linkSync(other, part)
    f.setDownload(async () => bufferResponse(200, zip))
    await expect(f.service().downloadComponent()).rejects.toThrow(
      'local_rdp_component_install_failed'
    )
    expect(f.ranges).toEqual([null])
    expect(fs.readFileSync(other)).toEqual(zip.subarray(0, prefix))
    expect(fs.readFileSync(f.existing, 'utf8')).toBe('old-component')
  })
})
