import * as fs from 'fs'
import * as path from 'path'

export interface InstallationReportRule {
  installationPathField: 'Path' | 'RootPath' | 'M7APath' | 'SRAPath'
  installationFiles: string[]
  installationImageDirectories: string[]
  diagnosticImageDirectory: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function safePath(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.length <= 240 &&
    value.split('/').every(part => /^[\w.-]+$/.test(part) && part !== '.' && part !== '..')
  )
}

function safePaths(value: unknown): value is string[] {
  return Array.isArray(value) && value.length <= 32 && value.every(safePath)
}

/** 读取指定配置类型的规则。收集器仍以宿主确认的配置类型和诊断目录为边界。 */
export async function fetchInstallationReportRule(
  endpoint: string,
  plugin: string,
  target: { configType: string; archivePrefix: string }
): Promise<InstallationReportRule | undefined> {
  const rule = await fetchIssueReportDeclaration(endpoint, plugin, target)
  if (!rule) return undefined
  const {
    installationPathField,
    installationFiles,
    installationImageDirectories,
    diagnosticImageDirectory,
  } = rule
  if (
    !safePath(diagnosticImageDirectory) ||
    diagnosticImageDirectory.includes('/') ||
    !diagnosticImageDirectory.startsWith(`${target.archivePrefix}-`) ||
    !(
      installationPathField === 'Path' ||
      installationPathField === 'RootPath' ||
      installationPathField === 'M7APath' ||
      installationPathField === 'SRAPath'
    ) ||
    !safePaths(installationFiles) ||
    !installationFiles.every(file => file.toLowerCase().endsWith('.log')) ||
    !safePaths(installationImageDirectories)
  )
    throw new Error('专项问题包规则包含无效路径或不匹配的专项')
  return {
    installationPathField,
    installationFiles,
    installationImageDirectories,
    diagnosticImageDirectory,
  }
}

export async function fetchIssueReportDeclaration(
  endpoint: string,
  plugin: string,
  target: { configType: string; archivePrefix: string }
): Promise<Record<string, unknown> | undefined> {
  const response = await fetch(
    `${endpoint}/api/plugin/issue-report-rules/${encodeURIComponent(plugin)}`,
    { signal: AbortSignal.timeout(3000) }
  )
  if (response.status === 404) return undefined
  if (!response.ok) throw new Error(`读取问题包规则失败: HTTP ${response.status}`)
  const document: unknown = await response.json()
  if (!isRecord(document) || document.version !== 1 || !Array.isArray(document.reports))
    throw new Error('不支持的问题包规则格式')

  const rules = document.reports.filter(
    (rule: unknown): rule is Record<string, unknown> =>
      isRecord(rule) && rule.configType === target.configType
  )
  if (rules.length === 0) return undefined
  const [rule] = rules
  if (rules.length !== 1 || rule.archivePrefix !== target.archivePrefix)
    throw new Error('问题包规则的专项身份无效')
  return rule
}

/** 解析后的文件路径仍须在已授权的真实目录内。 */
export function resolveReportSource(root: string, relativePath: string): string | undefined {
  try {
    const actualRoot = fs.realpathSync(root)
    const source = fs.realpathSync(path.join(actualRoot, relativePath))
    const relative = path.relative(actualRoot, source)
    if (
      !relative ||
      relative === '..' ||
      relative.startsWith(`..${path.sep}`) ||
      path.isAbsolute(relative)
    )
      throw new Error('诊断文件超出允许读取的目录')
    return source
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined
    throw error
  }
}
