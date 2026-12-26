import { randomUUID } from 'node:crypto'
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { isAbsolute, join } from 'node:path'

// 与 Runtime 的 package-index 目录及 Python package_indexes 共用键。缓存不能提供 URL。
const indexes = new Map([
  ['pypi', 'https://pypi.org/simple/'],
  ['aliyun', 'https://mirrors.aliyun.com/pypi/simple/'],
  ['tsinghua', 'https://pypi.tuna.tsinghua.edu.cn/simple/'],
  ['tencent', 'https://mirrors.cloud.tencent.com/pypi/simple/'],
  ['ustc', 'https://pypi.mirrors.ustc.edu.cn/simple/'],
  ['huawei', 'https://mirrors.huaweicloud.com/repository/pypi/simple/'],
])

export async function pypiSources(userData?: string) {
  let preferred: string | undefined
  if (userData && isAbsolute(userData)) {
    try {
      const record = JSON.parse(await readFile(join(userData, 'pypi-source.json'), 'utf8'))
      preferred = record.lastSuccessfulSource
    } catch {
      // 首次运行、文件损坏或不可读时使用官方源起步。
    }
  }
  const ordered = new Map<string, string>()
  if (preferred && indexes.has(preferred)) ordered.set(preferred, indexes.get(preferred)!)
  for (const [key, url] of indexes) ordered.set(key, url)
  return ordered
}

export async function rememberPypiSource(userData: string | undefined, key: string) {
  if (!userData || !isAbsolute(userData) || !indexes.has(key)) return
  const temp = join(userData, 'pypi-source.' + randomUUID() + '.tmp')
  try {
    await mkdir(userData, { recursive: true })
    await writeFile(temp, JSON.stringify({ lastSuccessfulSource: key }), { flag: 'wx' })
    await rename(temp, join(userData, 'pypi-source.json'))
  } catch {
    // 仅优化下次的尝试顺序，保存失败不影响当前业务。
    await rm(temp, { force: true }).catch(() => undefined)
  }
}
