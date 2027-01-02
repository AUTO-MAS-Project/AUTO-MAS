/**
 * 本地多用户 RDP 组件（local-rdp 预览客户端 + rdp-wrapper）按需下载、校验与原子安装。
 *
 * - 精确钉扎版本：读取 `res/local-rdp-version.txt`（打包兜底为 `resources/local-rdp-version.txt`），
 *   通过自建 data 站（`data.auto-mas.top`）`/files/auto-mas/Resource/local-rdp/versions` 按
 *   `change_note` 精确匹配目标版本并校验 SHA-256 与文件大小。
 * - 落盘目录沿用现有路径：正式版为 `<appRoot>/resources/`，源码开发态为 `frontend/build-native/`。
 * - 支持开发端标记：环境变量 `AUTO_MAS_LOCAL_RDP_DEV=1` 或目录标记文件 `.local-rdp-dev` /
 *   `local-rdp/.dev` 存在时，拒绝从远端覆盖本地开发构建。
 */

import * as crypto from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { crc32 } from 'node:zlib'
import { openPromise, type ZipFile } from 'yauzl'
import { getLogger } from './logger'
import type { OnlineFetch, OnlineResponseLike } from './onlineAppearanceService'
import type { LocalRdpComponentProgress, LocalRdpComponentStatus } from './localRdpProtocol'

const logger = getLogger('本地RDP组件')

export const LOCAL_RDP_DATA_DEFAULTS = {
  baseUrl: 'https://data.auto-mas.top/api/v1',
  projectKey: 'auto-mas',
  categoryKey: 'Resource',
  fileKey: 'local-rdp',
  metadataBytes: 1024 * 1024,
  metadataTimeoutMs: 15_000,
  downloadIdleTimeoutMs: 30_000,
  /** 与 data.auto-mas.top auto-mas/Resource 分类上限一致（50 MiB）。 */
  maxArchiveBytes: 50 * 1024 * 1024,
  maxExtractedBytes: 200 * 1024 * 1024,
  maxManifestBytes: 512 * 1024,
} as const

export const LOCAL_RDP_VERSION_PATTERN = /^v\d+(\.\d+)*([-+][0-9A-Za-z.-]+)?$/
export const LOCAL_RDP_DEV_ENV = 'AUTO_MAS_LOCAL_RDP_DEV'
export const LOCAL_RDP_DEV_MARKER_FILE = '.local-rdp-dev'
export const LOCAL_RDP_MANIFEST_FILE = 'local-rdp-manifest.json'

const REQUIRED_LOCAL_RDP_FILES = ['auto-mas-local-rdp.exe', 'ycn_rdp.dll'] as const
const REQUIRED_WRAPPER_FILES = [
  'rdpwrap.dll',
  'rdpwrap.ini',
  'LICENSE.txt',
  'manifest.json',
] as const
const SHA256_HEX = /^[0-9a-f]{64}$/i
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308])
const MAX_REDIRECTS = 5
const MAX_ENTRY_PATH_LENGTH = 240
const WINDOWS_DEVICE_NAME = /^(?:con|prn|aux|nul|clock\$|com[1-9]|lpt[1-9])(?:\..*)?$/i
const ZIP_OPTIONS = { lazyEntries: true, validateEntrySizes: true, strictFileNames: true } as const

export class LocalRdpComponentError extends Error {
  readonly code: string
  readonly detail?: string

  constructor(code: string, detail?: string) {
    // Electron IPC 只透传 Error.message；保持 message 为机器错误码，供前端 i18n 映射。
    super(code)
    this.name = 'LocalRdpComponentError'
    this.code = code
    this.detail = detail
  }
}

interface RemoteVersionEntry {
  versionNo: number
  fileSize: number
  sha256: string
  changeNote: string
}

interface BundleManifest {
  schemaVersion: 1
  version: string
  architecture: 'x64'
  files: Record<string, string>
}

export interface LocalRdpComponentServiceOptions {
  /** 解析组件落盘基目录（其下存放 `local-rdp/`、`rdp-wrapper/` 与清单）。 */
  targetBaseDir: () => string
  /** 当前 Electron 用户数据目录下的专用安装包缓存；不与其他 Windows 用户共享。 */
  downloadCacheDir?: () => string
  /** 返回按优先级排列的 `local-rdp-version.txt` 候选路径。 */
  versionFilePaths: () => string[]
  /** 注入 HTTP 请求实现（不自动跟随重定向）；正式环境使用 `createNetRequestFetch(net)`。 */
  fetch: OnlineFetch
  /** 覆盖环境变量来源，默认 `process.env`。 */
  env?: () => NodeJS.ProcessEnv
  /** 覆盖平台/架构判断，默认当前进程。 */
  platform?: string
  arch?: string
  /** 覆盖 data 站 API 基址（用于测试）。 */
  baseUrl?: string
  metadataTimeoutMs?: number
  downloadIdleTimeoutMs?: number
  /** 安装前校验是否允许替换（例如存在活动预览/系统操作时拒绝）。 */
  assertIdle?: () => Promise<void> | void
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isTruthyFlag(value: string | undefined): boolean {
  if (!value) return false
  const normalized = value.trim().toLowerCase()
  return normalized === '1' || normalized === 'true' || normalized === 'yes'
}

function isRegularFile(filePath: string): boolean {
  try {
    const stat = fs.lstatSync(filePath)
    return stat.isFile() && !stat.isSymbolicLink()
  } catch {
    return false
  }
}

function removeQuietly(targetPath: string): void {
  try {
    fs.rmSync(targetPath, { recursive: true, force: true, maxRetries: 3 })
  } catch {
    // 清理临时/备份失败不影响主流程；下次安装会继续清理。
  }
}

function ensureWithinRoot(root: string, candidate: string): string {
  const resolvedRoot = path.resolve(root)
  const resolvedCandidate = path.resolve(candidate)
  if (
    resolvedCandidate !== resolvedRoot &&
    !resolvedCandidate.startsWith(`${resolvedRoot}${path.sep}`)
  ) {
    throw new LocalRdpComponentError('local_rdp_component_invalid_package', '压缩包路径越界')
  }
  return resolvedCandidate
}

function assertNoReparsePoint(base: string, target: string): void {
  const resolvedBase = path.resolve(base)
  let current = path.resolve(target)
  while (true) {
    if (fs.existsSync(current) && fs.lstatSync(current).isSymbolicLink()) {
      throw new LocalRdpComponentError(
        'local_rdp_component_install_failed',
        '组件目录不允许符号链接或目录联接'
      )
    }
    if (current === resolvedBase) break
    const parent = path.dirname(current)
    if (parent === current) break
    current = parent
  }
}

function validateZipEntryName(rawName: string): string {
  if (
    !rawName ||
    rawName.length > MAX_ENTRY_PATH_LENGTH ||
    rawName.includes('\u0000') ||
    rawName.includes('\\') ||
    rawName.startsWith('/') ||
    rawName.startsWith('//') ||
    /^[a-z]:/i.test(rawName)
  ) {
    throw new LocalRdpComponentError('local_rdp_component_invalid_package', '压缩包包含无效路径')
  }
  const segments = rawName.split('/')
  if (
    segments.some(
      segment =>
        segment === '' ||
        segment === '.' ||
        segment === '..' ||
        /[<>:"|?*]/.test(segment) ||
        /[. ]$/.test(segment) ||
        WINDOWS_DEVICE_NAME.test(segment)
    )
  ) {
    throw new LocalRdpComponentError('local_rdp_component_invalid_package', '压缩包包含非法文件名')
  }
  if (
    rawName !== 'manifest.json' &&
    !rawName.startsWith('local-rdp/') &&
    !rawName.startsWith('rdp-wrapper/')
  ) {
    throw new LocalRdpComponentError('local_rdp_component_invalid_package', '压缩包包含未声明目录')
  }
  return rawName
}

function hashFileSync(filePath: string): string {
  const hash = crypto.createHash('sha256')
  const fd = fs.openSync(filePath, 'r')
  try {
    const buffer = Buffer.allocUnsafe(256 * 1024)
    for (;;) {
      const bytesRead = fs.readSync(fd, buffer, 0, buffer.length, null)
      if (bytesRead <= 0) break
      hash.update(buffer.subarray(0, bytesRead))
    }
  } finally {
    fs.closeSync(fd)
  }
  return hash.digest('hex')
}

function parseBundleManifest(raw: string): BundleManifest | null {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw.replace(/^\uFEFF/, ''))
  } catch {
    return null
  }
  if (
    !isPlainObject(parsed) ||
    parsed.schemaVersion !== 1 ||
    parsed.architecture !== 'x64' ||
    typeof parsed.version !== 'string' ||
    !LOCAL_RDP_VERSION_PATTERN.test(parsed.version.trim()) ||
    !isPlainObject(parsed.files)
  ) {
    return null
  }
  const files: Record<string, string> = {}
  for (const [key, value] of Object.entries(parsed.files)) {
    if (typeof value !== 'string' || !SHA256_HEX.test(value)) return null
    try {
      const normalized = validateZipEntryName(key)
      if (normalized === 'manifest.json') return null
      files[normalized] = value.toLowerCase()
    } catch {
      return null
    }
  }
  return {
    schemaVersion: 1,
    version: parsed.version.trim(),
    architecture: 'x64',
    files,
  }
}

export function detectLocalRdpDevLock(
  targetBaseDir: string,
  env: NodeJS.ProcessEnv = process.env
): { locked: boolean; reason?: 'env' | 'file' } {
  if (isTruthyFlag(env[LOCAL_RDP_DEV_ENV])) {
    return { locked: true, reason: 'env' }
  }
  if (
    fs.existsSync(path.join(targetBaseDir, LOCAL_RDP_DEV_MARKER_FILE)) ||
    fs.existsSync(path.join(targetBaseDir, 'local-rdp', '.dev'))
  ) {
    return { locked: true, reason: 'file' }
  }
  return { locked: false }
}

async function renameWithRetry(from: string, to: string): Promise<void> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      await fs.promises.rename(from, to)
      return
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code
      if (attempt >= 4 || !code || !['EPERM', 'EBUSY', 'EACCES'].includes(code)) {
        throw error
      }
      await new Promise(resolve => setTimeout(resolve, 120 * (attempt + 1)))
    }
  }
}

export function createLocalRdpComponentService(options: LocalRdpComponentServiceOptions) {
  const platform = options.platform ?? process.platform
  const arch = options.arch ?? process.arch
  const supported = platform === 'win32' && arch === 'x64'
  const envProvider = options.env ?? (() => process.env)
  const metadataTimeoutMs = options.metadataTimeoutMs ?? LOCAL_RDP_DATA_DEFAULTS.metadataTimeoutMs
  const downloadIdleTimeoutMs =
    options.downloadIdleTimeoutMs ?? LOCAL_RDP_DATA_DEFAULTS.downloadIdleTimeoutMs

  let activeDownload: {
    promise: Promise<LocalRdpComponentStatus>
    abort: AbortController
    progress?: LocalRdpComponentProgress
    listeners: Set<(progress: LocalRdpComponentProgress) => void>
  } | null = null
  let lastError: string | undefined

  const setActiveProgress = (abort: AbortController, progress: LocalRdpComponentProgress): void => {
    if (activeDownload && activeDownload.abort === abort) {
      activeDownload.progress = progress
      for (const listener of activeDownload.listeners) {
        listener(progress)
      }
    }
  }

  const clearActiveDownload = (abort: AbortController): void => {
    if (activeDownload && activeDownload.abort === abort) {
      activeDownload = null
    }
  }

  const getBaseUrl = (): string => {
    const raw = (options.baseUrl ?? envProvider().AUTO_MAS_LOCAL_RDP_DATA_API ?? '').trim()
    return (raw || LOCAL_RDP_DATA_DEFAULTS.baseUrl).replace(/\/+$/, '')
  }

  const readRequiredVersion = (): string | null => {
    for (const candidate of options.versionFilePaths()) {
      if (!candidate) continue
      try {
        if (!isRegularFile(candidate)) continue
        const version = fs.readFileSync(candidate, 'utf8').trim()
        if (LOCAL_RDP_VERSION_PATTERN.test(version)) return version
      } catch {
        // 读取单个候选失败时继续尝试后续兜底路径。
      }
    }
    return null
  }

  const inspectDisk = (): {
    requiredVersion: string | null
    installedVersion: string | null
    devLocked: boolean
    devReason?: 'env' | 'file'
    localRdpReady: boolean
    rdpWrapperReady: boolean
    filesReady: boolean
  } => {
    const targetBaseDir = options.targetBaseDir()
    const requiredVersion = readRequiredVersion()
    const dev = detectLocalRdpDevLock(targetBaseDir, envProvider())
    const localRdpDir = path.join(targetBaseDir, 'local-rdp')
    const wrapperDir = path.join(targetBaseDir, 'rdp-wrapper')
    let manifest: BundleManifest | null = null
    const manifestPath = path.join(targetBaseDir, LOCAL_RDP_MANIFEST_FILE)
    if (isRegularFile(manifestPath)) {
      try {
        const stat = fs.statSync(manifestPath)
        if (stat.size <= LOCAL_RDP_DATA_DEFAULTS.maxManifestBytes) {
          manifest = parseBundleManifest(fs.readFileSync(manifestPath, 'utf8'))
        }
      } catch {
        manifest = null
      }
    }
    const manifestFiles = manifest ? Object.keys(manifest.files) : []
    const localRdpManifestFiles = manifestFiles.filter(rel => rel.startsWith('local-rdp/'))
    const wrapperManifestFiles = manifestFiles.filter(rel => rel.startsWith('rdp-wrapper/'))
    // 除核心入口外，还按安装清单核验全部依赖文件（如 freerdp3.dll），避免缺 DLL 时仍误报就绪。
    const localRdpReady =
      REQUIRED_LOCAL_RDP_FILES.every(file => isRegularFile(path.join(localRdpDir, file))) &&
      localRdpManifestFiles.every(rel => isRegularFile(path.join(targetBaseDir, ...rel.split('/'))))
    const rdpWrapperReady =
      REQUIRED_WRAPPER_FILES.every(file => isRegularFile(path.join(wrapperDir, file))) &&
      wrapperManifestFiles.every(rel => isRegularFile(path.join(targetBaseDir, ...rel.split('/'))))
    const installedVersion = manifest ? manifest.version : null
    return {
      requiredVersion,
      installedVersion,
      devLocked: dev.locked,
      ...(dev.reason ? { devReason: dev.reason } : {}),
      localRdpReady,
      rdpWrapperReady,
      filesReady: localRdpReady && rdpWrapperReady,
    }
  }

  const getStatus = (): LocalRdpComponentStatus => {
    const disk = inspectDisk()
    let status: LocalRdpComponentStatus['status']
    if (!supported) {
      status = 'unsupported'
    } else if (disk.devLocked) {
      status = 'dev'
    } else if (!disk.filesReady) {
      status = 'missing'
    } else if (disk.requiredVersion !== null && disk.installedVersion !== disk.requiredVersion) {
      status = 'outdated'
    } else {
      status = 'ready'
    }
    return {
      status,
      requiredVersion: disk.requiredVersion,
      installedVersion: disk.installedVersion,
      devLocked: disk.devLocked,
      ...(disk.devReason ? { devReason: disk.devReason } : {}),
      filesReady: disk.filesReady,
      localRdpReady: disk.localRdpReady,
      rdpWrapperReady: disk.rdpWrapperReady,
      downloading: activeDownload !== null,
      ...(activeDownload?.progress ? { progress: activeDownload.progress } : {}),
      ...(lastError ? { error: lastError } : {}),
    }
  }

  const cancelBody = (response: OnlineResponseLike | undefined): void => {
    try {
      void response?.body?.cancel?.().catch(() => undefined)
    } catch {
      // 忽略关闭响应流时的二次错误。
    }
  }

  const fetchFollowingRedirects = async (
    url: string,
    init: { signal: AbortSignal; headers: Record<string, string> },
    baseIsHttps: boolean,
    isCancelled: () => boolean
  ): Promise<OnlineResponseLike> => {
    let current = url
    for (let hops = 0; ; hops += 1) {
      let response: OnlineResponseLike
      try {
        response = await options.fetch(current, { ...init, redirect: 'manual' })
      } catch {
        if (isCancelled()) {
          throw new LocalRdpComponentError('local_rdp_component_cancelled')
        }
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      if (!REDIRECT_STATUSES.has(response.status)) return response
      cancelBody(response)
      const location = response.headers.get('location')
      let next: URL
      try {
        if (!location) throw new Error('missing location')
        next = new URL(location, current)
      } catch {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      if (next.protocol !== 'https:' && (baseIsHttps || next.protocol !== 'http:')) {
        logger.warn(`拒绝不安全的组件下载重定向: ${current} -> ${next.toString()}`)
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      if (hops >= MAX_REDIRECTS) {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      current = next.toString()
    }
  }

  const fetchVersions = async (
    baseUrl: string,
    signal: AbortSignal
  ): Promise<RemoteVersionEntry[]> => {
    const baseIsHttps = baseUrl.startsWith('https://')
    const url = `${baseUrl}/files/${encodeURIComponent(LOCAL_RDP_DATA_DEFAULTS.projectKey)}/${encodeURIComponent(
      LOCAL_RDP_DATA_DEFAULTS.categoryKey
    )}/${encodeURIComponent(LOCAL_RDP_DATA_DEFAULTS.fileKey)}/versions`

    const timeout = new AbortController()
    const timer = setTimeout(() => timeout.abort(), metadataTimeoutMs)
    const combined = AbortSignal.any([signal, timeout.signal])
    let response: OnlineResponseLike | undefined
    try {
      response = await fetchFollowingRedirects(
        url,
        { signal: combined, headers: { Accept: 'application/json' } },
        baseIsHttps,
        () => signal.aborted
      )
      if (response.status === 404) {
        throw new LocalRdpComponentError('local_rdp_component_version_not_found')
      }
      if (response.status !== 200 || !response.body) {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      const reader = response.body.getReader()
      const chunks: Buffer[] = []
      let total = 0
      for (;;) {
        let chunk: { done: boolean; value?: Uint8Array }
        try {
          chunk = await reader.read()
        } catch {
          if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
          throw new LocalRdpComponentError('local_rdp_component_network_error')
        }
        if (chunk.done) break
        if (!chunk.value) continue
        total += chunk.value.byteLength
        if (total > LOCAL_RDP_DATA_DEFAULTS.metadataBytes) {
          void reader.cancel().catch(() => undefined)
          throw new LocalRdpComponentError('local_rdp_component_network_error')
        }
        chunks.push(Buffer.from(chunk.value))
      }
      let envelope: unknown
      try {
        envelope = JSON.parse(
          Buffer.concat(chunks)
            .toString('utf8')
            .replace(/^\uFEFF/, '')
        )
      } catch {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      if (!isPlainObject(envelope) || envelope.code !== 0 || !Array.isArray(envelope.data)) {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      const versions: RemoteVersionEntry[] = []
      for (const item of envelope.data) {
        if (!isPlainObject(item)) continue
        const versionNo = item.version_no
        const fileSize = item.file_size
        const sha256 = item.sha256
        const changeNote = typeof item.change_note === 'string' ? item.change_note.trim() : ''
        if (
          typeof versionNo !== 'number' ||
          !Number.isSafeInteger(versionNo) ||
          versionNo <= 0 ||
          typeof fileSize !== 'number' ||
          !Number.isSafeInteger(fileSize) ||
          fileSize <= 0 ||
          fileSize > LOCAL_RDP_DATA_DEFAULTS.maxArchiveBytes ||
          typeof sha256 !== 'string' ||
          !SHA256_HEX.test(sha256)
        ) {
          continue
        }
        versions.push({
          versionNo,
          fileSize,
          sha256: sha256.toLowerCase(),
          changeNote,
        })
      }
      return versions.sort((a, b) => b.versionNo - a.versionNo)
    } catch (error) {
      cancelBody(response)
      if (error instanceof LocalRdpComponentError) throw error
      if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
      throw new LocalRdpComponentError('local_rdp_component_network_error')
    } finally {
      clearTimeout(timer)
    }
  }

  const discardCachedArchive = (file: string): void => {
    try {
      fs.unlinkSync(file)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
        logger.warn('本地 RDP 组件安装包缓存未能清理')
      }
    }
  }

  const cachedArchivePath = (entry: RemoteVersionEntry): string | undefined => {
    const root = options.downloadCacheDir?.()
    if (!root) return undefined
    fs.mkdirSync(root, { recursive: true })
    assertNoReparsePoint(root, root)
    // 仅复用已重新获取的官方版本编号、可信大小和摘要完全一致的资源；不保存下载 URL。
    const key = crypto
      .createHash('sha256')
      .update(JSON.stringify([entry.versionNo, entry.fileSize, entry.sha256]))
      .digest('hex')
    const name = key + '.part'
    const part = ensureWithinRoot(root, path.join(root, name))
    assertNoReparsePoint(root, part)
    for (const old of fs.readdirSync(root, { withFileTypes: true })) {
      if (old.name !== name && old.isFile() && /^[0-9a-f]{64}\.part$/.test(old.name)) {
        discardCachedArchive(path.join(root, old.name))
      }
    }
    return part
  }

  const downloadArchive = async (
    baseUrl: string,
    entry: RemoteVersionEntry,
    partPath: string,
    signal: AbortSignal,
    onProgress: (loadedBytes: number, totalBytes: number, bytesPerSecond?: number) => void,
    resume: boolean
  ): Promise<void> => {
    const baseIsHttps = baseUrl.startsWith('https://')
    const url = `${baseUrl}/files/${encodeURIComponent(LOCAL_RDP_DATA_DEFAULTS.projectKey)}/${encodeURIComponent(
      LOCAL_RDP_DATA_DEFAULTS.categoryKey
    )}/${encodeURIComponent(LOCAL_RDP_DATA_DEFAULTS.fileKey)}/download?version_no=${encodeURIComponent(
      String(entry.versionNo)
    )}`

    const idle = new AbortController()
    let timer: NodeJS.Timeout | undefined
    const arm = (): void => {
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => idle.abort(), downloadIdleTimeoutMs)
    }
    const combined = AbortSignal.any([signal, idle.signal])
    let response: OnlineResponseLike | undefined
    let handle: fs.promises.FileHandle | undefined
    let previous = 0
    if (resume) {
      const existing = fs.lstatSync(partPath, { throwIfNoEntry: false })
      if (existing) {
        if (!existing.isFile() || existing.isSymbolicLink() || existing.nlink !== 1) {
          throw new LocalRdpComponentError(
            'local_rdp_component_install_failed',
            '安装包缓存不是独立普通文件'
          )
        }
        if (existing.size === entry.fileSize && hashFileSync(partPath) === entry.sha256) {
          if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
          onProgress(entry.fileSize, entry.fileSize, 0)
          return
        }
        if (existing.size >= entry.fileSize) {
          discardCachedArchive(partPath)
        } else {
          previous = existing.size
        }
      }
    }
    const headers: Record<string, string> = { Accept: 'application/octet-stream' }
    if (resume) {
      headers['Accept-Encoding'] = 'identity'
      if (previous > 0) headers.Range = 'bytes=' + previous + '-'
    }
    arm()
    try {
      response = await fetchFollowingRedirects(
        url,
        { signal: combined, headers },
        baseIsHttps,
        () => signal.aborted
      )
      if (resume && headers.Range && response.status === 416) {
        // 当前下载源明确拒绝范围时退回一次整包；新响应校验通过前保留已有前缀。
        cancelBody(response)
        delete headers.Range
        arm()
        response = await fetchFollowingRedirects(
          url,
          { signal: combined, headers },
          baseIsHttps,
          () => signal.aborted
        )
      }
      if (response.status === 404) {
        throw new LocalRdpComponentError('local_rdp_component_version_not_found')
      }
      if ((response.status !== 200 && !(resume && response.status === 206)) || !response.body) {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      const offset = response.status === 206 && headers.Range ? previous : 0
      const declared = response.headers.get('content-length')
      if (
        declared !== null &&
        /^\d+$/.test(declared.trim()) &&
        Number(declared) > LOCAL_RDP_DATA_DEFAULTS.maxArchiveBytes
      ) {
        throw new LocalRdpComponentError('local_rdp_component_checksum_mismatch')
      }
      if (resume) {
        const encoding = response.headers.get('content-encoding')
        if (
          (encoding && encoding.trim().toLowerCase() !== 'identity') ||
          (response.status === 206 &&
            response.headers.get('content-range') !==
              'bytes ' + offset + '-' + (entry.fileSize - 1) + '/' + entry.fileSize) ||
          (declared !== null &&
            (!/^\d+$/.test(declared.trim()) || Number(declared) !== entry.fileSize - offset))
        ) {
          throw new LocalRdpComponentError('local_rdp_component_checksum_mismatch')
        }
      }
      const reader = response.body.getReader()
      fs.mkdirSync(path.dirname(partPath), { recursive: true })
      const hash = crypto.createHash('sha256')
      if (offset > 0) {
        for await (const chunk of fs.createReadStream(partPath, { signal: combined })) {
          hash.update(chunk)
        }
      }
      if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
      handle = await fs.promises.open(partPath, offset > 0 ? 'a' : resume ? 'w' : 'wx')
      let bytes = offset
      let lastReportAt = Date.now()
      let lastReportBytes = offset
      onProgress(bytes, entry.fileSize, 0)
      for (;;) {
        let chunk: { done: boolean; value?: Uint8Array }
        try {
          chunk = await reader.read()
        } catch {
          if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
          throw new LocalRdpComponentError('local_rdp_component_network_error')
        }
        if (chunk.done) break
        arm()
        if (!chunk.value || chunk.value.byteLength === 0) continue
        bytes += chunk.value.byteLength
        if (bytes > entry.fileSize || bytes > LOCAL_RDP_DATA_DEFAULTS.maxArchiveBytes) {
          void reader.cancel().catch(() => undefined)
          throw new LocalRdpComponentError('local_rdp_component_checksum_mismatch')
        }
        const written = await handle.write(chunk.value)
        if (written.bytesWritten !== chunk.value.byteLength) {
          throw new LocalRdpComponentError('local_rdp_component_checksum_mismatch')
        }
        hash.update(chunk.value)
        const now = Date.now()
        const elapsedMs = now - lastReportAt
        if (elapsedMs >= 150) {
          const speed = Math.round(((bytes - lastReportBytes) * 1000) / elapsedMs)
          onProgress(bytes, entry.fileSize, speed)
          lastReportAt = now
          lastReportBytes = bytes
        }
      }
      await handle.close()
      handle = undefined
      if (resume && bytes < entry.fileSize) {
        throw new LocalRdpComponentError('local_rdp_component_network_error')
      }
      if (
        bytes !== entry.fileSize ||
        fs.statSync(partPath).size !== entry.fileSize ||
        hash.digest('hex') !== entry.sha256
      ) {
        throw new LocalRdpComponentError('local_rdp_component_checksum_mismatch')
      }
      onProgress(bytes, entry.fileSize, 0)
    } catch (error) {
      cancelBody(response)
      if (handle) {
        try {
          await handle.close()
        } catch {
          // 忽略关闭失败
        }
      }
      if (
        !resume ||
        !(
          signal.aborted ||
          (error instanceof LocalRdpComponentError &&
            ['local_rdp_component_cancelled', 'local_rdp_component_network_error'].includes(
              error.code
            ))
        )
      ) {
        if (resume) discardCachedArchive(partPath)
        else removeQuietly(partPath)
      }
      if (error instanceof LocalRdpComponentError) throw error
      if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
      throw new LocalRdpComponentError('local_rdp_component_network_error')
    } finally {
      if (timer) clearTimeout(timer)
    }
  }

  const extractAndVerifyArchive = async (
    zipPath: string,
    extractDir: string,
    expectedVersion: string,
    signal: AbortSignal
  ): Promise<BundleManifest> => {
    let zip: ZipFile | undefined
    const seen = new Set<string>()
    let totalWritten = 0
    try {
      zip = await openPromise(zipPath, ZIP_OPTIONS)
      for await (const entry of zip.eachEntry()) {
        if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
        const isDir = entry.fileName.endsWith('/')
        const cleanName = entry.fileName.replace(/\/$/, '')
        if (!cleanName) continue
        if (isDir) {
          if (cleanName !== 'local-rdp' && cleanName !== 'rdp-wrapper') {
            validateZipEntryName(cleanName)
          }
          continue
        }
        const name = validateZipEntryName(cleanName)
        if (((entry.externalFileAttributes >>> 16) & 0xf000) === 0xa000) {
          throw new LocalRdpComponentError(
            'local_rdp_component_invalid_package',
            '压缩包不允许符号链接'
          )
        }
        const key = name.toLowerCase()
        if (seen.has(key)) {
          throw new LocalRdpComponentError(
            'local_rdp_component_invalid_package',
            '压缩包包含重复文件'
          )
        }
        seen.add(key)
        if (
          !Number.isSafeInteger(entry.uncompressedSize) ||
          entry.uncompressedSize < 0 ||
          totalWritten + entry.uncompressedSize > LOCAL_RDP_DATA_DEFAULTS.maxExtractedBytes
        ) {
          throw new LocalRdpComponentError(
            'local_rdp_component_invalid_package',
            '压缩包解压体积超限'
          )
        }
        if (
          name === 'manifest.json' &&
          entry.uncompressedSize > LOCAL_RDP_DATA_DEFAULTS.maxManifestBytes
        ) {
          throw new LocalRdpComponentError('local_rdp_component_invalid_package', '组件清单过大')
        }
        const destination = ensureWithinRoot(extractDir, path.join(extractDir, ...name.split('/')))
        await fs.promises.mkdir(path.dirname(destination), { recursive: true })
        let checksum = 0
        let entryBytes = 0
        const meter = new Transform({
          transform(chunk: Buffer, _encoding, callback) {
            if (signal.aborted) {
              callback(new LocalRdpComponentError('local_rdp_component_cancelled'))
              return
            }
            totalWritten += chunk.length
            entryBytes += chunk.length
            if (totalWritten > LOCAL_RDP_DATA_DEFAULTS.maxExtractedBytes) {
              callback(
                new LocalRdpComponentError(
                  'local_rdp_component_invalid_package',
                  '压缩包解压体积超限'
                )
              )
              return
            }
            checksum = crc32(chunk, checksum)
            callback(null, chunk)
          },
        })
        await pipeline(
          await zip.openReadStreamPromise(entry),
          meter,
          fs.createWriteStream(destination, { flags: 'wx' })
        )
        if (entryBytes !== entry.uncompressedSize || checksum !== entry.crc32) {
          throw new LocalRdpComponentError(
            'local_rdp_component_checksum_mismatch',
            `文件 CRC 校验失败：${name}`
          )
        }
      }
    } catch (error) {
      if (error instanceof LocalRdpComponentError) throw error
      if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
      throw new LocalRdpComponentError('local_rdp_component_invalid_package')
    } finally {
      zip?.close()
    }

    const manifestPath = path.join(extractDir, 'manifest.json')
    if (!isRegularFile(manifestPath)) {
      throw new LocalRdpComponentError('local_rdp_component_invalid_package', '缺少 manifest.json')
    }
    const manifest = parseBundleManifest(fs.readFileSync(manifestPath, 'utf8'))
    if (!manifest || manifest.version !== expectedVersion) {
      throw new LocalRdpComponentError('local_rdp_component_invalid_package', '组件清单版本不匹配')
    }

    const requiredEntries = [
      ...REQUIRED_LOCAL_RDP_FILES.map(file => `local-rdp/${file}`),
      ...REQUIRED_WRAPPER_FILES.map(file => `rdp-wrapper/${file}`),
    ]
    for (const required of requiredEntries) {
      if (!(required in manifest.files)) {
        throw new LocalRdpComponentError(
          'local_rdp_component_invalid_package',
          `组件清单缺少必需文件：${required}`
        )
      }
    }

    const declaredKeys = new Set(Object.keys(manifest.files).map(file => file.toLowerCase()))
    for (const key of seen) {
      if (key !== 'manifest.json' && !declaredKeys.has(key)) {
        throw new LocalRdpComponentError(
          'local_rdp_component_invalid_package',
          `压缩包包含未声明文件：${key}`
        )
      }
    }

    for (const [relPath, expectedHash] of Object.entries(manifest.files)) {
      if (signal.aborted) throw new LocalRdpComponentError('local_rdp_component_cancelled')
      const fullPath = ensureWithinRoot(extractDir, path.join(extractDir, ...relPath.split('/')))
      if (!isRegularFile(fullPath) || hashFileSync(fullPath) !== expectedHash) {
        throw new LocalRdpComponentError(
          'local_rdp_component_checksum_mismatch',
          `文件 SHA-256 校验失败：${relPath}`
        )
      }
    }

    return manifest
  }

  const installStaged = async (targetBaseDir: string, extractDir: string): Promise<void> => {
    if (detectLocalRdpDevLock(targetBaseDir, envProvider()).locked) {
      throw new LocalRdpComponentError('local_rdp_dev_locked')
    }
    await fs.promises.mkdir(targetBaseDir, { recursive: true })
    assertNoReparsePoint(targetBaseDir, targetBaseDir)

    const token = crypto.randomUUID()
    const entries = [
      {
        source: path.join(extractDir, 'local-rdp'),
        target: path.join(targetBaseDir, 'local-rdp'),
        backup: path.join(targetBaseDir, `.local-rdp-backup-${token}`),
      },
      {
        source: path.join(extractDir, 'rdp-wrapper'),
        target: path.join(targetBaseDir, 'rdp-wrapper'),
        backup: path.join(targetBaseDir, `.rdp-wrapper-backup-${token}`),
      },
      {
        source: path.join(extractDir, 'manifest.json'),
        target: path.join(targetBaseDir, LOCAL_RDP_MANIFEST_FILE),
        backup: path.join(targetBaseDir, `.local-rdp-manifest-backup-${token}`),
      },
    ]

    for (const item of entries) {
      if (fs.existsSync(item.target)) {
        assertNoReparsePoint(targetBaseDir, item.target)
      }
    }

    const backedUp: typeof entries = []
    const installed: typeof entries = []
    try {
      for (const item of entries) {
        if (fs.existsSync(item.target)) {
          await renameWithRetry(item.target, item.backup)
          backedUp.push(item)
        }
      }
      for (const item of entries) {
        await renameWithRetry(item.source, item.target)
        installed.push(item)
      }
    } catch (error) {
      logger.error('替换本地 RDP 组件目录失败，开始回滚', error)
      for (const item of [...installed].reverse()) {
        removeQuietly(item.target)
      }
      for (const item of [...backedUp].reverse()) {
        if (fs.existsSync(item.backup) && !fs.existsSync(item.target)) {
          try {
            await renameWithRetry(item.backup, item.target)
          } catch (rollbackError) {
            logger.error(`回滚本地 RDP 组件备份失败: ${item.target}`, rollbackError)
          }
        }
      }
      throw new LocalRdpComponentError('local_rdp_component_install_failed')
    }

    for (const item of backedUp) {
      removeQuietly(item.backup)
    }
  }

  const downloadComponent = (
    onProgress?: (progress: LocalRdpComponentProgress) => void
  ): Promise<LocalRdpComponentStatus> => {
    if (!supported) {
      return Promise.reject(new LocalRdpComponentError('local_preview_unavailable'))
    }
    if (activeDownload) {
      if (onProgress) activeDownload.listeners.add(onProgress)
      return activeDownload.promise
    }
    const initial = inspectDisk()
    if (initial.devLocked) {
      return Promise.reject(new LocalRdpComponentError('local_rdp_dev_locked'))
    }
    if (!initial.requiredVersion) {
      return Promise.reject(new LocalRdpComponentError('local_rdp_version_unavailable'))
    }

    const requiredVersion = initial.requiredVersion
    const targetBaseDir = options.targetBaseDir()
    const abort = new AbortController()
    const listeners = new Set<(progress: LocalRdpComponentProgress) => void>()
    if (onProgress) listeners.add(onProgress)
    const report = (progress: LocalRdpComponentProgress): void => {
      setActiveProgress(abort, progress)
    }

    const runAssertIdle = async (): Promise<void> => {
      if (abort.signal.aborted) {
        throw new LocalRdpComponentError('local_rdp_component_cancelled')
      }
      try {
        await options.assertIdle?.()
      } catch (error) {
        if (error instanceof LocalRdpComponentError) {
          throw error
        }
        const message = error instanceof Error ? error.message : ''
        if (/^[a-z][a-z0-9_]+$/.test(message)) {
          throw new LocalRdpComponentError(message)
        }
        throw error
      }
      if (abort.signal.aborted) {
        throw new LocalRdpComponentError('local_rdp_component_cancelled')
      }
    }

    lastError = undefined
    // 在首次 await 之前同步占用单飞槽位，避免 assertIdle 异步空窗期间并发触发多份下载与覆盖安装。
    const run = Promise.resolve().then(async (): Promise<LocalRdpComponentStatus> => {
      const stagingRoot = path.join(targetBaseDir, `.local-rdp-staging-${crypto.randomUUID()}`)
      let partPath = path.join(stagingRoot, 'bundle.zip.part')
      let cached = false
      const extractDir = path.join(stagingRoot, 'extract')
      try {
        await runAssertIdle()
        const baseUrl = getBaseUrl()
        report({
          phase: 'metadata',
          version: requiredVersion,
          loadedBytes: 0,
          totalBytes: 0,
          percent: 0,
        })
        const versions = await fetchVersions(baseUrl, abort.signal)
        const target = versions.find(item => item.changeNote === requiredVersion)
        if (!target) {
          throw new LocalRdpComponentError('local_rdp_component_version_not_found')
        }
        const cachePath = cachedArchivePath(target)
        if (cachePath) {
          partPath = cachePath
          cached = true
        }
        await downloadArchive(
          baseUrl,
          target,
          partPath,
          abort.signal,
          (loadedBytes, totalBytes, bytesPerSecond) => {
            report({
              phase: 'downloading',
              version: requiredVersion,
              loadedBytes,
              totalBytes,
              percent:
                totalBytes > 0 ? Math.min(100, Math.round((loadedBytes * 100) / totalBytes)) : 0,
              bytesPerSecond,
            })
          },
          cached
        )
        report({
          phase: 'verifying',
          version: requiredVersion,
          loadedBytes: target.fileSize,
          totalBytes: target.fileSize,
          percent: 100,
        })
        report({
          phase: 'extracting',
          version: requiredVersion,
          loadedBytes: target.fileSize,
          totalBytes: target.fileSize,
          percent: 100,
        })
        try {
          await extractAndVerifyArchive(partPath, extractDir, requiredVersion, abort.signal)
        } catch (error) {
          if (
            cached &&
            error instanceof LocalRdpComponentError &&
            [
              'local_rdp_component_invalid_package',
              'local_rdp_component_checksum_mismatch',
            ].includes(error.code)
          ) {
            discardCachedArchive(partPath)
          }
          throw error
        }
        await runAssertIdle()
        report({
          phase: 'installing',
          version: requiredVersion,
          loadedBytes: target.fileSize,
          totalBytes: target.fileSize,
          percent: 100,
        })
        await installStaged(targetBaseDir, extractDir)
        if (cached) discardCachedArchive(partPath)
        logger.info(`本地 RDP 组件 ${requiredVersion} 安装完成：${targetBaseDir}`)
        lastError = undefined
        clearActiveDownload(abort)
        return getStatus()
      } catch (error) {
        if (error instanceof LocalRdpComponentError && error.detail) {
          logger.warn(`本地 RDP 组件操作失败 (${error.code}): ${error.detail}`)
        }
        const code =
          error instanceof LocalRdpComponentError
            ? error.code
            : 'local_rdp_component_install_failed'
        if (code !== 'local_rdp_component_cancelled') {
          lastError = code
        }
        throw error instanceof LocalRdpComponentError ? error : new LocalRdpComponentError(code)
      } finally {
        removeQuietly(stagingRoot)
        clearActiveDownload(abort)
      }
    })

    activeDownload = { promise: run, abort, listeners }
    return run
  }

  const cancelDownload = (): LocalRdpComponentStatus => {
    if (activeDownload) {
      activeDownload.abort.abort()
    }
    return getStatus()
  }

  return {
    getStatus,
    downloadComponent,
    cancelDownload,
  }
}
