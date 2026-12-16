/** 支持包只收 AUTO-MAS 自身的日志，保留原始字节，包括已压缩的轮转。 */
import { constants, createWriteStream } from 'node:fs'
import { lstat, mkdtemp, open, readdir, realpath, rename, rm } from 'node:fs/promises'
import { basename, dirname, join, relative } from 'node:path'
import { Readable } from 'node:stream'
import { finished, pipeline } from 'node:stream/promises'
import { ZipFile } from 'yazl'

const applicationLog =
  /^(?:app(?:\.\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_\d{6}(?:\.\d+)?)?\.log(?:\.zip|\.\d+)?|frontend(?:\.old|-lifecycle)?\.log(?:\.\d+)?|startup-hardware\.log(?:\.\d+)?)$/
const desktopSessionLog = /^(?:host|control|executor-start|(?:host-)?lifecycle)\.log(?:\.\d+)?$/
const runtimeLog = /^(?:[a-z][a-z0-9-]*-\d{8}(?:\.\d+)?|backend-supervise|m5)\.log(?:\.\d+)?$/

type SkipReason = 'missing' | 'unsafe-path' | 'changed' | 'unreadable'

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

class UnsafeLogPath extends Error {}

function samePath(a: string, b: string): boolean {
  return relative(a, b) === ''
}

function failedRead(error: unknown): SkipReason {
  if (error instanceof UnsafeLogPath) return 'unsafe-path'
  return (error as NodeJS.ErrnoException)?.code === 'ENOENT' ? 'missing' : 'unreadable'
}

async function scopeDirectory(scope: LogScope): Promise<string> {
  // 根由 Electron 的应用/Runtime 路径解析器选定，不接受渲染端、后端响应传入的路径。
  let directory = await realpath(scope.root)
  for (const segment of scope.directories) {
    directory = join(directory, segment)
    const info = await lstat(directory)
    if (
      !info.isDirectory() ||
      info.isSymbolicLink() ||
      !samePath(await realpath(directory), directory)
    ) {
      throw new UnsafeLogPath()
    }
  }
  return directory
}

async function addOriginal(
  zip: ZipFile,
  archive: Promise<void>,
  directory: string,
  name: string,
  entry: string
): Promise<SkipReason | null> {
  const source = join(directory, name)
  let handle
  let actual
  try {
    const before = await lstat(source)
    if (
      !before.isFile() ||
      before.isSymbolicLink() ||
      before.nlink !== 1 ||
      !samePath(await realpath(source), source)
    ) {
      return 'unsafe-path'
    }
    // 轮转期间只读核对后的文件句柄，不读取被换入的文件。
    const flags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0)
    handle = await open(source, flags)
    actual = await handle.stat()
    if (
      !actual.isFile() ||
      actual.nlink !== 1 ||
      actual.dev !== before.dev ||
      actual.ino !== before.ino ||
      !samePath(await realpath(source), source)
    ) {
      await handle.close()
      return 'changed'
    }
  } catch (error) {
    await handle?.close().catch(() => {})
    return failedRead(error)
  }
  // 只读打开时已有的字节，防止持续追加的日志拖住导出；不限制原始快照大小。
  const original =
    actual.size === 0
      ? Readable.from([])
      : handle.createReadStream({ start: 0, end: actual.size - 1, autoClose: false })
  const copying = Promise.race([finished(original, { cleanup: true }), archive])
  void copying.catch(() => {})
  try {
    zip.addReadStream(original, entry, {
      size: actual.size,
      mtime: actual.mtime,
      mode: 0o100600,
      compress: !name.endsWith('.zip'),
    })
    // 每次仅打开一个输入文件。流中途失败则不替换用户现有的压缩包。
    await copying
    return null
  } finally {
    original.destroy()
    await handle.close()
  }
}

/** 用户已选择本地保存位置；确实收到了日志才写包，读不到的来源另列。 */
export async function writeDesktopSessionLogBundle(
  roots: { application: string; runtime: string },
  destination: string
): Promise<void> {
  const scopes: LogScope[] = [
    {
      root: roots.application,
      directories: ['debug'],
      label: 'application',
      names: applicationLog,
    },
    {
      root: roots.application,
      directories: ['debug', 'desktop-session'],
      label: 'desktop-session',
      names: desktopSessionLog,
    },
    { root: roots.runtime, directories: ['debug', 'runtime'], label: 'runtime', names: runtimeLog },
  ]
  const omissions: Omission[] = []
  const outputDirectory = await realpath(dirname(destination))
  const outputName = basename(destination)
  // 同卷临时文件不会覆盖上一次导出，直到完整的新归档已写入。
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
      for (const scope of scopes) {
        let directory: string
        let names: string[]
        try {
          directory = await scopeDirectory(scope)
          names = await readdir(directory)
        } catch (error) {
          omissions.push({ path: scope.label + '/', reason: failedRead(error) })
          continue
        }
        if (samePath(directory, outputDirectory) && scope.names.test(outputName.toLowerCase())) {
          // Loguru 轮转本身也可能是 .zip，不能将其当成输出而覆盖原始文件。
          throw new Error('desktop_session_log_destination_is_source')
        }
        for (const name of names.filter(name => scope.names.test(name)).sort()) {
          const entry = scope.label + '/' + name
          const reason = await addOriginal(zip, archive, directory, name, entry)
          if (reason) omissions.push({ path: entry, reason })
          else fileCount++
        }
      }
      if (!fileCount) throw new Error('desktop_session_logs_unavailable')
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
  } finally {
    await rm(staging, { recursive: true, force: true })
  }
}
