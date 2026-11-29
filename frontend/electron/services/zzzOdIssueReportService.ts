import * as fs from 'fs'
import * as path from 'path'
import AdmZip = require('adm-zip')

import { getLogger } from './logger'
import { resolveReportSource } from './issueReportRules'
import type { StandardIssueReportRule } from './standardIssueReportRules'
import {
  CollectorState,
  Installation,
  addDebugDirectory,
  addDirectory,
  addLatestMasHistoryLog,
  addPerInstallationFile,
  addSkippedEntry,
  addSanitizedJsonFile,
  discoverInstallations,
  resolveDataRoots,
} from './issueReportCore'

const logger = getLogger('ZZZ-OD问题包')

// 与 app/task/ZzzOd/AutoProxy.py 的 _ZZZOD_REL_LOG 保持同步
const ZZZOD_REL_LOG_FILE = '.log/log.txt'
export const ZZZOD_REPORT_CONFIGURATION_FILES = ['config/one_dragon.yml'] as const

function addZzzOdConfigs(
  state: CollectorState,
  installations: Installation[],
  files: readonly string[]
): void {
  for (const installation of installations) {
    // 一条龙注册表（含 instance_list、instance_run 等全局设置）
    for (const relative of files) {
      const archivePath = `zzzod/${installation.label}/${relative}`
      try {
        const source = resolveReportSource(installation.rootPath, relative)
        if (source) addSanitizedJsonFile(state, source, archivePath, relative)
      } catch (error) {
        logger.debug(`读取一条龙配置失败: ${String(error)}`)
        addSkippedEntry(state, archivePath, 0, '配置路径无法读取或超出允许目录')
      }
    }
  }
}

interface ZzzOdIssueReportResult {
  success: boolean
  incompleteCount?: number
  message?: string
  zipPath?: string
  error?: string
}

export function createZzzOdIssueReport(
  appRoot: string,
  zipPath: string,
  rule?: StandardIssueReportRule
): ZzzOdIssueReportResult {
  const zip = new AdmZip()
  const state: CollectorState = { zip, entries: [], archiveBytes: 0 }
  const dataRoots = resolveDataRoots(appRoot)
  const installations = discoverInstallations(dataRoots, {
    configType: 'ZzzOdConfig',
    pathField: rule?.installationPathField ?? 'RootPath',
    labelPrefix: 'zzzod',
  })
  addLatestMasHistoryLog(state, dataRoots)

  dataRoots.forEach((dataRoot, index) => {
    addDebugDirectory(
      state,
      path.join(dataRoot, 'debug'),
      index === 0 ? 'logs/auto-mas' : 'logs/auto-mas/backend',
      rule?.diagnosticDirectories
    )
  })

  const runtimeDebugDir = path.join(path.dirname(process.execPath), 'debug')
  const knownDebugDirs = new Set(dataRoots.map(dataRoot => path.resolve(dataRoot, 'debug')))
  if (!knownDebugDirs.has(path.resolve(runtimeDebugDir))) {
    addDirectory(state, runtimeDebugDir, 'logs/frontend-runtime')
  }

  for (const relative of rule?.installationFiles ?? [ZZZOD_REL_LOG_FILE])
    addPerInstallationFile(state, installations, relative, 'zzzod')
  addZzzOdConfigs(
    state,
    installations,
    rule?.installationConfigurationFiles ?? ZZZOD_REPORT_CONFIGURATION_FILES
  )

  try {
    fs.mkdirSync(path.dirname(zipPath), { recursive: true })
    zip.writeZip(zipPath)
    logger.info(`ZZZ-OD 问题包已导出: ${zipPath}`)
    return {
      success: true,
      incompleteCount: state.entries.filter(entry => entry.status !== 'included').length,
      message: `ZZZ-OD 问题包导出成功，已收集 ${state.entries.filter(entry => entry.status !== 'skipped').length} 个文件`,
      zipPath,
    }
  } catch (error) {
    logger.error(`ZZZ-OD 问题包导出失败: ${String(error)}`)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
}
