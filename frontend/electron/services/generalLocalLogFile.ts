import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'

function isScope(root: string): boolean {
  const resolved = path.resolve(root)
  return (
    path.isAbsolute(root) &&
    resolved !== path.parse(resolved).root &&
    (process.platform !== 'win32' || path.parse(root).root.length > 1)
  )
}

function isChild(root: string, target: string): boolean {
  const relative = path.relative(root, target)
  return (
    relative !== '' &&
    relative !== '..' &&
    !relative.startsWith('..' + path.sep) &&
    !path.isAbsolute(relative)
  )
}

/** null 表示当前宿主没有可用的 LocalAppData；只检查对话框选中的普通日志文件。 */
export async function checkGeneralLocalLogFile(
  target: unknown,
  root = process.platform === 'win32' ? process.env.LOCALAPPDATA : undefined
): Promise<boolean | null> {
  if (!root || !isScope(root)) return null
  if (typeof target !== 'string' || !path.isAbsolute(target) || !isChild(root, target)) return false
  try {
    const [base, file] = await Promise.all([realpath(root), realpath(target)])
    // 后端还会解引用 .lnk；不能把目录联接或快捷方式作为越出新增根的入口。
    return (
      isScope(base) &&
      isChild(base, file) &&
      path.extname(target).toLowerCase() !== '.lnk' &&
      path.extname(file).toLowerCase() !== '.lnk' &&
      (await stat(file)).isFile()
    )
  } catch {
    return false
  }
}
