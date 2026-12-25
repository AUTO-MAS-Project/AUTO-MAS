import * as fs from 'fs'
import * as path from 'path'

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

/**
 * 为本次自动分卷创建独立输出文件夹，避免多次同名导出混入旧分卷。
 * 目录名在所选 ZIP 路径旁生成 `<name>-<yyyymmdd-HHMMSS>`，撞名时追加序号；
 * 只创建新目录，不动已有同名内容。
 */
export function createIssueReportVolumeFolder(zipPath: string, now: Date = new Date()): string {
  const directory = path.dirname(zipPath)
  const base = path.join(directory, path.basename(zipPath, path.extname(zipPath)))
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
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

/**
 * 把本次导出的分卷移动到独立文件夹。移动失败时只清理本次产生的卷，
 * 并尝试移除本次新建的空文件夹，不影响其他内容。
 */
export function moveIssueReportVolumes(volumes: string[], folder: string): string[] {
  const moved: string[] = []
  try {
    for (const volume of volumes) {
      const target = path.join(folder, path.basename(volume))
      fs.renameSync(volume, target)
      moved.push(target)
    }
    return moved
  } catch (error) {
    for (const leftover of [...moved, ...volumes]) {
      try {
        fs.rmSync(leftover, { force: true })
      } catch {
        // 清理残留失败不覆盖原始错误
      }
    }
    try {
      fs.rmdirSync(folder)
    } catch {
      // 文件夹非空或已被移除时保持原样
    }
    throw error
  }
}
