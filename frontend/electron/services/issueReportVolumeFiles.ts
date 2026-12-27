import * as fs from 'fs'
import * as path from 'path'

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

export function ensureIssueReportDirectory(directory: string): void {
  // Windows 即使指定 recursive，对已有盘根调用 mkdir 也可能报 EPERM。
  if (!fs.existsSync(directory)) fs.mkdirSync(directory, { recursive: true })
}

/**
 * 为本次导出创建独立输出文件夹，后续所有卷都直接写进这里，
 * 既不覆盖用户所选 ZIP 旁已有的同名分卷，也避免多次同名导出混入旧分卷。
 * 目录名在所选 ZIP 路径旁生成 `<name>-<yyyymmdd-HHMMSS>`，撞名时追加序号；
 * 只创建新目录，不动已有同名内容。
 */
export function createIssueReportVolumeFolder(zipPath: string, now: Date = new Date()): string {
  const directory = path.dirname(zipPath)
  const base = path.join(directory, path.basename(zipPath, path.extname(zipPath)))
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
  ensureIssueReportDirectory(directory)
  for (let index = 1; ; index++) {
    const folder = index === 1 ? `${base}-${stamp}` : `${base}-${stamp}-${index}`
    try {
      fs.mkdirSync(folder)
      return folder
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
    }
  }
}

/** 本次导出使用的独立输出目录，以及用户所选路径对应的暂存 ZIP 路径。 */
export interface IssueReportOutput {
  folder: string
  stagedZip: string
}

/** 在写入前先确定独立输出目录，避免写到用户所选路径旁时覆盖已有同名分卷。 */
export function prepareIssueReportOutput(
  targetZipPath: string,
  now: Date = new Date()
): IssueReportOutput {
  const folder = createIssueReportVolumeFolder(targetZipPath, now)
  return {
    folder,
    stagedZip: path.join(folder, path.basename(targetZipPath)),
  }
}

/** 清理本次导出创建的独立输出目录；目录由本次导出新建，只包含本轮文件。 */
export function discardIssueReportOutput(folder: string): void {
  try {
    fs.rmSync(folder, { recursive: true, force: true })
  } catch {
    // 清理残留失败不覆盖原始结果
  }
}

/**
 * 单卷导出时把暂存的 ZIP 移回用户所选路径并清理独立目录。
 * 失败时同样清理本次目录，不遗留临时文件，也不改动已有的其他分卷。
 */
export function finalizeSingleIssueReport(
  output: IssueReportOutput,
  targetZipPath: string
): string {
  try {
    fs.renameSync(output.stagedZip, targetZipPath)
  } catch (error) {
    discardIssueReportOutput(output.folder)
    throw error
  }
  discardIssueReportOutput(output.folder)
  return targetZipPath
}
