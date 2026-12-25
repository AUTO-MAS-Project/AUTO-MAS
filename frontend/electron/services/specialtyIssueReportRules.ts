import { getLogger } from './logger'
import { isRecord } from './issueReportCore'
import {
  parseStandardIssueReportRule,
  type StandardIssueReportRule,
} from './standardIssueReportRules'

type InstallationReport = StandardIssueReportRule & {
  kind: 'installation'
  preserveInstallationPaths: boolean
  requireInstallation: boolean
  /** 各安装下按目录收集的截图，每个目录最多保留 limit 张 */
  installationImageDirectories: Array<{ directory: string; limit: number }>
  diagnosticImageDirectory?: string
  history: 'latest' | 'recent-failures' | 'recent-failures-with-json'
  logOnly: boolean
  /** 是否在超过单卷上限时自动分卷；单卷上限由宿主固定 */
  splitVolumes: boolean
  conditionalInstallationFile?: { directMarkers: string[]; nestedRoot: string; file: string }
  engineSources: Array<{
    installationPathField: 'M7APath' | 'SRAPath'
    installationPrefix: string
    sharedRoot?: 'sra-appdata'
    directory: string
    dateName: string
    limit: number
  }>
}

type ReportCollector =
  | InstallationReport
  | { kind: 'framework'; scope: 'project' | 'specialty' }
  | { kind: 'segmented' }

export type SpecialtyIssueReportRule = ReportCollector & {
  configType: string
  displayName: string
  archivePrefix: string
}

type RuleIndex = Map<string, SpecialtyIssueReportRule>
const safeIdentifier = (value: unknown): value is string =>
  typeof value === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(value)

function safePath(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.length <= 240 &&
    value.split('/').every(part => /^[\w.-]+$/.test(part) && part !== '.' && part !== '..')
  )
}

function parsePathList(value: unknown): string[] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 32 || !value.every(safePath))
    throw new Error('专项问题包路径无效')
  return value
}

/** 截图目录兼容旧的字符串写法（只留最新 1 张）和 { directory, limit } 写法。 */
function parseImageDirectories(value: unknown): InstallationReport['installationImageDirectories'] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 32) throw new Error('专项问题包截图目录规则无效')
  return value.map(entry => {
    if (typeof entry === 'string') {
      if (!safePath(entry)) throw new Error('专项问题包截图目录规则无效')
      return { directory: entry, limit: 1 }
    }
    if (
      !isRecord(entry) ||
      !safePath(entry.directory) ||
      typeof entry.limit !== 'number' ||
      !Number.isInteger(entry.limit) ||
      entry.limit < 1 ||
      entry.limit > 20
    )
      throw new Error('专项问题包截图目录规则无效')
    return { directory: entry.directory, limit: entry.limit }
  })
}

// 现有 MAS 数据目录的只读权限。新插件默认只能收自己命名空间里的诊断目录。
const LEGACY_ROOT_GRANTS: Record<string, { diagnosticPrefix?: string; backupDirectory?: string }> =
  {
    maa_adapter: { diagnosticPrefix: 'maa' },
    bettergi_adapter: { diagnosticPrefix: 'bgi' },
    okww_adapter: { diagnosticPrefix: 'okww' },
    oknte_adapter: { diagnosticPrefix: 'oknte' },
    whimbox_adapter: { backupDirectory: 'data/WhimboxBackups/native' },
  }

function parseEngineSources(
  value: unknown,
  pluginName: string
): InstallationReport['engineSources'] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 4) throw new Error('问题包引擎日志来源无效')
  return value.map(source => {
    if (!isRecord(source)) throw new Error('问题包引擎日志来源无效')
    const { installationPathField, installationPrefix, sharedRoot, directory, dateName, limit } =
      source
    const prefix = sharedRoot ?? installationPrefix
    if (
      (installationPathField !== 'M7APath' && installationPathField !== 'SRAPath') ||
      !(
        sharedRoot === undefined ||
        (sharedRoot === 'sra-appdata' && pluginName === 'hsr_adapter')
      ) ||
      !safeIdentifier(prefix) ||
      !safePath(directory) ||
      typeof dateName !== 'string' ||
      !/^[\w.-]{0,80}?(?:yyyy-mm-dd|yyyymmdd)(?:\[_nnn\])?\.log$/.test(dateName) ||
      typeof limit !== 'number' ||
      !Number.isInteger(limit) ||
      limit < 1 ||
      limit > 20
    )
      throw new Error('问题包引擎日志来源无效')
    return {
      installationPathField,
      installationPrefix: prefix,
      sharedRoot,
      directory,
      dateName,
      limit,
    }
  })
}

function parseInstallationReport(
  rule: Record<string, unknown>,
  pluginName: string
): InstallationReport {
  const grants = LEGACY_ROOT_GRANTS[pluginName]
  const diagnosticPrefix = grants?.diagnosticPrefix ?? pluginName
  const configFiles = parsePathList(rule.installationConfigurationFiles)
  if (!configFiles.every(file => /\.(?:json|ya?ml)$/i.test(file)))
    throw new Error('专项问题包只支持文本配置')
  const engineSources = parseEngineSources(rule.engineSources, pluginName)
  const commonRule = parseStandardIssueReportRule(
    engineSources.length && rule.installationPathField === undefined
      ? { ...rule, installationPathField: 'RootPath' }
      : rule,
    { diagnosticPrefix, backupDirectory: grants?.backupDirectory, configurationFiles: configFiles }
  )
  const {
    diagnosticImageDirectory,
    preserveInstallationPaths,
    requireInstallation,
    logOnly,
    splitVolumes,
    hostHistory,
  } = rule
  if (
    !(
      diagnosticImageDirectory === undefined ||
      (safeIdentifier(diagnosticImageDirectory) &&
        diagnosticImageDirectory.startsWith(diagnosticPrefix + '-'))
    ) ||
    ![preserveInstallationPaths, requireInstallation, logOnly, splitVolumes].every(
      value => value === undefined || typeof value === 'boolean'
    ) ||
    !(
      hostHistory === undefined ||
      hostHistory === 'latest' ||
      hostHistory === 'recent-failures' ||
      hostHistory === 'recent-failures-with-json'
    )
  )
    throw new Error('专项问题包收集选项无效')

  let conditionalInstallationFile: InstallationReport['conditionalInstallationFile']
  if (rule.conditionalInstallationFile !== undefined) {
    if (!isRecord(rule.conditionalInstallationFile)) throw new Error('安装布局无效')
    const { directMarkers, nestedRoot, file } = rule.conditionalInstallationFile
    if (!safePath(nestedRoot) || !safePath(file) || !/\.(?:log|txt)$/i.test(file))
      throw new Error('安装布局无效')
    const markers = parsePathList(directMarkers)
    if (!markers.length) throw new Error('安装布局缺少判据')
    conditionalInstallationFile = { directMarkers: markers, nestedRoot, file }
  }
  return {
    ...commonRule,
    kind: 'installation',
    diagnosticImageDirectory,
    installationImageDirectories: parseImageDirectories(rule.installationImageDirectories),
    preserveInstallationPaths: preserveInstallationPaths === true,
    requireInstallation: requireInstallation === true,
    logOnly: logOnly === true,
    splitVolumes: splitVolumes === true,
    history: hostHistory ?? 'latest',
    conditionalInstallationFile,
    engineSources,
  }
}

export function parseSpecialtyIssueReportRule(
  value: unknown,
  pluginName: string,
  configType: string
): SpecialtyIssueReportRule {
  if (!isRecord(value) || value.configType !== configType) throw new Error('专项问题包配置类型无效')
  const { archivePrefix, displayName, frameworkArchive, segmentedArchive } = value
  if (
    !safeIdentifier(archivePrefix) ||
    typeof displayName !== 'string' ||
    displayName.length > 64 ||
    !displayName.trim() ||
    Array.from(displayName).some(character => {
      const code = character.charCodeAt(0)
      return code < 32 || code === 127
    })
  )
    throw new Error('专项问题包缺少有效的归档名')
  const base = { configType, archivePrefix, displayName }
  if (segmentedArchive !== undefined) {
    if (!isRecord(segmentedArchive) || frameworkArchive !== undefined)
      throw new Error('专项问题包分卷规则无效')
    return { ...base, kind: 'segmented' }
  }
  if (frameworkArchive !== undefined) {
    if (
      !isRecord(frameworkArchive) ||
      frameworkArchive.kind !== 'maafw' ||
      !(frameworkArchive.scope === 'project' || frameworkArchive.scope === 'specialty')
    )
      throw new Error('专项问题包框架范围无效')
    return { ...base, kind: 'framework', scope: frameworkArchive.scope }
  }
  return { ...base, ...parseInstallationReport(value, pluginName) }
}

export async function fetchInstalledIssueReportRules(endpoint: string): Promise<RuleIndex> {
  const response = await fetch(`${endpoint}/api/plugin/issue-report-rules`, {
    signal: AbortSignal.timeout(3000),
  })
  if (!response.ok) throw new Error(`读取问题包规则失败: HTTP ${response.status}`)
  const raw: unknown = await response.json()
  if (!isRecord(raw)) throw new Error('专项问题包索引无效')
  const index: RuleIndex = new Map()
  for (const [configType, entry] of Object.entries(raw)) {
    if (!isRecord(entry) || !safeIdentifier(entry.pluginName)) continue
    try {
      index.set(configType, parseSpecialtyIssueReportRule(entry.rule, entry.pluginName, configType))
    } catch (error) {
      // 单个包的声明损坏不影响其他专项。
      getLogger('专项问题包规则').warn(`跳过 ${entry.pluginName} 的无效问题包规则:`, error)
    }
  }
  return index
}
