import * as fs from 'fs'
import * as path from 'path'
import AdmZip = require('adm-zip')

import { getLogger } from './logger'
import { resolveReportSource } from './issueReportRules'
import {
  CollectorState,
  addDebugDirectory,
  addDirectory,
  addLatestMasHistoryLog,
  addPerInstallationFile,
  addSkippedEntry,
  discoverInstallations,
  resolveDataRoots,
} from './issueReportCore'

const logger = getLogger('OK-NTE问题包')

const REPORT_RULE = {
  configType: 'OkNteConfig',
  installationPathField: 'RootPath',
  archivePrefix: 'oknte',
  diagnosticDirectories: ['oknte-account-switch', 'oknte-launcher-start'],
  directInstallationMarkers: ['ok-nte.exe', '_internal'],
  launcherRuntimeDirectory: 'data/apps/ok-nte/working',
  runtimeLog: 'logs/ok-script.log',
  launcherMetadata: 'data/apps/ok-nte/app.json',
} as const

interface OkNteIssueReportResult {
  success: boolean
  incompleteCount?: number
  message?: string
  zipPath?: string
  error?: string
}

export function createOkNteIssueReport(appRoot: string, zipPath: string): OkNteIssueReportResult {
  const zip = new AdmZip()
  const state: CollectorState = { zip, entries: [], archiveBytes: 0 }
  const dataRoots = resolveDataRoots(appRoot)
  const installations = discoverInstallations(dataRoots, {
    configType: REPORT_RULE.configType,
    pathField: REPORT_RULE.installationPathField,
    labelPrefix: REPORT_RULE.archivePrefix,
  })
  addLatestMasHistoryLog(state, dataRoots)

  dataRoots.forEach((dataRoot, index) => {
    addDebugDirectory(
      state,
      path.join(dataRoot, 'debug'),
      index === 0 ? 'logs/auto-mas' : 'logs/auto-mas/backend',
      REPORT_RULE.diagnosticDirectories
    )
  })

  const runtimeDebugDir = path.join(path.dirname(process.execPath), 'debug')
  const knownDebugDirs = new Set(dataRoots.map(dataRoot => path.resolve(dataRoot, 'debug')))
  if (!knownDebugDirs.has(path.resolve(runtimeDebugDir))) {
    addDirectory(state, runtimeDebugDir, 'logs/frontend-runtime')
  }

  for (const installation of installations) {
    const root = installation.rootPath
    const isBody = REPORT_RULE.directInstallationMarkers.every(relative =>
      fs.existsSync(path.join(root, relative))
    )
    let runtimeRoot: string | undefined
    try {
      runtimeRoot = isBody ? root : resolveReportSource(root, REPORT_RULE.launcherRuntimeDirectory)
    } catch (error) {
      logger.debug(`读取 OK-NTE 启动器目录失败: ${String(error)}`)
      addSkippedEntry(state, `oknte/${installation.label}/ok-script.log`, 0, '启动器目录无法读取')
    }
    if (runtimeRoot)
      addPerInstallationFile(
        state,
        [{ ...installation, rootPath: runtimeRoot }],
        REPORT_RULE.runtimeLog,
        REPORT_RULE.archivePrefix
      )
  }
  // 启动器记录随问题包透传，便于区分 Git 与冻结包的更新渠道。
  addPerInstallationFile(
    state,
    installations,
    REPORT_RULE.launcherMetadata,
    REPORT_RULE.archivePrefix
  )

  try {
    fs.mkdirSync(path.dirname(zipPath), { recursive: true })
    zip.writeZip(zipPath)
    logger.info(`OK-NTE 问题包已导出: ${zipPath}`)
    return {
      success: true,
      incompleteCount: state.entries.filter(entry => entry.status !== 'included').length,
      message: `OK-NTE 问题包导出成功，已收集 ${state.entries.filter(entry => entry.status !== 'skipped').length} 个文件`,
      zipPath,
    }
  } catch (error) {
    logger.error(`OK-NTE 问题包导出失败: ${String(error)}`)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
}
