import { randomUUID } from 'node:crypto'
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

export function volumeFileNames(zipPath: string, count: number): string[] {
  if (count <= 1) return [zipPath]
  const extension = path.extname(zipPath)
  const base = extension ? zipPath.slice(0, -extension.length) : zipPath
  const width = Math.max(2, String(count).length)
  return Array.from(
    { length: count },
    (_, index) => `${base}-part${String(index + 1).padStart(width, '0')}${extension || '.zip'}`
  )
}

/** 压缩完成后才知道是否需要独立目录。单卷只在目标旁暂存一个文件。 */
export async function writeArchiveVolumes(zipPath: string, buffers: Buffer[]): Promise<string[]> {
  const folder = buffers.length > 1 ? createIssueReportVolumeFolder(zipPath) : undefined
  if (!folder) ensureIssueReportDirectory(path.dirname(zipPath))
  const files = volumeFileNames(
    folder ? path.join(folder, path.basename(zipPath)) : zipPath,
    buffers.length
  )
  try {
    for (const [index, target] of files.entries()) {
      const temporary = path.join(path.dirname(target), `.${randomUUID()}.tmp`)
      const file = await fs.promises.open(temporary, 'wx')
      try {
        await file.writeFile(buffers[index]!).finally(() => file.close())
        fs.renameSync(temporary, target)
      } catch (error) {
        await fs.promises.rm(temporary, { force: true }).catch(() => {})
        throw error
      }
    }
    return files
  } catch (error) {
    if (folder) await fs.promises.rm(folder, { recursive: true, force: true }).catch(() => {})
    throw error
  }
}
