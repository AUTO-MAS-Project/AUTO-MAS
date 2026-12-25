import * as fs from 'fs'
import * as path from 'path'
import AdmZip = require('adm-zip')

import {
  addDebugDirectory,
  addDiagnosticFile,
  addDirectory,
  addLatestMasHistoryLog,
  addPerInstallationFile,
  addRecentAdapterHistoryLogs,
  addSanitizedJsonFile,
  addSkippedEntry,
  discoverInstallations,
  resolveDataRoots,
  writeReportArchive,
  type CollectorState,
} from './issueReportCore'
import { addRecentInstallationFiles } from './issueReportFileSelection'
import { resolveReportSource } from './issueReportRules'
import { getLogger } from './logger'
import type { SpecialtyIssueReportRule } from './specialtyIssueReportRules'

const logger = getLogger('专项问题包')
const isImage = (file: string) => /\.(?:png|jpe?g|bmp|webp)$/i.test(file)
const yieldToEventLoop = () => new Promise<void>(resolve => setImmediate(resolve))

type InstallationRule = Extract<SpecialtyIssueReportRule, { kind: 'installation' }>
type SourceDirectory = { root: string; relative: string; archiveDir: string }
type ImageDirectory = SourceDirectory & { limit: number }

function resolveSource(
  state: CollectorState,
  root: string,
  relative: string,
  archivePath: string,
  options?: { allowLinks: boolean }
): string | undefined {
  try {
    return resolveReportSource(root, relative, options)
  } catch (error) {
    logger.debug(`跳过无法读取的诊断路径: ${String(error)}`)
    addSkippedEntry(state, archivePath, 0, '诊断路径无法读取或超出允许目录')
    return undefined
  }
}

/**
 * 按目录收集最近的截图：目录内按修改时间新→旧排序，最多取 limit 张，
 * 并保留原归档相对路径。多个目录各自遵守自己的 limit。
 */
function addRecentImages(state: CollectorState, directories: ImageDirectory[]): void {
  for (const { root, relative, archiveDir, limit } of directories) {
    const sourceDir = resolveSource(state, root, relative, archiveDir)
    if (!sourceDir) continue
    const candidates: Array<{ sourcePath: string; archivePath: string; mtimeMs: number }> = []
    addDirectory(state, sourceDir, archiveDir, {
      includeFile: isImage,
      addFile: (_, sourcePath, archivePath) => {
        try {
          candidates.push({ sourcePath, archivePath, mtimeMs: fs.statSync(sourcePath).mtimeMs })
        } catch {
          addSkippedEntry(state, archivePath, 0, '截图已消失或无法读取')
        }
      },
    })
    candidates.sort(
      (left, right) =>
        right.mtimeMs - left.mtimeMs ||
        (left.archivePath < right.archivePath ? -1 : left.archivePath > right.archivePath ? 1 : 0)
    )
    for (const candidate of candidates.slice(0, limit)) {
      const count = state.entries.length
      addDiagnosticFile(state, candidate.sourcePath, candidate.archivePath)
      if (state.entries.length === count)
        addSkippedEntry(state, candidate.archivePath, 0, '截图已消失或无法读取')
    }
  }
}

function listSnapshotDirectories(state: CollectorState, directory: string, archivePath: string) {
  try {
    return fs.readdirSync(directory, { withFileTypes: true }).filter(entry => entry.isDirectory())
  } catch (error) {
    logger.debug(`读取恢复池条目失败: ${String(error)}`)
    addSkippedEntry(state, archivePath, 0, '配置快照目录无法读取')
    return []
  }
}

function addLatestConfigurationSnapshot(
  state: CollectorState,
  dataRoots: string[],
  archivePrefix: string,
  snapshot: NonNullable<InstallationRule['latestConfigurationSnapshot']>
): void {
  let latest: { sourcePath: string; mtimeMs: number } | undefined
  const archivePath = path.posix.join(archivePrefix, snapshot.archivePath)
  for (const root of dataRoots) {
    const directory = resolveSource(state, root, snapshot.directory, archivePath, {
      allowLinks: false,
    })
    if (!directory) continue
    // 恢复池由指纹桶和时间戳两级组成，只透传其中最新的一份。
    for (const bucket of listSnapshotDirectories(state, directory, archivePath)) {
      const bucketPath = path.join(directory, bucket.name)
      for (const timestamp of listSnapshotDirectories(state, bucketPath, archivePath)) {
        const sourcePath = resolveSource(
          state,
          directory,
          path.join(bucket.name, timestamp.name, snapshot.file),
          archivePath
        )
        if (!sourcePath) continue
        try {
          const mtimeMs = fs.statSync(sourcePath).mtimeMs
          if (!latest || mtimeMs > latest.mtimeMs) latest = { sourcePath, mtimeMs }
        } catch (error) {
          logger.debug(`读取配置快照失败: ${String(error)}`)
          addSkippedEntry(state, archivePath, 0, '配置快照无法读取')
        }
      }
    }
  }
  if (latest) addSanitizedJsonFile(state, latest.sourcePath, archivePath, snapshot.file)
}

function addEngineLogs(state: CollectorState, dataRoots: string[], rule: InstallationRule): void {
  for (const engine of rule.engineSources) {
    let installations = discoverInstallations(dataRoots, {
      configType: rule.configType,
      pathField: engine.installationPathField,
      labelPrefix: engine.installationPrefix,
    })
    if (engine.sharedRoot) {
      const appData = process.env.APPDATA
      installations =
        installations.length && appData && path.isAbsolute(appData)
          ? [{ scriptId: '', label: engine.sharedRoot, rootPath: path.join(appData, 'SRA') }]
          : []
    }
    const pattern = new RegExp(
      '^' +
        engine.dateName
          .replace(/\./g, '\\.')
          .replace('yyyy-mm-dd', '\\d{4}-\\d{2}-\\d{2}')
          .replace('yyyymmdd', '\\d{8}')
          .replace('[_nnn]', '(?:_\\d+)?') +
        '$'
    )
    for (const installation of installations) {
      const archiveDir = path.posix.join(rule.archivePrefix, installation.label, engine.directory)
      const source = resolveSource(state, installation.rootPath, engine.directory, archiveDir)
      if (!source) continue
      try {
        const names = fs
          .readdirSync(source, { withFileTypes: true })
          .filter(entry => entry.isFile() && pattern.test(entry.name))
          .map(entry => entry.name)
          .sort()
          .slice(-engine.limit)
        for (const name of names)
          addDiagnosticFile(state, path.join(source, name), path.posix.join(archiveDir, name), {
            text: true,
          })
      } catch (error) {
        logger.debug(`读取引擎日志目录失败: ${String(error)}`)
        addSkippedEntry(state, archiveDir, 0, '无法读取日志目录')
      }
    }
  }
}

export async function createInstallationIssueReport(
  appRoot: string,
  zipPath: string,
  rule: InstallationRule
) {
  const state: CollectorState = { zip: new AdmZip(), entries: [], archiveBytes: 0 }
  const dataRoots = resolveDataRoots(appRoot)
  const { archivePrefix, diagnosticImageDirectory } = rule
  const installations = discoverInstallations(dataRoots, {
    configType: rule.configType,
    pathField: rule.installationPathField,
    labelPrefix: archivePrefix,
  })
  if (rule.requireInstallation && !installations.length)
    return { success: false, errorCode: 'no-installation' } as const

  // —— 文字类优先：核心日志、历史、MAS 调试日志、配置与版本信息 ——
  for (const relative of rule.installationFiles) {
    if (!rule.preserveInstallationPaths) {
      addPerInstallationFile(state, installations, relative, archivePrefix)
      continue
    }
    // 各安装的核心日志优先。未轮转的备份缺失属常态，读取失败则明确保留跳过记录。
    for (const installation of installations) {
      const archivePath = path.posix.join(archivePrefix, installation.label, relative)
      const source = resolveSource(state, installation.rootPath, relative, archivePath)
      if (!source) continue
      const count = state.entries.length
      addDiagnosticFile(state, source, archivePath, { text: true, declaredPath: relative })
      if (state.entries.length === count) addSkippedEntry(state, archivePath, 0, '核心日志无法读取')
      await yieldToEventLoop()
    }
  }

  if (rule.history === 'latest') addLatestMasHistoryLog(state, dataRoots, rule.configType)
  else
    addRecentAdapterHistoryLogs(state, dataRoots, {
      configType: rule.configType,
      fallbackLatest: true,
      includeJson: rule.history === 'recent-failures-with-json',
    })

  const debugDirectories: Array<{ sourceDir: string; archiveDir: string }> = []
  for (const [index, dataRoot] of dataRoots.entries()) {
    const archiveDir = index === 0 ? 'logs/auto-mas' : 'logs/auto-mas/backend'
    const sourceDir = resolveSource(state, dataRoot, 'debug', archiveDir, { allowLinks: false })
    if (sourceDir) debugDirectories.push({ sourceDir, archiveDir })
  }
  const executableDirectory = path.dirname(process.execPath)
  const runtimeDebugDir = path.join(executableDirectory, 'debug')
  if (!dataRoots.some(root => path.resolve(root, 'debug') === path.resolve(runtimeDebugDir))) {
    const sourceDir = resolveSource(state, executableDirectory, 'debug', 'logs/frontend-runtime', {
      allowLinks: false,
    })
    if (sourceDir) debugDirectories.push({ sourceDir, archiveDir: 'logs/frontend-runtime' })
  }
  const ownDiagnosticDirectories = diagnosticImageDirectory
    ? [...rule.diagnosticDirectories, diagnosticImageDirectory]
    : rule.diagnosticDirectories

  for (const { sourceDir, archiveDir } of debugDirectories) {
    addDebugDirectory(
      state,
      sourceDir,
      archiveDir,
      ownDiagnosticDirectories,
      file => (!rule.logOnly || /\.log(?:\.zip)?$/i.test(file)) && !isImage(file)
    )
    await yieldToEventLoop()
  }

  addEngineLogs(state, dataRoots, rule)
  for (const installation of installations) {
    const archiveRoot = path.posix.join(archivePrefix, installation.label)
    const conditional = rule.conditionalInstallationFile
    if (conditional) {
      const direct = conditional.directMarkers.every(marker =>
        fs.existsSync(path.join(installation.rootPath, marker))
      )
      const rootPath = direct
        ? installation.rootPath
        : resolveSource(
            state,
            installation.rootPath,
            conditional.nestedRoot,
            path.posix.join(archiveRoot, conditional.file)
          )
      if (rootPath)
        addPerInstallationFile(
          state,
          [{ ...installation, rootPath }],
          conditional.file,
          archivePrefix
        )
    }
    for (const relative of rule.installationConfigurationFiles) {
      const archivePath = path.posix.join(
        archiveRoot,
        conditional ? path.posix.basename(relative) : relative
      )
      const source = resolveSource(state, installation.rootPath, relative, archivePath)
      if (source) addSanitizedJsonFile(state, source, archivePath, relative)
    }
    await yieldToEventLoop()
  }
  if (rule.latestConfigurationSnapshot)
    addLatestConfigurationSnapshot(
      state,
      dataRoots,
      archivePrefix,
      rule.latestConfigurationSnapshot
    )

  // 滚动日志与文字证据一起优先导出，只有崩溃转储这类重型文件垫底
  for (const installation of installations) {
    for (const recent of rule.recentInstallationFiles) {
      if (recent.extension === '.dmp') continue
      addRecentInstallationFiles(state, installation, archivePrefix, recent)
    }
    await yieldToEventLoop()
  }

  // —— 图片类其次：各目录按修改时间新→旧，只留自己的最近 N 张 ——
  for (const { sourceDir, archiveDir } of debugDirectories) {
    addDebugDirectory(state, sourceDir, archiveDir, ownDiagnosticDirectories, file => {
      if (!isImage(file)) return false
      return !(
        diagnosticImageDirectory &&
        path.relative(sourceDir, file).split(path.sep)[0] === diagnosticImageDirectory
      )
    })
    await yieldToEventLoop()
  }

  if (diagnosticImageDirectory)
    addRecentImages(
      state,
      debugDirectories.map(({ sourceDir, archiveDir }) => ({
        root: sourceDir,
        relative: diagnosticImageDirectory,
        archiveDir: path.posix.join(archiveDir, diagnosticImageDirectory),
        limit: 1,
      }))
    )

  for (const installation of installations) {
    const archiveRoot = path.posix.join(archivePrefix, installation.label)
    addRecentImages(
      state,
      rule.installationImageDirectories.map(({ directory, limit }) => ({
        root: installation.rootPath,
        relative: directory,
        archiveDir: path.posix.join(archiveRoot, directory),
        limit,
      }))
    )
    await yieldToEventLoop()
  }

  // —— 重型文件垫底：可能的崩溃转储 ——
  for (const installation of installations) {
    for (const recent of rule.recentInstallationFiles) {
      if (recent.extension !== '.dmp') continue
      addRecentInstallationFiles(state, installation, archivePrefix, recent)
    }
    await yieldToEventLoop()
  }

  const collectedCount = state.entries.filter(entry => entry.status !== 'skipped').length
  if (rule.requireInstallation && !collectedCount)
    return { success: false, errorCode: 'no-files' } as const
  const volumes = await writeReportArchive(state, zipPath, {
    splitVolumes: rule.splitVolumes,
    manifest: rule.splitVolumes
      ? {
          report: 'installation',
          configType: rule.configType,
          archivePrefix: rule.archivePrefix,
          displayName: rule.displayName,
        }
      : undefined,
  })
  // 分卷时可能跳过单条目超限的文件，按最终清单重新统计
  return {
    success: true,
    collectedCount: state.entries.filter(entry => entry.status !== 'skipped').length,
    incompleteCount: state.entries.filter(entry => entry.status !== 'included').length,
    zipPath: volumes[0] ?? zipPath,
    volumes,
  } as const
}
