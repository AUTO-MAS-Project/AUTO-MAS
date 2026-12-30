/** 设置里的 MAS 日志包只收已登记的日志，并统一脱敏后再写入。 */
import { constants, createReadStream, createWriteStream } from 'node:fs'
import { lstat, mkdtemp, open, readdir, realpath, rename, rm, stat } from 'node:fs/promises'
import { basename, dirname, join, relative } from 'node:path'
import { Readable } from 'node:stream'
import { finished, pipeline } from 'node:stream/promises'
import { crc32 } from 'node:zlib'
import { fromRandomAccessReaderPromise, RandomAccessReader } from 'yauzl'
import { ZipFile } from 'yazl'
import { sanitizeLogText, sanitizeRuntimeLogText } from './issueReportCore'

const applicationLog =
  /^(?:app(?:\.\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_\d{6}(?:\.\d+)?)?\.log(?:\.zip|\.\d+)?|frontend(?:\.old|-lifecycle)?\.log(?:\.\d+)?|startup-hardware\.log(?:\.\d+)?)$/i
const desktopSessionLog = /^(?:host|control|executor-start|(?:host-)?lifecycle)\.log(?:\.\d+)?$/i
const runtimeLog = new RegExp(
  [
    // 旧命令同时接受空格和连字符命名，以及后台监督尝试日志。
    /^(?:(?:version|doctor|bootstrap|workspace[ -](?:check|sync|stage)|environment[ -](?:check|ensure|repair)|dependencies[ -](?:check|sync|rebuild)|backend[ -]supervise(?:-attempt)?|uv-(?:bootstrap|repair)|repair|cleanup|m5)-\d{8}(?:\.\d+)?|backend-supervise|m5)\.log(?:\.\d+)?$/
      .source,
    // Runtime 候选环境启动诊断：仅收公开命令的日期日志及 .001.log 等分卷。
    /^(?:candidate (?:solve|prepare|verify)|operation baseline-digest)-\d{8}(?:\.\d{3,})?\.log$/
      .source,
  ].join('|'),
  'i'
)
const loguruLog = /^app(?:\.\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_\d{6}(?:\.\d+)?)?\.log(?:\.\d+)?$/i

// 固定小卷完整脱敏；Loguru 周卷和 Runtime 大卷按已知的记录边界流式处理。
const MAX_LOG_BYTES = 32 * 1024 * 1024
const MAX_ROTATION_UNPACKED_BYTES = 512 * 1024 * 1024
const ROTATED_ZIP = /\.log\.zip$/i
// oxlint-disable-next-line no-control-regex -- 用控制字符拒绝伪装成文本日志的二进制文件。
const binaryControlCharacters = /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/

type SkipReason = 'missing' | 'unsafe-path' | 'changed' | 'unreadable' | 'too-large' | 'invalid-log'

interface Omission {
  path: string
  reason: SkipReason
}

interface LogScope {
  root: string
  directories: string[]
  label: string
  names: RegExp
}

type ExportResult =
  | { success: true; skippedPaths: string[] }
  | { success: false; errorCode: 'directory-missing' | 'no-files' }

class LogReadError extends Error {
  constructor(readonly reason: SkipReason) {
    super(reason)
  }
}

function samePath(a: string, b: string): boolean {
  return relative(a, b) === ''
}

function failedRead(error: unknown): SkipReason {
  if (error instanceof LogReadError) return error.reason
  return (error as NodeJS.ErrnoException)?.code === 'ENOENT' ? 'missing' : 'unreadable'
}

async function scopeDirectory(scope: LogScope): Promise<string> {
  // 根由主进程解析；不接受来自渲染端或后端的路径，也不跟随子目录联接。
  let directory = await realpath(scope.root)
  for (const segment of scope.directories) {
    directory = join(directory, segment)
    const info = await lstat(directory)
    if (
      !info.isDirectory() ||
      info.isSymbolicLink() ||
      !samePath(await realpath(directory), directory)
    ) {
      throw new LogReadError('unsafe-path')
    }
  }
  return directory
}

interface LogSnapshot {
  handle: Awaited<ReturnType<typeof open>>
  size: number
  mtime: Date
}

async function openSnapshot(source: string): Promise<LogSnapshot> {
  const before = await lstat(source)
  if (
    !before.isFile() ||
    before.isSymbolicLink() ||
    before.nlink !== 1 ||
    !samePath(await realpath(source), source)
  ) {
    throw new LogReadError('unsafe-path')
  }
  // 轮转期间从已核对的句柄读取，不会打开被换入的文件。
  const flags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0)
  const handle = await open(source, flags)
  try {
    const actual = await handle.stat()
    if (
      !actual.isFile() ||
      actual.nlink !== 1 ||
      actual.dev !== before.dev ||
      actual.ino !== before.ino ||
      !samePath(await realpath(source), source)
    ) {
      throw new LogReadError('changed')
    }
    return { handle, size: actual.size, mtime: actual.mtime }
  } catch (error) {
    await handle.close()
    throw error
  }
}

async function* readRange(handle: LogSnapshot['handle'], start: number, end: number) {
  for (let offset = start; offset < end;) {
    const bytes = Buffer.allocUnsafe(Math.min(64 * 1024, end - offset))
    const { bytesRead } = await handle.read(bytes, 0, bytes.length, offset)
    if (!bytesRead) throw new LogReadError('changed')
    offset += bytesRead
    yield bytes.subarray(0, bytesRead)
  }
}

class SnapshotReader extends RandomAccessReader {
  constructor(private readonly handle: LogSnapshot['handle']) {
    super()
  }

  override _readStreamForRange(start: number, end: number): Readable {
    return Readable.from(readRange(this.handle, start, end), { objectMode: false })
  }
}

async function* checkedZipEntry(
  stream: Readable,
  expectedBytes: number,
  expectedChecksum: number
): AsyncGenerator<Buffer> {
  let size = 0
  let checksum = 0
  try {
    for await (const chunk of stream) {
      const data: Buffer = chunk
      size += data.length
      if (size > expectedBytes) throw new LogReadError('invalid-log')
      checksum = crc32(data, checksum)
      yield data
    }
    if (size !== expectedBytes || checksum !== expectedChecksum) {
      throw new LogReadError('invalid-log')
    }
  } finally {
    stream.destroy()
  }
}

type RedactedLog = { data: Buffer } | { staged: string; size: number }

function scrub(text: string): string {
  if (binaryControlCharacters.test(text)) throw new LogReadError('invalid-log')
  return sanitizeLogText(text)
}

type LogFraming = 'loguru' | 'runtime' | undefined

async function* redactFramed(
  source: AsyncIterable<Buffer>,
  framing: Exclude<LogFraming, undefined>
): AsyncGenerator<string> {
  const utf8 = new TextDecoder('utf-8', { fatal: true })
  let pending = ''
  // Loguru 按周轮转，整份可能很大。只在实际记录头之前分段，否则跨行凭据可能被切开。
  const boundary = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} \| [A-Z]+ +\| /gm
  const redact = (text: string) =>
    framing === 'runtime' ? sanitizeRuntimeLogText(text) : scrub(text)
  try {
    for await (const bytes of source) {
      const text = utf8.decode(bytes, { stream: true })
      if (binaryControlCharacters.test(text)) throw new LogReadError('invalid-log')
      pending += text
      if (pending.length < 256 * 1024) continue
      let end = 0
      if (framing === 'runtime') {
        // Runtime 以 NDJSON 输出完整记录，每批按换行处理且严格解析。
        end = pending.lastIndexOf('\n') + 1
      } else {
        boundary.lastIndex = 0
        const first = boundary.exec(pending)
        if (first?.index !== 0) throw new LogReadError('invalid-log')
        for (let match = boundary.exec(pending); match; match = boundary.exec(pending)) {
          end = match.index
        }
      }
      if (end) {
        yield redact(pending.slice(0, end))
        pending = pending.slice(end)
      }
      // 单条异常长或无下一记录边界就不截断，避免泄漏残余值。
      if (pending.length > 2 * 1024 * 1024) throw new LogReadError('too-large')
    }
    pending += utf8.decode()
    if (pending) yield redact(pending)
  } catch (error) {
    if (error instanceof TypeError || error instanceof SyntaxError)
      throw new LogReadError('invalid-log')
    throw error
  }
}

async function redactInput(
  source: AsyncIterable<Buffer>,
  size: number,
  framing: LogFraming,
  staging: string
): Promise<RedactedLog> {
  if (size <= MAX_LOG_BYTES) {
    const bytes = Buffer.alloc(size)
    let offset = 0
    for await (const chunk of source) {
      if (offset + chunk.length > size) throw new LogReadError('invalid-log')
      offset += chunk.copy(bytes, offset)
    }
    if (offset !== size) throw new LogReadError('changed')
    try {
      return { data: Buffer.from(scrub(new TextDecoder('utf-8', { fatal: true }).decode(bytes))) }
    } catch (error) {
      if (error instanceof LogReadError) throw error
      throw new LogReadError('invalid-log')
    }
  }
  if (!framing) throw new LogReadError('too-large')
  // 入包前必须完整脱敏并核验轮转 CRC。暂存只写已脱敏文本，失败时整份忽略。
  const staged = join(staging, 'redacted.log')
  try {
    await pipeline(
      Readable.from(redactFramed(source, framing), { objectMode: false }),
      createWriteStream(staged, { flags: 'wx', mode: 0o600 })
    )
    return { staged, size: (await stat(staged)).size }
  } catch (error) {
    await rm(staged, { force: true })
    throw error
  }
}

async function redactRotated(
  snapshot: LogSnapshot,
  name: string,
  staging: string
): Promise<RedactedLog> {
  try {
    const zip = await fromRandomAccessReaderPromise(
      new SnapshotReader(snapshot.handle),
      snapshot.size,
      { validateEntrySizes: true, strictFileNames: true }
    )
    try {
      if (zip.entryCount !== 1) throw new LogReadError('invalid-log')
      // Loguru 只归档一份同名日志；不透传 ZIP 数据或元数据。
      for await (const entry of zip.eachEntry()) {
        if (entry.fileName.toLowerCase() !== name.slice(0, -4).toLowerCase()) {
          throw new LogReadError('invalid-log')
        }
        if (entry.uncompressedSize > MAX_ROTATION_UNPACKED_BYTES) {
          throw new LogReadError('too-large')
        }
        const stream = await zip.openReadStreamPromise(entry)
        try {
          return await redactInput(
            checkedZipEntry(stream, entry.uncompressedSize, entry.crc32),
            entry.uncompressedSize,
            'loguru',
            staging
          )
        } finally {
          stream.destroy()
        }
      }
      throw new LogReadError('invalid-log')
    } finally {
      zip.close()
    }
  } catch (error) {
    if (error instanceof LogReadError) throw error
    throw new LogReadError('invalid-log')
  }
}

async function readRedacted(directory: string, name: string, label: string, staging: string) {
  const snapshot = await openSnapshot(join(directory, name))
  try {
    const redacted = ROTATED_ZIP.test(name)
      ? await redactRotated(snapshot, name, staging)
      : await redactInput(
          readRange(snapshot.handle, 0, snapshot.size),
          snapshot.size,
          label === 'runtime/' ? 'runtime' : loguruLog.test(name) ? 'loguru' : undefined,
          staging
        )
    return { redacted, mtime: snapshot.mtime }
  } finally {
    await snapshot.handle.close()
  }
}

function memoryStream(data: Buffer): Readable {
  let pending: Buffer | undefined = data
  return new Readable({
    read() {
      const chunk = pending
      pending = undefined
      if (chunk?.length) this.push(chunk)
      this.push(null)
    },
  })
}

async function addRedacted(
  zip: ZipFile,
  archive: Promise<void>,
  entry: string,
  mtime: Date,
  log: RedactedLog
) {
  const input = 'data' in log ? memoryStream(log.data) : createReadStream(log.staged)
  try {
    const copying = Promise.race([finished(input, { cleanup: true }), archive])
    void copying.catch(() => {})
    zip.addReadStream(input, entry, {
      size: 'data' in log ? log.data.length : log.size,
      mtime,
      mode: 0o100600,
    })
    await copying
  } finally {
    input.destroy()
    if ('staged' in log) await rm(log.staged, { force: true })
  }
}

export async function writeMasLogBundle(
  roots: { application: string; runtime: string },
  destination: string
): Promise<ExportResult> {
  const scopes: LogScope[] = [
    { root: roots.application, directories: ['debug'], label: '', names: applicationLog },
    {
      root: roots.application,
      directories: ['debug', 'desktop-session'],
      label: 'desktop-session/',
      names: desktopSessionLog,
    },
    {
      root: roots.runtime,
      directories: ['debug', 'runtime'],
      label: 'runtime/',
      names: runtimeLog,
    },
  ]
  const omissions: Omission[] = []
  const sources: { directory: string; label: string; names: string[] }[] = []
  const outputDirectory = await realpath(dirname(destination))
  const outputName = basename(destination)
  for (const scope of scopes) {
    let directory: string
    let names: string[]
    try {
      directory = await scopeDirectory(scope)
      names = await readdir(directory)
    } catch (error) {
      const reason = failedRead(error)
      if (reason !== 'missing') omissions.push({ path: scope.label || 'debug/', reason })
      continue
    }
    if (samePath(directory, outputDirectory) && scope.names.test(outputName)) {
      // 不能在保存对话框中把任何原始日志或轮转包选为导出目标。
      throw new Error('mas_log_export_destination_is_source')
    }
    sources.push({
      directory,
      label: scope.label,
      names: names.filter(name => scope.names.test(name)).sort(),
    })
  }
  if (!sources.length && !omissions.length)
    return { success: false, errorCode: 'directory-missing' }

  const staging = await mkdtemp(join(outputDirectory, '.auto-mas-logs-'))
  try {
    const temporary = join(staging, 'bundle.zip')
    const zip = new ZipFile()
    const output = createWriteStream(temporary, { flags: 'wx', mode: 0o600 })
    zip.on('error', error => output.destroy(error))
    const archive = pipeline(zip.outputStream, output)
    void archive.catch(() => {})
    try {
      let fileCount = 0
      for (const { directory, label, names } of sources) {
        for (const name of names) {
          let file
          try {
            file = await readRedacted(directory, name, label, staging)
          } catch (error) {
            omissions.push({ path: label + name, reason: failedRead(error) })
            continue
          }
          // ZIP 内直接提供已脱敏的轮转文本，不再嵌原始 ZIP。
          const entry = ROTATED_ZIP.test(name) ? 'rotated/' + name.slice(0, -4) : label + name
          await addRedacted(zip, archive, entry, file.mtime, file.redacted)
          fileCount++
        }
      }
      if (!fileCount) {
        output.destroy()
        await archive.catch(() => {})
        return { success: false, errorCode: 'no-files' }
      }
      if (omissions.length) {
        zip.addBuffer(
          Buffer.from(JSON.stringify(omissions, null, 2) + '\n'),
          'log-export-omissions.json'
        )
      }
      zip.end()
      await archive
    } catch (error) {
      output.destroy()
      await archive.catch(() => {})
      throw error
    }
    await rename(temporary, join(outputDirectory, outputName))
    return { success: true, skippedPaths: omissions.map(item => item.path) }
  } finally {
    await rm(staging, { recursive: true, force: true })
  }
}
