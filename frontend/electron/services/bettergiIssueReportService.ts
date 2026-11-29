import * as fs from 'fs'
import * as path from 'path'
import AdmZip = require('adm-zip')

import { getLogger } from './logger'
import {
  CollectorState,
  addDebugDirectory,
  addDirectory,
  addLatestMasHistoryLog,
  discoverInstallations,
  resolveDataRoots,
} from './issueReportCore'
import {
  addRecentInstallationFiles,
  type RecentInstallationFiles,
} from './issueReportFileSelection'
import type { StandardIssueReportRule } from './standardIssueReportRules'

const logger = getLogger('BetterGI问题包')

// BetterGI 的 Serilog 按天滚动。旧插件未声明规则时保留相同的名称和筛选顺序。
const LEGACY_RECENT_LOG: RecentInstallationFiles = {
  directory: 'log',
  archiveDirectory: 'log',
  prefix: 'better-genshin-impact',
  extension: '.log',
  order: 'modified',
  limit: 1,
}

interface BetterGIIssueReportResult {
  success: boolean
  incompleteCount?: number
  message?: string
  zipPath?: string
  error?: string
}

export function createBetterGIIssueReport(
  appRoot: string,
  zipPath: string,
  reportRule?: StandardIssueReportRule
): BetterGIIssueReportResult {
  const zip = new AdmZip()
  const state: CollectorState = { zip, entries: [], archiveBytes: 0 }
  const dataRoots = resolveDataRoots(appRoot)
  const installations = discoverInstallations(dataRoots, {
    configType: 'BetterGIConfig',
    pathField: reportRule?.installationPathField ?? 'RootPath',
    labelPrefix: 'bettergi',
  })
  addLatestMasHistoryLog(state, dataRoots)

  // 后端 debug 目录含 MAS 切号的 OCR 诊断（debug/bgi-account-switch/ 的
  // switch-detail-*.log 与错误截图），是定位切号/OCR 问题的关键材料；
  // 其他专项（okww/oknte/maaend）的诊断子目录不收
  dataRoots.forEach((dataRoot, index) => {
    addDebugDirectory(
      state,
      path.join(dataRoot, 'debug'),
      index === 0 ? 'logs/auto-mas' : 'logs/auto-mas/backend',
      reportRule?.diagnosticDirectories ?? 'bettergi'
    )
  })

  const runtimeDebugDir = path.join(path.dirname(process.execPath), 'debug')
  const knownDebugDirs = new Set(dataRoots.map(dataRoot => path.resolve(dataRoot, 'debug')))
  if (!knownDebugDirs.has(path.resolve(runtimeDebugDir))) {
    addDirectory(state, runtimeDebugDir, 'logs/frontend-runtime')
  }

  // 每个安装各收自己的滚动日志，避免 A 安装刚运行完掩盖 B 的失败证据。
  for (const installation of installations) {
    for (const rule of reportRule?.recentInstallationFiles ?? [LEGACY_RECENT_LOG])
      addRecentInstallationFiles(state, installation, 'bettergi', rule)
  }

  try {
    fs.mkdirSync(path.dirname(zipPath), { recursive: true })
    zip.writeZip(zipPath)
    logger.info(`BetterGI 问题包已导出: ${zipPath}`)
    return {
      success: true,
      incompleteCount: state.entries.filter(entry => entry.status !== 'included').length,
      message: `BetterGI 问题包导出成功，已收集 ${state.entries.filter(entry => entry.status !== 'skipped').length} 个文件`,
      zipPath,
    }
  } catch (error) {
    logger.error(`BetterGI 问题包导出失败: ${String(error)}`)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
}
