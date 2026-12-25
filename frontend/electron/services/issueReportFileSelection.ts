import * as fs from 'fs'
import * as path from 'path'

import {
  addDiagnosticFile,
  addSkippedEntry,
  type CollectorState,
  type Installation,
} from './issueReportCore'
import { getLogger } from './logger'
import { resolveReportSource } from './issueReportRules'

const logger = getLogger('问题包文件选择')

export interface RecentInstallationFiles {
  directory: string
  archiveDirectory: string
  prefix: string
  extension?: string
  dateSuffix?: 'yyyy-mm-dd'
  order: 'modified' | 'name'
  limit: number
  reportDirectoryErrors?: true
}

function matchesRule(name: string, rule: RecentInstallationFiles): boolean {
  if (!name.startsWith(rule.prefix)) return false
  if (rule.extension && !name.toLowerCase().endsWith(rule.extension)) return false
  if (!rule.dateSuffix) return true
  const basename = rule.extension ? name.slice(0, -rule.extension.length) : name
  return /^\d{4}-\d{2}-\d{2}$/.test(basename.slice(rule.prefix.length))
}

/** 选取每个安装自己的滚动日志，源目录须位于该安装的真实路径内。 */
export function addRecentInstallationFiles(
  state: CollectorState,
  installation: Installation,
  archivePrefix: string,
  rule: RecentInstallationFiles
): void {
  const archiveDirectory = path.posix.join(archivePrefix, installation.label, rule.archiveDirectory)
  let directory: string
  let entries: fs.Dirent[]
  try {
    const source = resolveReportSource(installation.rootPath, rule.directory)
    if (!source) return
    directory = source
    entries = fs.readdirSync(directory, { withFileTypes: true })
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
    logger.debug(`无法读取专项日志目录: ${String(error)}`)
    if (rule.reportDirectoryErrors) addSkippedEntry(state, archiveDirectory, 0, '无法读取日志目录')
    return
  }

  const files: { name: string; modified: number }[] = []
  for (const entry of entries) {
    if (!entry.isFile() || !matchesRule(entry.name, rule)) continue
    try {
      const modified =
        rule.order === 'modified' ? fs.statSync(path.join(directory, entry.name)).mtimeMs : 0
      files.push({ name: entry.name, modified })
    } catch (error) {
      logger.debug(`读取日志时间失败: ${String(error)}`)
    }
  }
  if (rule.order === 'modified') {
    files.sort((left, right) => right.modified - left.modified)
  } else {
    files.sort((left, right) => (left.name < right.name ? -1 : left.name > right.name ? 1 : 0))
  }
  const selected = rule.order === 'modified' ? files.slice(0, rule.limit) : files.slice(-rule.limit)
  for (const { name } of selected) {
    // 崩溃转储这样的二进制文件按原字节收集，不能被当作文本重写或截尾
    const archivePath = path.posix.join(archiveDirectory, name)
    addDiagnosticFile(state, path.join(directory, name), archivePath, {
      text: rule.extension !== '.dmp',
    })
  }
}
