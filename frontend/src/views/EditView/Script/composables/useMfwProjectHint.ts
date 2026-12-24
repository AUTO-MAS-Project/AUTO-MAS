import { ApiError } from '@/api/core/ApiError'
import { OpenAPI } from '@/api/core/OpenAPI'
import { request } from '@/api/core/request'
import { fetchScriptCapabilities } from '@/shared/composables/useScriptCapabilities'

/**
 * 通用脚本选的根目录其实是 MaaFramework 项目时，提示转成 MFW 脚本。
 *
 * 口径与 MFW 导入一致（maafw_interface 的 `_resolve_interface_path`）：只看目录本身的
 * interface.json / interface.jsonc，不往上下层找。
 * - 第一段（宿主）：文件在不在。没装 MFW 也做，没装时只提醒、链到文档。
 * - 第二段（MFW 插件）：用导入时的同一个解析器确认能不能导入，顺带拿项目名与版本。
 *   探测服务未提供时只按第一段的结果提示。
 */

export const INTERFACE_FILES = ['interface.json', 'interface.jsonc'] as const

export interface MfwProjectHint {
  projectPath: string
  /** 现在能不能转（MaaFW 类型已启用） */
  canConvert: boolean
  name?: string | null
  version?: string | null
}

interface DetectData {
  loadable: boolean
  name?: string | null
  version?: string | null
  error?: string | null
}

const isUnset = (path: string | null | undefined): path is null | undefined | '' =>
  !path || path.trim() === '' || path.trim() === '.'

const trimSeparators = (path: string) => path.replace(/[\\/]+$/, '')

/** 要检查的目录：通用脚本的根目录；没设（空或「.」）时为 null */
export function rootDir(rootPath?: string | null): string | null {
  return isUnset(rootPath) ? null : trimSeparators(rootPath.trim())
}

export async function isMfwAvailable(): Promise<boolean> {
  try {
    return (await fetchScriptCapabilities()).includes('MaaFW')
  } catch {
    return false
  }
}

async function hasInterfaceFile(dir: string, fileExists: (path: string) => Promise<boolean>) {
  for (const file of INTERFACE_FILES) {
    if (await fileExists(`${dir}\\${file}`).catch(() => false)) return true
  }
  return false
}

/** 探测服务未提供时返回 null，由调用方按「文件在」处理 */
export async function detectWithPlugin(path: string): Promise<DetectData | null> {
  try {
    const response = await request<{ code: number; data: DetectData | null }>(OpenAPI, {
      method: 'POST',
      url: '/api/scripts/project-hint/detect',
      body: { path },
      mediaType: 'application/json',
    })
    return response.code === 200 && response.data ? response.data : null
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) return null
    throw error
  }
}

export interface DetectDeps {
  fileExists: (path: string) => Promise<boolean>
  detect: (path: string) => Promise<DetectData | null>
  log?: (text: string) => void
}

/** 依次看候选目录，第一个命中的就是结果；都不是 MFW 项目返回 null */
export async function findMfwProject(
  dirs: string[],
  mfwAvailable: boolean,
  { fileExists, detect, log }: DetectDeps
): Promise<MfwProjectHint | null> {
  for (const dir of dirs) {
    if (!(await hasInterfaceFile(dir, fileExists))) continue
    if (!mfwAvailable) return { projectPath: dir, canConvert: false }
    let data: DetectData | null
    try {
      data = await detect(dir)
    } catch (error) {
      log?.(`MFW 项目检查失败，按文件存在处理: ${error instanceof Error ? error.message : error}`)
      data = null
    }
    if (!data) return { projectPath: dir, canConvert: true }
    if (data.loadable) {
      return { projectPath: dir, canConvert: true, name: data.name, version: data.version }
    }
    log?.(`目录有 interface.json 但 MFW 不能导入，不提示: ${data.error ?? ''}`)
  }
  return null
}

/** 把目录导进一个刚建好的 MFW 脚本（第一次导入与换来源走同一个接口） */
export async function importIntoMfw(scriptId: string, sourcePath: string) {
  const response = await request<{ code: number; message: string }>(OpenAPI, {
    method: 'POST',
    url: '/api/scripts/project-hint/import',
    body: { scriptId, sourcePath },
    mediaType: 'application/json',
  })
  if (response.code !== 200) throw new Error(response.message || '导入失败')
}
