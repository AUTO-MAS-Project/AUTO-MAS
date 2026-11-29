import * as fs from 'fs'
import * as path from 'path'
import AdmZip = require('adm-zip')

import { getLogger } from './logger'
import {
  CollectorState,
  addDebugDirectory,
  addDirectory,
  addLatestMasHistoryLog,
  addPerInstallationFile,
  discoverInstallations,
  resolveDataRoots,
} from './issueReportCore'
import {
  addRecentInstallationFiles,
  type RecentInstallationFiles,
} from './issueReportFileSelection'
import type { StandardIssueReportRule } from './standardIssueReportRules'

const logger = getLogger('OK-WW问题包')

// 与 app/task/Okww/AutoProxy.py 的 _OKWW_REL_LOG_FILE 保持同步
const OKWW_REL_LOG_FILE = 'data/apps/ok-ww/working/logs/ok-script.log'
const LEGACY_LAUNCHER_LOGS: RecentInstallationFiles = {
  directory: 'logs',
  archiveDirectory: 'launcher',
  prefix: 'app.',
  dateSuffix: 'yyyy-mm-dd',
  order: 'name',
  limit: 2,
  text: true,
  reportDirectoryErrors: true,
}

interface OkwwIssueReportResult {
  success: boolean
  incompleteCount?: number
  message?: string
  zipPath?: string
  error?: string
}

export function createOkwwIssueReport(
  appRoot: string,
  zipPath: string,
  rule?: StandardIssueReportRule
): OkwwIssueReportResult {
  const zip = new AdmZip()
  const state: CollectorState = { zip, entries: [], archiveBytes: 0 }
  const dataRoots = resolveDataRoots(appRoot)
  const installations = discoverInstallations(dataRoots, {
    configType: 'OkwwConfig',
    pathField: rule?.installationPathField ?? 'RootPath',
    labelPrefix: 'okww',
  })
  addLatestMasHistoryLog(state, dataRoots)

  dataRoots.forEach((dataRoot, index) => {
    addDebugDirectory(
      state,
      path.join(dataRoot, 'debug'),
      index === 0 ? 'logs/auto-mas' : 'logs/auto-mas/backend',
      rule?.diagnosticDirectories ?? 'okww'
    )
  })

  const runtimeDebugDir = path.join(path.dirname(process.execPath), 'debug')
  const knownDebugDirs = new Set(dataRoots.map(dataRoot => path.resolve(dataRoot, 'debug')))
  if (!knownDebugDirs.has(path.resolve(runtimeDebugDir))) {
    addDirectory(state, runtimeDebugDir, 'logs/frontend-runtime')
  }

  for (const relative of rule?.installationFiles ?? [OKWW_REL_LOG_FILE])
    addPerInstallationFile(state, installations, relative, 'okww')
  // 启动器更新发生在工作日志创建之前，每个安装单独收集启动器日志；
  // 按天滚动的命名排序即日期序，取最近两天以覆盖跨午夜的自更新排查。
  for (const installation of installations) {
    for (const log of rule?.recentInstallationFiles ?? [LEGACY_LAUNCHER_LOGS])
      addRecentInstallationFiles(state, installation, 'okww', log)
  }

  try {
    fs.mkdirSync(path.dirname(zipPath), { recursive: true })
    zip.writeZip(zipPath)
    logger.info(`OK-WW 问题包已导出: ${zipPath}`)
    return {
      success: true,
      incompleteCount: state.entries.filter(entry => entry.status !== 'included').length,
      message: `OK-WW 问题包导出成功，已收集 ${state.entries.filter(entry => entry.status !== 'skipped').length} 个文件`,
      zipPath,
    }
  } catch (error) {
    logger.error(`OK-WW 问题包导出失败: ${String(error)}`)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
}
