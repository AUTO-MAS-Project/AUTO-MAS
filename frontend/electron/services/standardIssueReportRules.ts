import { isRecord } from './issueReportCore'
import type { RecentInstallationFiles } from './issueReportFileSelection'

interface StandardIssueReportOwnership {
  diagnosticPrefix: string
  backupDirectory?: string
  configurationFiles?: readonly string[]
}

export interface StandardIssueReportRule {
  installationPathField: 'RootPath' | 'Path'
  installationFiles: string[]
  recentInstallationFiles: RecentInstallationFiles[]
  diagnosticDirectories: string[]
  installationConfigurationFiles: string[]
  latestConfigurationSnapshot?: { directory: string; file: string; archivePath: string }
}

function safeName(value: unknown): value is string {
  return (
    typeof value === 'string' && /^[\w.-]{1,120}$/.test(value) && value !== '.' && value !== '..'
  )
}

function safePath(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 240 && value.split('/').every(safeName)
}

function paths(value: unknown, allowed: (value: string) => boolean): string[] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 32 || !value.every(v => safePath(v) && allowed(v)))
    throw new Error('专项问题包规则的文件路径无效')
  return value
}

function parseRecentInstallationFiles(value: unknown): RecentInstallationFiles[] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 16) throw new Error('专项问题包滚动日志规则无效')
  return value.map(rule => {
    if (!isRecord(rule)) throw new Error('专项问题包滚动日志规则无效')
    const {
      directory,
      archiveDirectory,
      prefix,
      extension,
      dateSuffix,
      order,
      limit,
      reportDirectoryErrors,
    } = rule
    if (
      !safePath(directory) ||
      !(archiveDirectory === '' || safePath(archiveDirectory)) ||
      !safeName(prefix) ||
      !(extension === undefined || (safeName(extension) && extension.startsWith('.'))) ||
      !(dateSuffix === undefined || dateSuffix === 'yyyy-mm-dd') ||
      !(order === 'name' || order === 'modified') ||
      typeof limit !== 'number' ||
      !Number.isInteger(limit) ||
      limit < 1 ||
      limit > 20 ||
      !(reportDirectoryErrors === undefined || reportDirectoryErrors === true)
    )
      throw new Error('专项问题包滚动日志规则无效')
    const normalizedExtension = extension?.toLowerCase()
    // 崩溃转储按“最新一份”收录，不允许多份占满问题包
    if (normalizedExtension === '.dmp' && limit !== 1) throw new Error('专项问题包滚动日志规则无效')
    return {
      directory,
      archiveDirectory,
      prefix,
      extension: normalizedExtension,
      dateSuffix,
      order,
      limit,
      reportDirectoryErrors,
    }
  })
}

/** 仅允许在专项自己的目录里选择日志和已登记的配置快照。 */
export function parseStandardIssueReportRule(
  rule: Record<string, unknown>,
  ownership: StandardIssueReportOwnership
): StandardIssueReportRule {
  const { installationPathField, latestConfigurationSnapshot } = rule
  if (installationPathField !== 'RootPath' && installationPathField !== 'Path')
    throw new Error('专项问题包安装目录字段无效')

  let snapshot: StandardIssueReportRule['latestConfigurationSnapshot']
  if (latestConfigurationSnapshot !== undefined) {
    if (!isRecord(latestConfigurationSnapshot)) throw new Error('专项配置快照规则无效')
    const { directory, file, archivePath } = latestConfigurationSnapshot
    if (
      !safePath(directory) ||
      directory !== ownership.backupDirectory ||
      !safeName(file) ||
      !file.toLowerCase().endsWith('.json') ||
      !safePath(archivePath)
    )
      throw new Error('专项配置快照超出允许读取的范围')
    snapshot = { directory, file, archivePath }
  }
  return {
    installationPathField,
    installationFiles: paths(rule.installationFiles, file => /\.(?:log|txt)$/i.test(file)),
    recentInstallationFiles: parseRecentInstallationFiles(rule.recentInstallationFiles),
    diagnosticDirectories: paths(
      rule.diagnosticDirectories,
      file => safeName(file) && file.startsWith(ownership.diagnosticPrefix + '-')
    ),
    installationConfigurationFiles: paths(
      rule.installationConfigurationFiles,
      file => ownership.configurationFiles?.includes(file) ?? false
    ),
    latestConfigurationSnapshot: snapshot,
  }
}
