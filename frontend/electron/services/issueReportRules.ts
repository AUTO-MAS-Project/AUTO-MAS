import * as fs from 'fs'
import * as path from 'path'

/** 解析后的文件路径仍须在已授权的真实目录内。 */
export function resolveReportSource(
  root: string,
  relativePath: string,
  options: { allowLinks?: boolean } = {}
): string | undefined {
  try {
    const actualRoot = fs.realpathSync(root)
    const expected = path.resolve(actualRoot, relativePath)
    const source = fs.realpathSync(expected)
    const relative = path.relative(actualRoot, source)
    if (
      !relative ||
      relative === '..' ||
      relative.startsWith(`..${path.sep}`) ||
      path.isAbsolute(relative) ||
      (options.allowLinks === false && path.relative(expected, source) !== '')
    )
      throw new Error('诊断文件超出允许读取的目录')
    return source
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined
    throw error
  }
}
