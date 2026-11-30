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
  addSanitizedJsonFile,
  discoverInstallations,
  resolveDataRoots,
} from './issueReportCore'
import {
  addRecentInstallationFiles,
  type RecentInstallationFiles,
} from './issueReportFileSelection'
import type { StandardIssueReportRule } from './standardIssueReportRules'

const logger = getLogger('Whimbox问题包')

const LEGACY_RECENT_LOG: RecentInstallationFiles = {
  directory: 'logs',
  archiveDirectory: '',
  prefix: 'whimbox-',
  order: 'modified',
  limit: 1,
}

const LEGACY_SNAPSHOT = {
  directory: 'data/WhimboxBackups/native',
  file: 'config.json',
  archivePath: 'config-snapshot/config.json',
}

function addLatestWhimboxConfigSnapshot(
  state: CollectorState,
  dataRoots: string[],
  snapshot: typeof LEGACY_SNAPSHOT
): void {
  let latest: { sourcePath: string; mtimeMs: number } | undefined

  for (const dataRoot of dataRoots) {
    // 恢复池归档布局：data/WhimboxBackups/native/<指纹桶>/<时间戳>/config.json
    // （app/task/Whimbox/tools/upstream.py 的 backup_root）；指纹桶在主进程侧
    // 不可还原，取全局最新一份透传（仅通用脱敏，不做语义解读）
    let bucketsRoot: string
    let buckets: fs.Dirent[]
    try {
      const source = resolveReportSource(dataRoot, snapshot.directory)
      if (!source) continue
      bucketsRoot = source
      buckets = fs.readdirSync(bucketsRoot, { withFileTypes: true })
    } catch (error) {
      logger.debug(`读取奇想盒恢复池失败: ${String(error)}`)
      continue
    }

    for (const bucket of buckets) {
      if (!bucket.isDirectory()) {
        continue
      }

      const bucketDir = path.join(bucketsRoot, bucket.name)
      let times: fs.Dirent[]
      try {
        times = fs.readdirSync(bucketDir, { withFileTypes: true })
      } catch (error) {
        logger.debug(`读取奇想盒恢复池条目失败: ${bucketDir}, ${String(error)}`)
        continue
      }

      for (const time of times) {
        if (!time.isDirectory()) continue
        try {
          const snapshotPath = resolveReportSource(
            bucketsRoot,
            path.join(bucket.name, time.name, snapshot.file)
          )
          if (!snapshotPath) continue
          const mtimeMs = fs.statSync(snapshotPath).mtimeMs
          if (!latest || mtimeMs > latest.mtimeMs) {
            latest = { sourcePath: snapshotPath, mtimeMs }
          }
        } catch (error) {
          logger.debug(`读取奇想盒配置快照信息失败: ${String(error)}`)
        }
      }
    }
  }

  if (latest) {
    addSanitizedJsonFile(state, latest.sourcePath, `whimbox/${snapshot.archivePath}`, snapshot.file)
  }
}

interface WhimboxIssueReportResult {
  success: boolean
  incompleteCount?: number
  message?: string
  zipPath?: string
  error?: string
}

export function createWhimboxIssueReport(
  appRoot: string,
  zipPath: string,
  rule?: StandardIssueReportRule
): WhimboxIssueReportResult {
  const zip = new AdmZip()
  const state: CollectorState = { zip, entries: [], archiveBytes: 0 }
  const dataRoots = resolveDataRoots(appRoot)
  const installations = discoverInstallations(dataRoots, {
    configType: 'WhimboxConfig',
    pathField: rule?.installationPathField ?? 'RootPath',
    labelPrefix: 'whimbox',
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

  // 每个安装各收自己的滚动日志，备份池只收专项全局的一份最新快照。
  for (const installation of installations) {
    for (const log of rule?.recentInstallationFiles ?? [LEGACY_RECENT_LOG])
      addRecentInstallationFiles(state, installation, 'whimbox', log)
  }
  const snapshot = rule ? rule.latestConfigurationSnapshot : LEGACY_SNAPSHOT
  if (snapshot) addLatestWhimboxConfigSnapshot(state, dataRoots, snapshot)

  try {
    fs.mkdirSync(path.dirname(zipPath), { recursive: true })
    zip.writeZip(zipPath)
    logger.info(`Whimbox 问题包已导出: ${zipPath}`)
    return {
      success: true,
      incompleteCount: state.entries.filter(entry => entry.status !== 'included').length,
      message: `Whimbox 问题包导出成功，已收集 ${state.entries.filter(entry => entry.status !== 'skipped').length} 个文件`,
      zipPath,
    }
  } catch (error) {
    logger.error(`Whimbox 问题包导出失败: ${String(error)}`)
    return {
      success: false,
      error: error instanceof Error ? error.message : String(error),
    }
  }
}
