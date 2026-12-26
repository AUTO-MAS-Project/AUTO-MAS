import { randomUUID } from 'node:crypto'
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises'
import { isAbsolute, join } from 'node:path'
import { readBackendDocument } from '../backendConfig'

// 与 Runtime 的 package-index 目录及 Python package_indexes 共用键。缓存不能提供 URL。
const indexes = new Map([
  ['pypi', 'https://pypi.org/simple/'],
  ['aliyun', 'https://mirrors.aliyun.com/pypi/simple/'],
  ['tsinghua', 'https://pypi.tuna.tsinghua.edu.cn/simple/'],
  ['tencent', 'https://mirrors.cloud.tencent.com/pypi/simple/'],
  ['ustc', 'https://pypi.mirrors.ustc.edu.cn/simple/'],
  ['huawei', 'https://mirrors.huaweicloud.com/repository/pypi/simple/'],
])

export async function pypiSources(appRoot?: string, dataRoot?: string) {
  let preferred: string | undefined
  if (appRoot && isAbsolute(appRoot)) {
    try {
      const record = JSON.parse(
        await readFile(join(appRoot, 'runtime-state/pypi-source.json'), 'utf8')
      )
      preferred = record.lastSuccessfulSource
    } catch (error) {
      if (dataRoot && (error as NodeJS.ErrnoException).code === 'ENOENT') {
        const settings = readBackendDocument(dataRoot, 'setting.yaml', 'Config.json') as
          | { uv?: { preferred_mirror?: unknown } }
          | undefined
        const legacy = settings?.uv?.preferred_mirror
        if (typeof legacy === 'string')
          preferred = [...indexes].find(
            ([, url]) => url.slice(0, -1) === legacy.replace(/\/+$/, '')
          )?.[0]
      }
    }
  }
  const ordered = new Map<string, string>()
  if (preferred && indexes.has(preferred)) ordered.set(preferred, indexes.get(preferred)!)
  for (const [key, url] of indexes) ordered.set(key, url)
  return ordered
}

export async function rememberPypiSource(appRoot: string | undefined, key: string) {
  if (!appRoot || !isAbsolute(appRoot) || !indexes.has(key)) return
  const dir = join(appRoot, 'runtime-state')
  const temp = join(dir, 'pypi-source.' + randomUUID() + '.tmp')
  try {
    await mkdir(dir, { recursive: true })
    await writeFile(temp, JSON.stringify({ lastSuccessfulSource: key }), { flag: 'wx' })
    await rename(temp, join(dir, 'pypi-source.json'))
  } catch {
    // 仅优化下次的尝试顺序，保存失败不影响当前业务。
    await rm(temp, { force: true }).catch(() => undefined)
  }
}
