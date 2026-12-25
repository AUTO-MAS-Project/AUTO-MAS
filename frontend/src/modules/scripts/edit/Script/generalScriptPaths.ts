// 通用脚本编辑页的路径处理工具（原样从 GeneralScriptEdit.vue 挪出）
export const pathUtils = {
  // 检查路径是否为绝对路径
  isAbsolute(pathStr: string): boolean {
    if (!pathStr || pathStr === '.') return false
    // Windows: C:\ 或 D:\ 等
    // Unix/Linux: /
    return /^[a-zA-Z]:[\\/]/.test(pathStr) || pathStr.startsWith('/')
  },

  // 获取相对路径
  getRelativePath(from: string, to: string): string {
    if (!from || !to || from === '.' || to === '.') return '.'

    // 确保都是绝对路径
    if (!this.isAbsolute(from) || !this.isAbsolute(to)) return to

    // 规范化路径分隔符为 /
    const normalizePath = (p: string) => p.replace(/\\/g, '/')
    const posix = from.startsWith('/')
    if (posix !== to.startsWith('/')) return to
    const fromNorm = posix ? from : normalizePath(from)
    const toNorm = posix ? to : normalizePath(to)

    // 分割路径
    const fromParts = fromNorm.split('/').filter(Boolean)
    const toParts = toNorm.split('/').filter(Boolean)

    // Windows 驱动器字母处理
    if (
      !posix &&
      fromParts[0] &&
      fromParts[0].includes(':') &&
      toParts[0] &&
      toParts[0].includes(':')
    ) {
      if (fromParts[0].toLowerCase() !== toParts[0].toLowerCase()) {
        // 不同驱动器，返回绝对路径
        return to
      }
    }

    // 找到公共前缀
    let commonLength = 0
    const minLength = Math.min(fromParts.length, toParts.length)
    for (let i = 0; i < minLength; i++) {
      if (
        posix
          ? fromParts[i] === toParts[i]
          : fromParts[i].toLowerCase() === toParts[i].toLowerCase()
      ) {
        commonLength++
      } else {
        break
      }
    }

    // 构建相对路径
    const upLevels = fromParts.length - commonLength
    const downParts = toParts.slice(commonLength)

    const relativeParts = []
    for (let i = 0; i < upLevels; i++) {
      relativeParts.push('..')
    }
    relativeParts.push(...downParts)

    return relativeParts.length === 0 ? '.' : relativeParts.join('/')
  },

  // 解析相对路径为绝对路径
  resolvePath(basePath: string, relativePath: string): string {
    if (!basePath || basePath === '.' || !relativePath || relativePath === '.') {
      return relativePath || '.'
    }

    // 如果 relativePath 已经是绝对路径，直接返回
    if (this.isAbsolute(relativePath)) {
      return relativePath
    }

    // 规范化路径分隔符
    const normalizePath = (p: string) => p.replace(/\\/g, '/')
    const posix = basePath.startsWith('/')
    const baseNorm = posix ? basePath : normalizePath(basePath)
    const relativeNorm = posix ? relativePath : normalizePath(relativePath)

    // 分割路径
    const baseParts = baseNorm.split('/').filter(Boolean)
    const relativeParts = relativeNorm.split('/').filter(Boolean)

    // 处理相对路径
    for (const part of relativeParts) {
      if (part === '..') {
        if (
          posix ||
          baseParts.length > 1 ||
          (baseParts.length === 1 && !baseParts[0].includes(':'))
        ) {
          baseParts.pop()
        }
      } else if (part !== '.') {
        baseParts.push(part)
      }
    }

    // 重新组合路径
    if (posix) return '/' + baseParts.join('/')
    let result = baseParts.join('/')

    // 对于 Windows 路径，确保驱动器字母格式正确
    if (result.includes(':')) {
      // 移除多余的斜杠并确保正确格式
      result = result.replace(/\/+/g, '/')
      result = result.replace(/^([a-zA-Z]):\/+/, '$1:/')

      // 如果只有驱动器字母，添加根路径斜杠
      if (/^[a-zA-Z]:$/.test(result)) {
        result += '/'
      }
    } else if (!result.startsWith('/')) {
      // 对于非 Windows 路径，确保以 / 开头
      result = '/' + result
    }

    // 最终规范化处理
    return this.normalizePath(result)
  },

  // 检查路径是否在根目录下
  isSubPath(rootPath: string, targetPath: string): boolean {
    if (!rootPath || !targetPath || rootPath === '.' || targetPath === '.') return false

    // 确保都是绝对路径
    if (!this.isAbsolute(rootPath) || !this.isAbsolute(targetPath)) return false

    const normalizePath = (p: string) => p.replace(/\\/g, '/').toLowerCase()
    const posix = rootPath.startsWith('/')
    if (posix !== targetPath.startsWith('/')) return false
    const rootNorm = posix ? rootPath : normalizePath(rootPath)
    const targetNorm = posix ? targetPath : normalizePath(targetPath)

    // 确保路径以 / 结尾以进行精确匹配
    const rootWithSlash = rootNorm.endsWith('/') ? rootNorm : rootNorm + '/'
    const targetWithSlash = targetNorm.endsWith('/') ? targetNorm : targetNorm + '/'

    return targetWithSlash.startsWith(rootWithSlash) || rootNorm === targetNorm
  },

  // 将 Windows 路径转换为标准格式
  normalizePath(pathStr: string): string {
    if (!pathStr || pathStr === '.') return pathStr

    if (pathStr.startsWith('/')) return pathStr.replace(/\/+/g, '/').replace(/(.+)\/$/, '$1')

    // 替换反斜杠为正斜杠
    let normalized = pathStr.replace(/\\/g, '/')

    // 移除多余的斜杠，但保留驱动器字母后的单个冒号
    normalized = normalized.replace(/\/+/g, '/')

    // 确保 Windows 驱动器路径格式正确 (例如 C:/path)
    normalized = normalized.replace(/^([a-zA-Z]):\/+/, '$1:/')

    // 移除末尾的斜杠（除非是根目录）
    if (normalized.length > 1 && normalized.endsWith('/')) {
      normalized = normalized.slice(0, -1)
    }

    return normalized
  },
}

// 只记录确属旧脚本根的日志路径。不同盘或 UNC 的绝对路径不是可迁移的相对路径。
export function generalLogPathRelation(root: string, target: string | null) {
  if (!target || target === '.') return ''
  const unc = /^(?:\\\\|\/\/)/
  if (!pathUtils.isAbsolute(target) && !unc.test(target)) return target
  const windows = /^[a-z]:[\\/]/i.test(root) || unc.test(root)
  const normalize = (value: string) => (windows ? value.replace(/\\/g, '/') : value)
  const prefix = normalize(root).replace(/\/+$/, '') + '/'
  const absolute = normalize(target)
  const inside = windows
    ? absolute.toLowerCase().startsWith(prefix.toLowerCase())
    : absolute.startsWith(prefix)
  return inside ? absolute.slice(prefix.length) : ''
}

// 所有通用脚本选择器保留原有根目录与 Roaming 规则；Local 只在日志选择入口检查。
export function generalPathLocation(root: string | null, roaming: string, target: string) {
  if (!target || target === '.') return 'allowed'
  if (!root || root === '.') return 'missing-root'
  return [root, roaming].some(base => pathUtils.isSubPath(base, target)) ? 'allowed' : 'outside'
}

export async function pickGeneralLogFile(
  api: Pick<import('@/platform/types/electron').ElectronAPI, 'selectFile' | 'checkGeneralLocalLogFile'>,
  root: string | null,
  roaming: string
) {
  const [target] = (await api.selectFile()) ?? []
  if (!target) return { status: 'canceled' } as const
  const location = generalPathLocation(root, roaming, target)
  if (location === 'missing-root') return { status: location } as const
  if (location === 'allowed')
    return { status: 'selected', path: pathUtils.normalizePath(target) } as const

  const local = await api.checkGeneralLocalLogFile(target)
  if (local) {
    // 保留重定向 UNC 路径的双分隔符；实际路径照常由后端规范化。
    return { status: 'selected', path: target.replace(/\\/g, '/') } as const
  }
  return { status: local === null ? 'outside' : 'outside-local' } as const
}
