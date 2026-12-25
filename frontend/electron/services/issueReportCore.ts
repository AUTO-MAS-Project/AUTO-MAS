import {
  historyFilePath,
  historyLogText,
  historyRecordJson,
  readHistoryRecords,
  type HistoryRecordRow,
} from './historyReader'
import { readBackendDocument } from './backendConfig'
import { resolveReportSource } from './issueReportRules'
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import * as zlib from 'zlib'
import AdmZip = require('adm-zip')

import { getLogger } from './logger'

const logger = getLogger('问题包')

export async function writeIssueReportZip(zip: AdmZip, zipPath: string): Promise<void> {
  const parent = path.dirname(zipPath)
  // Windows 即使指定 recursive，也不允许对已有盘根执行 mkdir。
  if (!fs.existsSync(parent)) fs.mkdirSync(parent, { recursive: true })
  await fs.promises.writeFile(zipPath, await zip.toBufferPromise())
}

const MAX_ENTRY_BYTES = 25 * 1024 * 1024
const MAX_ARCHIVE_BYTES = 95 * 1024 * 1024
/** 分卷导出时的单卷上限：略低于 25 MB，保证压缩包可直接上传 GitHub Issue。 */
export const MAX_VOLUME_BYTES = 24_500_000
const REPORT_MANIFEST_FILE = 'manifest.json'
const TEXT_EXTENSIONS = new Set([
  '.cfg',
  '.csv',
  '.ini',
  '.json',
  '.jsonc',
  '.log',
  '.md',
  '.out',
  '.txt',
  '.xml',
  '.yaml',
  '.yml',
])
const SENSITIVE_KEY_PATTERN =
  /(?:password|passwd|token|cookie|secret|authorization|credential|api[_-]?key|stoken|ltoken|serverchan|cdk|path)/i
const SENSITIVE_BEARER_PATTERN =
  /((?:["']?[\w-]*(?:password|passwd|token|cookie|secret|authorization|credential|api[_-]?key|stoken|ltoken|serverchan|cdk|path)[\w-]*["']?\s*[:=]\s*["']?(?:Bearer|Basic)\s+))[^"'\s,;&}\]]+/gi
const SENSITIVE_ASSIGNMENT_PATTERN =
  /((?:["']?[\w-]*(?:password|passwd|token|cookie|secret|authorization|credential|api[_-]?key|stoken|ltoken|serverchan|cdk|path)[\w-]*["']?\s*[:=]\s*["']?))(?!Bearer\b|Basic\b)[^"'\s,;&}\]]+/gi
const ACCOUNT_ASSIGNMENT_PATTERN =
  /((?:["']?(?:[\w.-]+\.)?(?:account(?:[_-]?name)?|user[_-]?name)["']?\s*[:=]\s*))(?:"[^"]*"|'[^']*'|"[^"]*|'[^']*|[^"'\s,;&}\]]+)/gi
// 上面两条正则在大文件上每 MB 各要十几毫秒；第一条命中的必要条件是出现「: Bearer 」这种形状，
// 先用便宜得多的这条筛一遍
const BEARER_OR_BASIC_PATTERN = /[:=]\s*["']?(?:Bearer|Basic)\s/i
// 推送地址里的密钥：后端日志按 INFO 记下每个请求的完整 URL，按参数名的规则管不到企业微信的 ?key=
// 和路径里的令牌。与 app/utils/security.py 的 _URL_SECRET_PATTERNS 同一组，两边一起改；
// 后端从源头打码，这里给已经落盘的旧日志打码
// 值只认 URL 里的字符，碰到逗号、中文、引号就停，别把后面的正文一起打掉
const URL_VALUE = '[A-Za-z0-9_.~%+/=-]+'
const URL_SEGMENT = '[A-Za-z0-9_.~%+=-]+'
const URL_SECRET_PATTERNS: Array<[RegExp, string]> = [
  // 企业微信 ?key=、钉钉 &sign=、Server 酱 ?sendkey=、PushDeer ?pushkey=、WxPusher ?appToken=、
  // Power Automate &sig=；JSON 里的 & 会转义成 &
  [
    new RegExp(`((?:[?&]|\\\\u0026)(?:key|sendkey|sign|sig|pushkey|apptoken)=)${URL_VALUE}`, 'gi'),
    '$1***',
  ],
  [
    new RegExp(
      `((?:(?:sc|sctapi)\\.ftqq\\.com|\\.push\\.ft07\\.com/send)/)${URL_SEGMENT}(\\.send)`,
      'gi'
    ),
    '$1***$2',
  ],
  // 路径最后一段就是令牌的：飞书 / Lark、Discord、Telegram（令牌带冒号）、Bark、PushPlus、Qmsg、
  // WxPusher 的 SPT、IFTTT
  ...(
    [
      ['(open\\.(?:feishu\\.cn|larksuite\\.com)/open-apis/bot/(?:v2/)?hook/)', URL_SEGMENT],
      [`(discord(?:app)?\\.com/api/(?:v\\d+/)?webhooks/${URL_SEGMENT}/)`, URL_SEGMENT],
      ['(api\\.telegram\\.org/bot)', '[A-Za-z0-9_:-]+'],
      ['(api\\.day\\.app/)', URL_SEGMENT],
      ['(pushplus\\.plus/send/)', URL_SEGMENT],
      ['(qmsg\\.zendee\\.cn/(?:j?send|j?group)/)', URL_SEGMENT],
      ['(wxpusher\\.zjiecode\\.com/api/send/message/)', URL_SEGMENT],
      ['(maker\\.ifttt\\.com/trigger/[^/\\s]+/(?:json/)?with/key/)', URL_SEGMENT],
    ] as const
  ).map(([prefix, rest]): [RegExp, string] => [new RegExp(prefix + rest, 'gi'), '$1***']),
  [/(hooks\.slack\.com\/services\/)[A-Za-z0-9_/-]+/gi, '$1***'],
]
// loguru 按周轮转后压成 app.<时间>.log.zip：解开、给里面的日志打码、再压回去
const ROTATED_LOG_ARCHIVE_PATTERN = /\.log\.zip$/i

interface ReportEntry {
  path: string
  sourceSize: number
  storedSize: number
  status: 'included' | 'truncated' | 'skipped'
  reason?: string
}

export interface CollectorState {
  zip: AdmZip
  entries: ReportEntry[]
  archiveBytes: number
  /** 单个文件、整包的原始字节上限，不填按 25 MB / 95 MB */
  maxEntryBytes?: number
  maxArchiveBytes?: number
  /** 开启分卷时单个分卷 ZIP 的字节上限，不填按 24.5 MB */
  maxVolumeBytes?: number
}

function entryLimit(state: CollectorState): number {
  return state.maxEntryBytes ?? MAX_ENTRY_BYTES
}

function archiveLimit(state: CollectorState): number {
  return state.maxArchiveBytes ?? MAX_ARCHIVE_BYTES
}

function historyArchiveRoot(rootIndex: number): string {
  return rootIndex === 0 ? 'logs/mas-history' : 'logs/mas-history/backend'
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isTextFile(filePath: string): boolean {
  return TEXT_EXTENSIONS.has(path.extname(filePath).toLowerCase())
}

/** 只套推送地址那组规则（与后端 _mask_url_secrets 逐条对应）。 */
export function maskUrlSecrets(text: string): string {
  return URL_SECRET_PATTERNS.reduce(
    (masked, [pattern, replacement]) => masked.replace(pattern, replacement),
    text
  )
}

function sanitizeText(text: string): string {
  let sanitized = BEARER_OR_BASIC_PATTERN.test(text)
    ? text.replace(SENSITIVE_BEARER_PATTERN, '$1***')
    : text
  sanitized = maskUrlSecrets(
    sanitized
      .replace(SENSITIVE_ASSIGNMENT_PATTERN, '$1***')
      .replace(ACCOUNT_ASSIGNMENT_PATTERN, '$1***')
  )
  const homePath = os.homedir()
  if (homePath) {
    sanitized = sanitized.split(homePath).join('<HOME>')
  }
  return sanitized
}

/** 浏览器/Electron 生成的文字及结构化日志都使用同一份敏感字段和 URL 规则。 */
const MAS_LOG_SECRET_KEY =
  /(?:password|passwd|pwd|token|cookie|secret|authorization|credential|api[_-]?key|serverchan|cdk|path|account(?:[_-]?name)?|user[_-]?name|phone|useridentity|login[_-]?ticket)/i
const MAS_LOG_ASSIGNMENT = /(?<![\w.-])(["']?)([\w.-]+)\1\s*([:=])\s*/g
const MAS_LOG_HEADER = /^(?:authorization|(?:set-)?cookie)$/i
const STRUCTURED_LOG_LINE =
  /^((?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} )?)(\{[^\r\n]*\})(\r?)$/gm

function maskLogAssignments(text: string): string {
  const matches = new RegExp(MAS_LOG_ASSIGNMENT)
  const output: string[] = []
  let cursor = 0
  for (let match = matches.exec(text); match; match = matches.exec(text)) {
    const key = match[2]!
    if (!MAS_LOG_SECRET_KEY.test(key)) continue
    const start = matches.lastIndex
    if (key === 'pathSet' && /^(?:true|false)(?=$|[\s,;}])/i.test(text.slice(start, start + 6))) {
      continue
    }
    const quote = text[start]
    let end = start
    let replacement = '***'
    if (!match[1] && MAS_LOG_HEADER.test(key) && match[3] === ':') {
      // 单行 Cookie/Authorization 可包含分号、空格及多份凭据；遮蔽整个值和折行。
      end = text.indexOf('\n', start)
      while (end >= 0 && /[ \t]/.test(text.charAt(end + 1))) {
        end = text.indexOf('\n', end + 1)
      }
      end = end < 0 ? text.length : end
      if (text[end - 1] === '\r') end--
    } else if (quote === '"' || quote === "'") {
      end++
      while (end < text.length) {
        if (text[end] === '\\') {
          end = Math.min(text.length, end + 2)
        } else if (text[end++] === quote) {
          break
        }
      }
      replacement = quote + replacement + quote
    } else {
      const scheme = /^(?:Bearer|Basic)[ \t]+/i.exec(text.slice(start, start + 16))
      if (scheme) end += scheme[0].length
      while (end < text.length && !/["'\s,;&}\]]/.test(text[end]!)) end++
    }
    if (end === start) continue
    output.push(text.slice(cursor, start), replacement)
    cursor = end
    matches.lastIndex = end
  }
  if (!output.length) return text
  output.push(text.slice(cursor))
  return output.join('')
}

function sanitizeLogValue(value: unknown, home: string): unknown {
  if (typeof value === 'string') return sanitizeLogPlain(value, home)
  if (Array.isArray(value)) return value.map(item => sanitizeLogValue(item, home))
  if (!isRecord(value)) return value
  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [
      key,
      MAS_LOG_SECRET_KEY.test(key) && !(key === 'pathSet' && typeof item === 'boolean')
        ? '***'
        : sanitizeLogValue(item, home),
    ])
  )
}

const maskLogUrls = (text: string) =>
  maskUrlSecrets(text).replace(/(\bhttps?:\/\/)[^@/?#\s"'<>]+@/gi, '$1***@')

function sanitizeLogPlain(text: string, home: string): string {
  return maskJsonStringLiterals(
    maskLogAssignments(maskLogUrls(text)),
    value => maskHomeInValue(maskLogAssignments(maskLogUrls(value)), home),
    raw => maskHomeInRawText(maskLogUrls(raw), home)
  )
}

export function sanitizeLogText(text: string): string {
  const home = os.homedir()
  const parts: string[] = []
  let cursor = 0
  for (const row of text.matchAll(STRUCTURED_LOG_LINE)) {
    let value: unknown
    try {
      value = JSON.parse(row[2]!)
    } catch {
      continue // 不是完整 JSON 记录，仍必须执行文本脱敏。
    }
    parts.push(
      sanitizeLogPlain(text.slice(cursor, row.index), home),
      row[1]! + JSON.stringify(sanitizeLogValue(value, home)) + row[3]!
    )
    cursor = row.index + row[0].length
  }
  if (!parts.length) return sanitizeLogPlain(text, home)
  parts.push(sanitizeLogPlain(text.slice(cursor), home))
  return parts.join('')
}

/** Runtime 大文件按 NDJSON 的完整记录流式脱敏；不从无有效边界的格式猜测记录。 */
export function sanitizeRuntimeLogText(text: string): string {
  const home = os.homedir()
  return text.replace(/[^\r\n]+/g, row => {
    if (!row.trim()) return row
    const value: unknown = JSON.parse(row)
    if (!isRecord(value)) throw new SyntaxError('invalid_runtime_log_record')
    return JSON.stringify(sanitizeLogValue(value, home))
  })
}

function sanitizeJsonValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(item => sanitizeJsonValue(item))
  }

  if (typeof value === 'string') {
    return sanitizeText(value)
  }

  if (!isRecord(value)) {
    return value
  }

  return Object.fromEntries(
    Object.entries(value).map(([key, item]) => [
      key,
      SENSITIVE_KEY_PATTERN.test(key) ? '***' : sanitizeJsonValue(item),
    ])
  )
}

export function readJson(filePath: string): unknown {
  try {
    return JSON.parse(fs.readFileSync(filePath, 'utf-8').replace(/^\uFEFF/, ''))
  } catch {
    return undefined
  }
}

export function resolveDataRoots(appRoot: string): string[] {
  const roots = [path.resolve(appRoot)]
  const parentRoot = path.resolve(appRoot, '..')
  if (
    parentRoot !== roots[0] &&
    (fs.existsSync(path.join(parentRoot, 'main.py')) || fs.existsSync(path.join(parentRoot, 'app')))
  ) {
    roots.push(parentRoot)
  }
  return roots
}

interface InstallationOptions {
  /** ScriptConfig.json 实例记录中的类型值，如 'OkwwConfig' / 'MaaEndConfig' */
  configType: string
  /** 安装目录字段名，如 'RootPath' / 'Path'；HSR 分 'M7APath' / 'SRAPath' 两套 */
  pathField: 'Path' | 'RootPath' | 'M7APath' | 'SRAPath'
  /** 问题包归档目录的标签前缀，如 'okww' */
  labelPrefix: string
}

export interface Installation {
  scriptId: string
  label: string
  rootPath: string
}

interface ScriptConfigRecord {
  order?: Array<{ uid?: string; type?: string }>
  data?: Record<string, unknown>
  [key: string]: unknown
}

/** 确认托管仍在当前配置中，包含保留在盘上的加载失败托管。 */
export function resolveIssueReportScriptType(
  appRoot: string,
  scriptId: string
): string | undefined {
  for (const dataRoot of resolveDataRoots(appRoot)) {
    const document = readBackendDocument(dataRoot, 'scripts.yaml', 'ScriptConfig.json')
    if (!isRecord(document) || !Array.isArray(document.order) || !isRecord(document.data)) continue
    const record = document.order.find((item: unknown) => isRecord(item) && item.uid === scriptId)
    if (isRecord(record) && typeof record.type === 'string' && isRecord(document.data[scriptId]))
      return record.type
  }
  return undefined
}

/** 任务通知只有专项类型时，使用同专项中仍存在的托管定位规则。 */
export function findCurrentIssueReportScript(
  appRoot: string,
  configType: string
): string | undefined {
  for (const root of resolveDataRoots(appRoot)) {
    const document = readBackendDocument(root, 'scripts.yaml', 'ScriptConfig.json')
    if (!isRecord(document) || !Array.isArray(document.order) || !isRecord(document.data)) continue
    for (const record of document.order) {
      if (
        isRecord(record) &&
        record.type === configType &&
        typeof record.uid === 'string' &&
        isRecord(document.data[record.uid])
      )
        return record.uid
    }
  }
  return undefined
}

export function discoverInstallations(
  dataRoots: string[],
  options: InstallationOptions
): Installation[] {
  const installations: Installation[] = []
  const seenPaths = new Set<string>()

  for (const dataRoot of dataRoots) {
    const config = readBackendDocument(dataRoot, 'scripts.yaml', 'ScriptConfig.json')
    if (!isRecord(config)) {
      continue
    }

    const records = config as ScriptConfigRecord
    for (const instance of records.order || []) {
      if (instance?.type !== options.configType || !instance.uid) {
        continue
      }

      const scriptConfig = records.data?.[instance.uid]
      if (!isRecord(scriptConfig)) continue
      const info = isRecord(scriptConfig.info) ? scriptConfig.info : undefined
      const legacy = isRecord(scriptConfig.Info) ? scriptConfig.Info : undefined
      const field = {
        Path: 'path',
        RootPath: 'root_path',
        M7APath: 'm7a_path',
        SRAPath: 'sra_path',
      }[options.pathField]
      const value = info && Object.hasOwn(info, field) ? info[field] : legacy?.[options.pathField]
      const rootPath = typeof value === 'string' ? value.trim() : ''
      if (!path.isAbsolute(rootPath)) {
        continue
      }

      const normalizedPath = path.resolve(rootPath)
      const pathKey = process.platform === 'win32' ? normalizedPath.toLowerCase() : normalizedPath
      if (seenPaths.has(pathKey)) {
        continue
      }

      seenPaths.add(pathKey)
      installations.push({
        scriptId: instance.uid,
        label: `${options.labelPrefix}-${installations.length + 1}`,
        rootPath: normalizedPath,
      })
    }
  }

  return installations
}

function addEntry(
  state: CollectorState,
  archivePath: string,
  sourceSize: number,
  content: Buffer,
  status: ReportEntry['status'],
  reason?: string
): void {
  state.zip.addFile(archivePath, content)
  state.archiveBytes += content.byteLength
  state.entries.push({
    path: archivePath,
    sourceSize,
    storedSize: content.byteLength,
    status,
    reason,
  })
}

export function addSkippedEntry(
  state: CollectorState,
  archivePath: string,
  sourceSize: number,
  reason: string
): void {
  state.entries.push({
    path: archivePath,
    sourceSize,
    storedSize: 0,
    status: 'skipped',
    reason,
  })
}

function readDiagnosticContent(filePath: string, extension: string): Buffer {
  const rawText = fs.readFileSync(filePath, 'utf-8')
  if (extension === '.json' || extension === '.jsonc') {
    const json = readJson(filePath)
    if (json !== undefined) {
      return Buffer.from(`${JSON.stringify(sanitizeJsonValue(json), null, 2)}\n`, 'utf-8')
    }
    // 解析不了（带注释的 JSONC 等）走文本规则；字符串里斜杠写成转义的地址在原文上匹配
    // 不到，再把字面量逐个解码过一遍同一套规则。先整段过文本规则，按键名的赋值规则才认得出
    return Buffer.from(
      maskJsonStringLiterals(sanitizeText(rawText), sanitizeText, raw => raw),
      'utf-8'
    )
  }
  return Buffer.from(sanitizeText(rawText), 'utf-8')
}

// 截出来的末尾从第一个完整行开始：半行的开头可能是被截断的键名，脱敏认不出来，值就原样漏出去
// （还可能截出半个 UTF-8 字符）。窗口里连一个换行都没有就什么也不留
function fromFirstFullLine(chunk: Buffer): Buffer {
  const newline = chunk.indexOf(0x0a)
  return newline >= 0 ? chunk.subarray(newline + 1) : Buffer.alloc(0)
}

/** 读文件末尾最多 bytes 字节。 */
function readTextTail(filePath: string, bytes: number): Buffer {
  const fd = fs.openSync(filePath, 'r')
  try {
    const size = fs.fstatSync(fd).size
    const start = Math.max(0, size - bytes)
    const buffer = Buffer.alloc(size - start)
    const chunk = buffer.subarray(0, fs.readSync(fd, buffer, 0, buffer.length, start))
    return start > 0 ? fromFirstFullLine(chunk) : chunk
  } finally {
    fs.closeSync(fd)
  }
}

/** 已脱敏的内容取末尾最多 bytes 字节。 */
function tailOf(content: Buffer, bytes: number): Buffer {
  return content.byteLength <= bytes
    ? content
    : fromFirstFullLine(content.subarray(content.byteLength - bytes))
}

function addRotatedLogArchive(
  state: CollectorState,
  sourcePath: string,
  archivePath: string,
  sourceSize: number,
  storedLimit: number,
  forceText: boolean
): void {
  let content: Buffer
  try {
    const sanitizedArchive = new AdmZip()
    for (const entry of new AdmZip(sourcePath).getEntries()) {
      if (entry.isDirectory) {
        continue
      }
      const data = entry.getData()
      sanitizedArchive.addFile(
        entry.entryName,
        forceText || isTextFile(entry.entryName)
          ? Buffer.from(sanitizeText(data.toString('utf-8')), 'utf-8')
          : data
      )
    }
    content = sanitizedArchive.toBuffer()
  } catch (error) {
    // 解不开就不收：原样放进去等于把没打码的旧日志发出去
    addSkippedEntry(state, archivePath, sourceSize, `读取日志压缩包失败: ${String(error)}`)
    return
  }

  if (content.byteLength > storedLimit) {
    addSkippedEntry(state, archivePath, sourceSize, '日志压缩包超过问题包大小限制')
    return
  }
  addEntry(state, archivePath, sourceSize, content, 'included')
}

export function addDiagnosticFile(
  state: CollectorState,
  sourcePath: string,
  archivePath: string,
  options: { text?: boolean; declaredPath?: string } = {}
): void {
  let stat: fs.Stats
  try {
    stat = fs.statSync(sourcePath)
  } catch (error) {
    logger.debug(`读取诊断文件失败: ${sourcePath}, ${String(error)}`)
    return
  }

  if (!stat.isFile()) {
    return
  }

  const maxEntryBytes = entryLimit(state)
  const remainingBytes = archiveLimit(state) - state.archiveBytes
  if (remainingBytes <= 0) {
    addSkippedEntry(state, archivePath, stat.size, '问题包已达到总大小限制')
    return
  }

  // 取证路径可以是真实路径，文件类型按规则里声明的名字判定。
  const typePath = options.declaredPath ?? sourcePath
  const isRotatedLogArchive = ROTATED_LOG_ARCHIVE_PATTERN.test(typePath)
  if (!isRotatedLogArchive && (options.text || isTextFile(typePath))) {
    const storedSize = Math.min(maxEntryBytes, remainingBytes)
    const header = Buffer.from('[文件过大，仅保留文件末尾内容。]\n', 'utf-8')
    const keptBytes = storedSize - header.byteLength
    try {
      // 放不下的非 JSON 文本只读要保留的末尾那段再脱敏：几十 MB 的原生日志整份脱敏要好几秒
      const extension = path.extname(typePath).toLowerCase()
      const oversized = stat.size > storedSize && extension !== '.json' && extension !== '.jsonc'
      const sanitized = oversized ? undefined : readDiagnosticContent(sourcePath, extension)
      if (sanitized && sanitized.byteLength <= storedSize) {
        addEntry(state, archivePath, stat.size, sanitized, 'included')
        return
      }
      if (keptBytes <= 0) {
        addSkippedEntry(state, archivePath, stat.size, '问题包已达到总大小限制')
        return
      }

      // 脱敏可能让内容变长，脱敏之后再按上限裁一次
      const tail = tailOf(
        sanitized ??
          Buffer.from(sanitizeText(readTextTail(sourcePath, keptBytes).toString('utf-8')), 'utf-8'),
        keptBytes
      )
      if (tail.byteLength === 0) {
        addSkippedEntry(state, archivePath, stat.size, '文件末尾一行就超过剩余空间')
        return
      }
      addEntry(
        state,
        `${archivePath}.tail`,
        stat.size,
        Buffer.concat([header, tail]),
        'truncated',
        storedSize < maxEntryBytes
          ? '问题包剩余空间不足，仅保留文件末尾'
          : `原始文件超过 ${maxEntryBytes} 字节`
      )
      return
    } catch (error) {
      addSkippedEntry(state, archivePath, stat.size, `读取文本文件失败: ${String(error)}`)
      return
    }
  }

  if (isRotatedLogArchive) {
    addRotatedLogArchive(
      state,
      sourcePath,
      archivePath,
      stat.size,
      Math.min(maxEntryBytes, remainingBytes),
      options.text === true
    )
    return
  }

  if (stat.size > maxEntryBytes || stat.size > remainingBytes) {
    addSkippedEntry(state, archivePath, stat.size, '二进制文件超过问题包大小限制')
    return
  }

  try {
    addEntry(state, archivePath, stat.size, fs.readFileSync(sourcePath), 'included')
  } catch (error) {
    addSkippedEntry(state, archivePath, stat.size, `读取二进制文件失败: ${String(error)}`)
  }
}

/** 原文（未解码）里的主目录：原样、JSON 转义（反斜杠加倍）、正斜杠三种写法都换成 <HOME>。 */
function maskHomeInRawText(text: string, homePath: string): string {
  if (!homePath) return text
  // 先换最长的转义形式，免得原样形式先吃掉其中一段
  const variants = [homePath.replace(/\\/g, '\\\\'), homePath, homePath.replace(/\\/g, '/')]
  let masked = text
  for (const variant of [...new Set(variants)]) {
    masked = masked.split(variant).join('<HOME>')
  }
  return masked
}

/** 已解码的字符串值里的主目录：原样、正斜杠两种写法。 */
function maskHomeInValue(value: string, homePath: string): string {
  if (!homePath) return value
  let masked = value
  for (const variant of [...new Set([homePath, homePath.replace(/\\/g, '/')])]) {
    masked = masked.split(variant).join('<HOME>')
  }
  return masked
}

const maskRawSegment = (text: string, homePath: string) =>
  maskHomeInRawText(maskUrlSecrets(text), homePath)

/**
 * 按 JSONC 扫描原文里的字符串字面量（跳过 // 与 /* *\/ 注释）：能解码的字面量把解码后的值交给
 * maskValue，有变化才用 JSON.stringify 换掉这个字面量，没变化的原样保留；字面量之外的部分
 * （注释、结构）与解码失败的字面量交给 maskRaw。不抛错。
 */
function maskJsonStringLiterals(
  text: string,
  maskValue: (value: string) => string,
  maskRaw: (raw: string) => string
): string {
  const parts: string[] = []
  let rawStart = 0
  let index = 0
  const flushRaw = (end: number) => {
    if (end > rawStart) parts.push(maskRaw(text.slice(rawStart, end)))
  }
  while (index < text.length) {
    const char = text[index]
    if (char === '/' && text[index + 1] === '/') {
      const newline = text.indexOf('\n', index)
      index = newline < 0 ? text.length : newline
      continue
    }
    if (char === '/' && text[index + 1] === '*') {
      const close = text.indexOf('*/', index + 2)
      index = close < 0 ? text.length : close + 2
      continue
    }
    if (char !== '"') {
      index += 1
      continue
    }
    // 字符串字面量：到下一个没被转义的引号为止；碰到换行（JSON 里不合法）就当坏字面量收尾
    let end = index + 1
    while (end < text.length && text[end] !== '"' && text[end] !== '\n') {
      end += text[end] === '\\' ? 2 : 1
    }
    const closed = end < text.length && text[end] === '"'
    const literalEnd = closed ? end + 1 : Math.min(end, text.length)
    flushRaw(index)
    const literal = text.slice(index, literalEnd)
    let decoded: unknown
    try {
      decoded = closed ? JSON.parse(literal) : undefined
    } catch {
      decoded = undefined
    }
    if (typeof decoded === 'string') {
      const masked = maskValue(decoded)
      parts.push(masked === decoded ? literal : JSON.stringify(masked))
    } else {
      parts.push(maskRaw(literal))
    }
    index = literalEnd
    rawStart = literalEnd
  }
  flushRaw(text.length)
  return parts.join('')
}

/**
 * 给 JSON / JSONC 原文打码而不改动原文的其余部分：推送地址密钥与用户主目录。
 *
 * 字符串字面量按 JSON 解码后再打码：斜杠写成反斜杠转义或 \uXXXX 转义的地址在原文上匹配不到
 * 地址规则，解码后才认得出。字面量之外的部分与解码失败的字面量按原文打码。不抛错。
 */
export function maskVerbatimJsonText(text: string, homePath: string): string {
  return maskJsonStringLiterals(
    text,
    value => maskHomeInValue(maskUrlSecrets(value), homePath),
    raw => maskRawSegment(raw, homePath)
  )
}

/**
 * 按原文收一个文本文件，只把用户主目录换成 <HOME>、给推送地址里的密钥打码，不按键名打码。
 * 给项目自带的声明文件用（MFW 的 interface.json）：里面的 path 是项目内的相对路径，是排查资源
 * 加载的关键，按键名规则会被整段换成 ***；带注释的 JSONC 走文本规则还会被改坏。
 * 打码见 maskVerbatimJsonText（字符串字面量解码后再打码，转义写法的地址也认得出）。
 * 放不下时退回 addDiagnosticFile 的截断与脱敏。
 */
export function addVerbatimTextFile(
  state: CollectorState,
  sourcePath: string,
  archivePath: string
): void {
  let stat: fs.Stats
  try {
    stat = fs.statSync(sourcePath)
  } catch (error) {
    logger.debug(`读取诊断文件失败: ${sourcePath}, ${String(error)}`)
    return
  }
  if (!stat.isFile()) {
    return
  }

  const storedLimit = Math.min(entryLimit(state), archiveLimit(state) - state.archiveBytes)
  if (stat.size > storedLimit) {
    addDiagnosticFile(state, sourcePath, archivePath)
    return
  }
  let content: Buffer
  try {
    content = Buffer.from(
      maskVerbatimJsonText(fs.readFileSync(sourcePath, 'utf-8'), os.homedir()),
      'utf-8'
    )
  } catch (error) {
    addSkippedEntry(state, archivePath, stat.size, `读取文本文件失败: ${String(error)}`)
    return
  }
  if (content.byteLength > storedLimit) {
    addDiagnosticFile(state, sourcePath, archivePath)
    return
  }
  addEntry(state, archivePath, stat.size, content, 'included')
}

export function addDirectory(
  state: CollectorState,
  sourceDir: string,
  archiveDir: string,
  options: {
    includeFile?: (sourcePath: string) => boolean
    addFile?: typeof addDiagnosticFile
  } = {}
): boolean {
  if (!fs.existsSync(sourceDir)) {
    return false
  }
  let foundFile = false
  const addFile = options.addFile ?? addDiagnosticFile
  let entries: fs.Dirent[]
  try {
    entries = fs
      .readdirSync(sourceDir, { withFileTypes: true })
      .sort((left, right) => left.name.localeCompare(right.name))
  } catch (error) {
    logger.debug(`读取诊断目录失败: ${sourceDir}, ${String(error)}`)
    return false
  }

  for (const entry of entries) {
    if (entry.isSymbolicLink()) {
      continue
    }

    const sourcePath = path.join(sourceDir, entry.name)
    const archivePath = path.posix.join(archiveDir, entry.name)
    if (entry.isDirectory()) {
      foundFile = addDirectory(state, sourcePath, archivePath, options) || foundFile
    } else if (entry.isFile() && (!options.includeFile || options.includeFile(sourcePath))) {
      addFile(state, sourcePath, archivePath)
      foundFile = true
    }
  }
  return foundFile
}

/**
 * 每个安装收录各自的固定相对路径文件（多安装互不竞争），
 * 归档为 ``<labelPrefix>/<label>/<文件名>``；文件不存在时静默跳过。
 */
export function addPerInstallationFile(
  state: CollectorState,
  installations: Installation[],
  relPath: string,
  labelPrefix: string
): void {
  for (const installation of installations) {
    const archivePath = path.posix.join(labelPrefix, installation.label, path.basename(relPath))
    try {
      const source = resolveReportSource(installation.rootPath, relPath)
      if (source) addDiagnosticFile(state, source, archivePath, { declaredPath: relPath })
    } catch (error) {
      logger.debug(`跳过无法读取的安装文件: ${String(error)}`)
      addSkippedEntry(state, archivePath, 0, '诊断路径无法读取或超出允许目录')
    }
  }
}

/** 后端 debug 顶层通用文件和已声明的专项目录可进入问题包。 */
export function addDebugDirectory(
  state: CollectorState,
  sourceDir: string,
  archiveDir: string,
  ownDirectories: readonly string[] = [],
  includeFile?: (sourcePath: string) => boolean
): boolean {
  if (!fs.existsSync(sourceDir)) {
    return false
  }

  let entries: fs.Dirent[]
  try {
    entries = fs
      .readdirSync(sourceDir, { withFileTypes: true })
      .sort((left, right) => left.name.localeCompare(right.name))
  } catch (error) {
    logger.debug(`读取诊断目录失败: ${sourceDir}, ${String(error)}`)
    return false
  }

  const ownDirs = new Set(ownDirectories)

  let foundFile = false
  for (const entry of entries) {
    if (entry.isSymbolicLink()) {
      continue
    }

    const sourcePath = path.join(sourceDir, entry.name)
    const archivePath = path.posix.join(archiveDir, entry.name)
    if (entry.isDirectory()) {
      if (!ownDirs.has(entry.name)) {
        continue
      }
      foundFile = addDirectory(state, sourcePath, archivePath, { includeFile }) || foundFile
    } else if (entry.isFile() && (!includeFile || includeFile(sourcePath))) {
      addDiagnosticFile(state, sourcePath, archivePath)
      foundFile = true
    }
  }

  return foundFile
}

export function addSanitizedJsonFile(
  state: CollectorState,
  sourcePath: string,
  archivePath: string,
  declaredPath?: string
): boolean {
  if (!fs.existsSync(sourcePath)) {
    return false
  }

  try {
    const bytes = fs.statSync(sourcePath).size
    if (bytes > entryLimit(state)) {
      addSkippedEntry(state, archivePath, bytes, '配置文件超过大小上限')
      return false
    }
    const json = readJson(sourcePath)
    if (json === undefined) {
      addDiagnosticFile(state, sourcePath, archivePath, { declaredPath })
    } else {
      addSanitizedJsonValue(state, json, archivePath, fs.statSync(sourcePath).size)
    }
    return true
  } catch (error) {
    logger.debug(`脱敏配置失败: ${sourcePath}, ${String(error)}`)
    return false
  }
}

/** 把内存里的一段配置脱敏后写进问题包（例如从 ScriptConfig.json 里摘出的单个脚本）。 */
export function addSanitizedJsonValue(
  state: CollectorState,
  value: unknown,
  archivePath: string,
  sourceSize?: number
): void {
  const content = Buffer.from(`${JSON.stringify(sanitizeJsonValue(value), null, 2)}\n`, 'utf-8')
  const remainingBytes = archiveLimit(state) - state.archiveBytes
  if (content.byteLength > entryLimit(state) || content.byteLength > remainingBytes) {
    addSkippedEntry(
      state,
      archivePath,
      sourceSize ?? content.byteLength,
      '脱敏配置超过问题包大小限制'
    )
  } else {
    addEntry(state, archivePath, sourceSize ?? content.byteLength, content, 'included')
  }
}

/**
 * 最后写入的清单：收了哪些文件、哪些因大小限制被截断或跳过。
 * 清单本身很小，不计入总大小限制，保证包里总有它。
 */
export function addReportManifest(
  state: CollectorState,
  archivePath: string,
  details: Record<string, unknown>
): void {
  const manifest = { ...details, entries: state.entries }
  state.zip.addFile(archivePath, Buffer.from(`${JSON.stringify(manifest, null, 2)}\n`, 'utf-8'))
}

interface ArchiveMember {
  name: string
  data: Buffer
  /** 压缩体积上界（缓存，避免分卷重试时反复压缩同一份数据） */
  bound?: number
}

export interface ReportArchiveOptions {
  /** 压缩后超过单卷上限时按条目顺序拆成多个分卷 */
  splitVolumes?: boolean
  /** 写入 manifest.json 的附加字段（清单会记录总卷数、各卷条目与跳过/截断说明） */
  manifest?: Record<string, unknown>
}

/** 估算一个 ZIP 条目实际的字节上界：压缩后数据 + 头、目录与文件名开销。 */
function zipMemberSizeBound(name: string, data: Buffer): number {
  const nameBytes = Buffer.byteLength(name, 'utf8')
  return zlib.deflateRawSync(data).byteLength + 30 + nameBytes + 46 + nameBytes + 22 + 64
}

function memberSizeBound(member: ArchiveMember): number {
  if (member.bound === undefined) member.bound = zipMemberSizeBound(member.name, member.data)
  return member.bound
}

function archiveMembers(state: CollectorState): ArchiveMember[] {
  // AdmZip 内部按条目名排序，读回时不再保留收集顺序；这里按收集记录
  // （state.entries）的顺序还原，分卷才能做到文字/配置优先落入第一卷。
  const entries = new Map(
    state.zip
      .getEntries()
      .filter(entry => !entry.isDirectory)
      .map(entry => [entry.entryName, entry])
  )
  const used = new Set<string>()
  const members: ArchiveMember[] = []
  for (const item of state.entries) {
    if (item.status === 'skipped' || used.has(item.path)) continue
    const entry = entries.get(item.path)
    if (!entry) continue
    used.add(item.path)
    members.push({ name: item.path, data: entry.getData() })
  }
  for (const [name, entry] of entries)
    if (!used.has(name)) members.push({ name, data: entry.getData() })
  return members
}

function buildReportManifest(
  state: CollectorState,
  details: Record<string, unknown>,
  files: string[],
  groups: ArchiveMember[][]
): Buffer {
  const manifest = {
    ...details,
    volumeCount: files.length,
    volumes: files.map((file, index) => ({
      file: path.basename(file),
      entries: (groups[index] ?? []).map(member => member.name),
    })),
    // 原因里可能带系统报错与本机路径，写入清单前同样脱敏
    entries: state.entries.map(entry =>
      entry.reason === undefined ? entry : { ...entry, reason: sanitizeText(entry.reason) }
    ),
  }
  return Buffer.from(`${JSON.stringify(manifest, null, 2)}\n`, 'utf-8')
}

function volumeFileNames(zipPath: string, count: number): string[] {
  if (count <= 1) return [zipPath]
  const extension = path.extname(zipPath)
  const base = extension ? zipPath.slice(0, -extension.length) : zipPath
  const width = Math.max(2, String(count).length)
  return Array.from(
    { length: count },
    (_, index) => `${base}-part${String(index + 1).padStart(width, '0')}${extension || '.zip'}`
  )
}

/**
 * 按条目顺序装入各分卷，首卷预留 manifest 体积。
 * 首条成员单独能装进一卷、但加上清单才超限时，首卷只放清单，把它移到后续分卷。
 */
function packArchiveMembers(
  members: ArchiveMember[],
  volumeLimit: number,
  firstReserve: number
): ArchiveMember[][] {
  const groups: ArchiveMember[][] = []
  let current: ArchiveMember[] = []
  let used = 0
  let capacity = Math.max(1, volumeLimit - firstReserve)
  for (const member of members) {
    const bound = memberSizeBound(member)
    if (used + bound > capacity) {
      if (current.length) {
        groups.push(current)
        current = []
        used = 0
        capacity = volumeLimit
      } else if (capacity < volumeLimit) {
        // 首卷留给 manifest，成员移到后续分卷
        groups.push([])
        capacity = volumeLimit
      }
    }
    current.push(member)
    used += bound
  }
  groups.push(current)
  return groups
}

async function buildVolumeBuffers(groups: ArchiveMember[][], manifest?: Buffer): Promise<Buffer[]> {
  const buffers: Buffer[] = []
  for (const [index, group] of groups.entries()) {
    const zip = new AdmZip()
    for (const member of group) zip.addFile(member.name, member.data)
    if (index === 0 && manifest) zip.addFile(REPORT_MANIFEST_FILE, manifest)
    buffers.push(await zip.toBufferPromise())
  }
  return buffers
}

/** 逐卷先写 `.tmp` 再原子重命名；任一卷失败时清理本次写出的分卷与临时文件。 */
function writeArchiveVolumes(files: string[], buffers: Buffer[]): void {
  const written: string[] = []
  try {
    for (const [index, buffer] of buffers.entries()) {
      const target = files[index]!
      const parent = path.dirname(target)
      if (!fs.existsSync(parent)) fs.mkdirSync(parent, { recursive: true })
      const temporary = `${target}.tmp`
      fs.writeFileSync(temporary, buffer)
      fs.renameSync(temporary, target)
      written.push(target)
    }
  } catch (error) {
    for (const [index, target] of files.entries()) {
      try {
        if (index < written.length) fs.rmSync(target, { force: true })
        fs.rmSync(`${target}.tmp`, { force: true })
      } catch {
        // 清理失败不覆盖原始写入错误
      }
    }
    throw error
  }
}

/**
 * 单个条目即便独占一卷也超过单卷上限（例如难以压缩的大转储）时，
 * 明确记为跳过并从打包内容中移除，让其余有效文件照常导出。
 */
function dropOversizedMember(state: CollectorState, member: ArchiveMember): void {
  const reason = '文件超过单卷大小上限，已跳过'
  const entry = state.entries.find(item => item.path === member.name)
  if (entry) {
    entry.status = 'skipped'
    entry.storedSize = 0
    entry.reason = reason
  } else {
    addSkippedEntry(state, member.name, member.data.byteLength, reason)
  }
  state.archiveBytes = Math.max(0, state.archiveBytes - member.data.byteLength)
}

/**
 * 把已收集并脱敏的条目写入磁盘。未开启分卷时写单个 zipPath；
 * 开启分卷且压缩后超过单卷上限时按条目顺序切成 `<name>-part01.zip`、`-part02.zip`…，
 * manifest.json 放在第一卷并记录各卷清单。返回实际写入的卷路径（单卷为 `[zipPath]`）。
 * 单个条目独占一卷仍超限时记为 skipped 并跳过；全部条目都被跳过时写只含清单的单卷 ZIP。
 */
export async function writeReportArchive(
  state: CollectorState,
  zipPath: string,
  options: ReportArchiveOptions = {}
): Promise<string[]> {
  let members = archiveMembers(state)
  if (options.splitVolumes !== true) {
    if (options.manifest) {
      const buffer = (
        await buildVolumeBuffers(
          [members],
          buildReportManifest(state, options.manifest, [zipPath], [members])
        )
      )[0]!
      writeArchiveVolumes([zipPath], [buffer])
    } else {
      await writeIssueReportZip(state.zip, zipPath)
    }
    return [zipPath]
  }

  const volumeLimit = Math.max(1, state.maxVolumeBytes ?? MAX_VOLUME_BYTES)
  const singleBuffer = (
    await buildVolumeBuffers(
      [members],
      buildReportManifest(state, options.manifest ?? {}, [zipPath], [members])
    )
  )[0]!
  if (singleBuffer.byteLength <= volumeLimit) {
    writeArchiveVolumes([zipPath], [singleBuffer])
    return [zipPath]
  }

  let capacity = volumeLimit
  for (let attempt = 0; attempt < 6; attempt++) {
    const initialGroups = packArchiveMembers(members, capacity, 0)
    const initialNames = volumeFileNames(zipPath, initialGroups.length)
    let reserve = zipMemberSizeBound(
      REPORT_MANIFEST_FILE,
      buildReportManifest(state, options.manifest ?? {}, initialNames, initialGroups)
    )
    let groups = packArchiveMembers(members, capacity, reserve)
    let names = volumeFileNames(zipPath, groups.length)
    let manifest = buildReportManifest(state, options.manifest ?? {}, names, groups)
    const manifestBound = zipMemberSizeBound(REPORT_MANIFEST_FILE, manifest)
    if (manifestBound > reserve) {
      reserve = manifestBound
      groups = packArchiveMembers(members, capacity, reserve)
      names = volumeFileNames(zipPath, groups.length)
      manifest = buildReportManifest(state, options.manifest ?? {}, names, groups)
    }
    const buffers = await buildVolumeBuffers(groups, manifest)
    const overflow = buffers.reduce(
      (largest, buffer) => Math.max(largest, buffer.byteLength - volumeLimit),
      0
    )
    if (overflow <= 0) {
      writeArchiveVolumes(names, buffers)
      return names
    }
    // 单条目独占一卷仍超限：按不含清单的独立 ZIP 判断成员本身，
    // 首卷因清单挤占而超限的成员留给后续分卷。
    const oversized = new Set<ArchiveMember>()
    for (const [index, group] of groups.entries()) {
      if (group.length !== 1 || buffers[index]!.byteLength <= volumeLimit) continue
      const member = group[0]!
      const solo = index === 0 ? (await buildVolumeBuffers([[member]]))[0]! : buffers[index]!
      if (solo.byteLength > volumeLimit) oversized.add(member)
    }
    if (oversized.size > 0) {
      for (const member of oversized) dropOversizedMember(state, member)
      members = members.filter(member => !oversized.has(member))
      capacity = volumeLimit
      continue
    }
    // 估算偏差兜底：收紧每卷容量后重新切分
    capacity = Math.max(1, capacity - overflow - 4096)
  }
  throw new Error('问题包分卷失败：分卷仍超过单卷大小限制')
}

/** 诊断包保留其它证据，历史读取故障明确记入清单；历史读取本身仍抛出异常。 */
export function readReportHistory(
  state: CollectorState,
  dataRoot: string,
  archiveRoot: string
): ReturnType<typeof readHistoryRecords> {
  try {
    return readHistoryRecords(dataRoot)
  } catch (error) {
    const message = sanitizeText(`历史数据库读取失败: ${String(error)}`)
    addSkippedEntry(state, `${archiveRoot}/index`, 0, message)
    // 部分专项没有整包清单，也要把此处的失败原因随现有证据导出。
    addReportManifest(state, `${archiveRoot}/manifest.json`, { report: 'history', error: message })
    return []
  }
}

export function addDiagnosticText(state: CollectorState, text: string, archivePath: string): void {
  const sourceSize = Buffer.byteLength(text, 'utf8')
  const limit = Math.min(entryLimit(state), archiveLimit(state) - state.archiveBytes)
  if (limit <= 0) {
    addSkippedEntry(state, archivePath, sourceSize, '问题包已达到总大小限制')
    return
  }
  const content = Buffer.from(sanitizeText(text), 'utf8')
  if (content.byteLength <= limit) {
    addEntry(state, archivePath, sourceSize, content, 'included')
  } else {
    const header = Buffer.from('[文件过大，仅保留文件末尾内容。]\n', 'utf8')
    if (limit <= header.byteLength) {
      addSkippedEntry(state, archivePath, sourceSize, '问题包剩余空间不足')
      return
    }
    addEntry(
      state,
      `${archivePath}.tail`,
      sourceSize,
      Buffer.concat([header, tailOf(content, limit - header.byteLength)]),
      'truncated',
      '仅保留文件末尾'
    )
  }
}

/** 兜底日志会再次读取数据库，故障也必须随诊断包说明而不阻断其它证据。 */
export function addReportHistoryLog(
  state: CollectorState,
  dataRoot: string,
  record: HistoryRecordRow,
  archivePath: string
): string | undefined {
  try {
    const text = historyLogText(dataRoot, record)
    if (text === undefined) {
      addSkippedEntry(state, archivePath, 0, '历史日志不存在或无法读取')
      return undefined
    }
    addDiagnosticText(state, text, archivePath)
    return state.entries.at(-1)?.path
  } catch (error) {
    const message = sanitizeText(`历史日志读取失败: ${String(error)}`)
    addSkippedEntry(state, archivePath, 0, message)
    addReportManifest(state, `${archivePath}.manifest.json`, {
      report: 'history-log',
      error: message,
    })
    return undefined
  }
}

export function addReportHistoryJson(
  state: CollectorState,
  record: HistoryRecordRow,
  archivePath: string
): void {
  try {
    addSanitizedJsonValue(state, historyRecordJson(record), archivePath)
  } catch (error) {
    const message = sanitizeText(`历史记录解析失败: ${String(error)}`)
    addSkippedEntry(state, archivePath, 0, message)
    addReportManifest(state, `${archivePath}.manifest.json`, {
      report: 'history-record',
      error: message,
    })
  }
}

export function addLatestMasHistoryLog(
  state: CollectorState,
  dataRoots: string[],
  configType?: string
): string | undefined {
  const candidates = dataRoots.flatMap((root, rootIndex) => {
    const names = configType ? currentScriptNames(root, configType) : undefined
    return readReportHistory(state, root, historyArchiveRoot(rootIndex))
      .filter(record => !names || names.has(record.script_name))
      .slice(0, 1)
      .map(record => ({ root, rootIndex, record }))
  })
  candidates.sort(
    (left, right) =>
      right.record.timestamp - left.record.timestamp ||
      right.record.id.localeCompare(left.record.id)
  )
  const latest = candidates[0]
  if (!latest) return undefined
  const archivePath = `${historyArchiveRoot(latest.rootIndex)}/${latest.record.id}/main.log`
  return addReportHistoryLog(state, latest.root, latest.record, archivePath)
}

function currentScriptNames(dataRoot: string, configType: string): Set<string> {
  const document = readBackendDocument(dataRoot, 'scripts.yaml', 'ScriptConfig.json')
  const names = new Set<string>()
  if (!isRecord(document) || !Array.isArray(document.order) || !isRecord(document.data))
    return names
  for (const instance of document.order) {
    if (!isRecord(instance) || instance.type !== configType || typeof instance.uid !== 'string')
      continue
    const config = document.data[instance.uid]
    if (!isRecord(config)) continue
    const legacyName = isRecord(config.Info) ? config.Info.Name : undefined
    const scriptName = isRecord(config.info) ? config.info.name : undefined
    const name = typeof legacyName === 'string' && legacyName ? legacyName : scriptName
    if (typeof name === 'string' && name) names.add(name)
  }
  return names
}

/** 按名称快照匹配当前专项；同名、重命名或删除后的归属限制不由导出端猜测补齐。 */
export function addRecentAdapterHistoryLogs(
  state: CollectorState,
  dataRoots: string[],
  options: {
    configType: string
    limit?: number
    fallbackLatest?: boolean
    includeJson?: boolean
  }
): string[] {
  const seenDatabases = new Set<string>()
  const candidates = dataRoots.flatMap((dataRoot, rootIndex) => {
    const databasePath = path.resolve(dataRoot, 'data', 'history.db').toLowerCase()
    if (seenDatabases.has(databasePath)) return []
    seenDatabases.add(databasePath)
    const names = currentScriptNames(dataRoot, options.configType)
    return readReportHistory(state, dataRoot, historyArchiveRoot(rootIndex))
      .filter(record => names.has(record.script_name))
      .map(record => ({ dataRoot, rootIndex, record }))
  })
  candidates.sort(
    (left, right) =>
      right.record.timestamp - left.record.timestamp ||
      right.record.id.localeCompare(left.record.id)
  )
  const limit = Math.max(options.limit ?? 3, 0)
  const selected = candidates
    .filter(candidate => candidate.record.status === 'error')
    .slice(0, limit)
  if (!selected.length && limit > 0 && options.fallbackLatest && candidates.length)
    selected.push(candidates[0])
  const added: string[] = []
  for (const { dataRoot, rootIndex, record } of selected) {
    const archiveRoot = `${historyArchiveRoot(rootIndex)}/${record.id}`
    addReportHistoryLog(state, dataRoot, record, `${archiveRoot}/main.log`)
    if (options.includeJson !== false)
      addReportHistoryJson(state, record, `${archiveRoot}/record.json`)
    for (const attachment of record.attachments) {
      const archivePath = `${archiveRoot}/${attachment.id}-${path.basename(attachment.display_name)}`
      const source = attachment.available
        ? historyFilePath(dataRoot, attachment.relative_path)
        : undefined
      if (source) addDiagnosticFile(state, source, archivePath)
      else
        addSkippedEntry(
          state,
          archivePath,
          attachment.byte_size,
          attachment.unavailable_reason || '历史附件不可用'
        )
    }
    added.push(
      ...state.entries
        .filter(entry => entry.path.startsWith(`${archiveRoot}/`))
        .map(entry => entry.path)
    )
  }
  return added
}
