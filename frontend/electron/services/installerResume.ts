import { createHash, type Hash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import * as fs from 'node:fs/promises'
import * as path from 'node:path'

type Validator = { name: 'etag' | 'last-modified'; value: string }
type ResumeState = { sha256: string; total: number | null; validator: Validator | null }
type InstallerFetch = (url: string, init: RequestInit) => Promise<Response>
type Progress = (downloaded: number, total: number, speed: number) => void

function validatorOf(headers: Headers): Validator | null {
  const etag = headers.get('etag')
  if (etag?.startsWith('"') && etag.endsWith('"')) return { name: 'etag', value: etag }
  const modified = headers.get('last-modified')
  return modified && Number.isFinite(Date.parse(modified))
    ? { name: 'last-modified', value: modified }
    : null
}

function contentLength(headers: Headers): number | null {
  const raw = headers.get('content-length')
  if (raw === null) return null
  const size = Number(raw)
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(size)) throw new Error('安装包长度无效')
  return size
}

function rangeTotal(response: Response, offset: number, state: ResumeState): number | null {
  if (response.status !== 206) return null
  const match = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(response.headers.get('content-range') ?? '')
  if (!match) return null
  const [, start, end, rawTotal] = match
  const total = Number(rawTotal)
  if (
    Number(start) !== offset ||
    !Number.isSafeInteger(total) ||
    total <= offset ||
    Number(end) !== total - 1 ||
    (state.total !== null && total !== state.total) ||
    (state.validator && response.headers.get(state.validator.name) !== state.validator.value)
  )
    return null
  try {
    const length = contentLength(response.headers)
    return length === null || length === total - offset ? total : null
  } catch {
    return null
  }
}

async function regularSize(file: string): Promise<number | null> {
  try {
    const info = await fs.lstat(file)
    if (!info.isFile() || info.nlink !== 1) throw new Error('安装包下载缓存不是独立的普通文件')
    return info.size
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

async function readState(file: string, sha256: string): Promise<ResumeState | null> {
  if ((await regularSize(file)) === null) return null
  try {
    const state = JSON.parse(await fs.readFile(file, 'utf8')) as ResumeState
    if (
      state?.sha256 !== sha256 ||
      (state.total !== null && (!Number.isSafeInteger(state.total) || state.total < 0)) ||
      (state.validator !== null &&
        (!['etag', 'last-modified'].includes(state.validator?.name) ||
          typeof state.validator?.value !== 'string'))
    )
      return null
    return state
  } catch (error) {
    if (error instanceof SyntaxError) return null
    throw error
  }
}

async function hashExisting(file: string, hash: Hash, signal: AbortSignal) {
  for await (const chunk of createReadStream(file, { signal })) hash.update(chunk)
}

/**
 * 完整升级持有 Runtime 操作锁。只保存一个按可信发行 SHA 标识的部分安装包；
 * 不保存下载 URL（Mirror 酱等可能携带临时凭证）。下载缓存与一次性的安装材料分离，
 * 因而失败或前端退出时，材料回收不会丢掉已接收的字节。
 */
export async function downloadVerifiedInstaller(
  dataRoot: string,
  url: string,
  destination: string,
  expectedHash: string,
  signal: AbortSignal,
  progress: Progress,
  fetchInstaller: InstallerFetch
): Promise<void> {
  const sha256 = expectedHash.toLowerCase()
  if (!/^[0-9a-f]{64}$/.test(sha256)) throw new Error('安装包摘要无效')
  const cache = path.join(dataRoot, '.frontend-updates', 'installer-resume')
  await fs.mkdir(cache, { recursive: true })
  if (!(await fs.lstat(cache)).isDirectory()) throw new Error('安装包下载缓存目录无效')
  const partial = path.join(cache, 'package.part')
  const stateFile = path.join(cache, 'state.json')
  const stateTemp = path.join(cache, 'state.json.part')
  async function reset() {
    await fs.rm(partial, { force: true })
    await fs.rm(stateFile, { force: true })
    await fs.rm(stateTemp, { force: true })
  }
  async function saveState(state: ResumeState) {
    await fs.rm(stateTemp, { force: true })
    await fs.writeFile(stateTemp, JSON.stringify(state), { flag: 'wx' })
    await fs.rename(stateTemp, stateFile)
  }
  async function publish() {
    signal.throwIfAborted()
    // destination 位于本轮独占的 UpdateMaterial 目录，原安装事务继续负责后续交接。
    await fs.rename(partial, destination)
    // A stale sidecar without its partial cannot be reused; cleanup failure must not
    // invalidate an already-published, verified installer.
    await fs.rm(stateFile, { force: true }).catch(() => {})
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    signal.throwIfAborted()
    const saved = await readState(stateFile, sha256)
    const offsetOnDisk = await regularSize(partial)
    let offset = saved && offsetOnDisk ? offsetOnDisk : 0
    let hash = createHash('sha256')
    if (offset) {
      await hashExisting(partial, hash, signal)
      if (hash.copy().digest('hex') === sha256) {
        progress(offset, offset, 0)
        await publish()
        return
      }
      if (saved!.total !== null && offset >= saved!.total) {
        await reset()
        offset = 0
        hash = createHash('sha256')
      }
    }
    const headers: Record<string, string> = { 'Accept-Encoding': 'identity' }
    if (offset) {
      headers.Range = `bytes=${offset}-`
      if (saved!.validator) headers['If-Range'] = saved!.validator.value
    }
    const response = await fetchInstaller(url, {
      signal,
      credentials: 'omit',
      cache: 'no-store',
      headers,
    })
    const resumedTotal = offset ? rangeTotal(response, offset, saved!) : null
    if (offset && (response.status === 416 || (response.status === 206 && resumedTotal === null))) {
      await response.body?.cancel().catch(() => {})
      await reset()
      continue
    }
    if (!response.ok || !response.body) {
      await response.body?.cancel().catch(() => {})
      throw new Error('下载安装包失败（HTTP ' + response.status + '）')
    }
    if (response.status !== 200 && resumedTotal === null) {
      await response.body.cancel().catch(() => {})
      throw new Error('安装包下载范围无效')
    }
    const encoding = response.headers.get('content-encoding')
    if (encoding && encoding.toLowerCase() !== 'identity') {
      await response.body.cancel().catch(() => {})
      throw new Error('安装包传输编码不支持续传')
    }
    if (response.status === 200) {
      await reset()
      hash = createHash('sha256')
      offset = 0
    }
    let total: number | null
    try {
      total = resumedTotal ?? contentLength(response.headers)
    } catch (error) {
      await response.body.cancel().catch(() => {})
      throw error
    }
    const started = performance.now()
    let size = offset
    let oversized = false
    const reader = response.body.getReader()
    let file: fs.FileHandle | undefined
    try {
      file = await fs.open(partial, offset ? 'a' : 'wx')
      await saveState({ sha256, total, validator: validatorOf(response.headers) })
      progress(size, total ?? 0, 0)
      for (;;) {
        signal.throwIfAborted()
        const { done, value } = await reader.read()
        if (done) break
        if (total !== null && size + value.byteLength > total) {
          oversized = true
          throw new Error('安装包实际长度超出声明')
        }
        await file.writeFile(value)
        hash.update(value)
        size += value.byteLength
        progress(
          size,
          total ?? 0,
          Math.round(((size - offset) * 1000) / Math.max(1, performance.now() - started))
        )
      }
      signal.throwIfAborted()
    } finally {
      await reader.cancel().catch(() => {})
      await file?.close()
      if (oversized) await reset()
    }
    if (total !== null && size !== total) throw new Error('安装包下载未完整')
    if (hash.digest('hex') !== sha256) {
      await reset()
      if (offset && attempt === 0) continue
      throw new Error('安装包摘要不匹配，请重新下载')
    }
    await publish()
    return
  }
  throw new Error('安装包下载范围不匹配，请重新下载')
}
