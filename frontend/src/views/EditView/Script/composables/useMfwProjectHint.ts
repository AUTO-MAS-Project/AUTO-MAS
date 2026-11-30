import { MaaFwService, OpenAPI } from '@/api'
import { ApiError } from '@/api/core/ApiError'
import { request } from '@/api/core/request'
import { fetchScriptCapabilities } from '@/composables/useScriptCapabilities'

/**
 * 通用脚本的目录其实是 MaaFramework 项目时，提示转成 MFW 脚本。
 *
 * 口径与 MFW 导入一致（maafw_interface 的 `_resolve_interface_path`）：只看目录本身的
 * interface.json / interface.jsonc，不往上下层找。
 * - 第一段（宿主）：文件在不在。没装 MFW 也做，没装时只提醒、链到文档。
 * - 第二段（MFW 插件）：`/maafw/project/detect` 用导入时的同一个解析器确认能不能导入，
 *   顺带拿项目名与版本。插件旧版本没有这个接口（404）时只按第一段的结果提示。
 */

export const INTERFACE_FILES = ['interface.json', 'interface.jsonc'] as const

/** 检查记录：每个脚本打开编辑页时只查一次，记下当时有没有 MFW */
export type HintMark = 'mfw' | 'no-mfw'
export const HINT_STORAGE_KEY = 'auto-mas.general.mfwProjectHint'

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

export function parentDir(path: string): string {
  const trimmed = trimSeparators(path)
  const index = Math.max(trimmed.lastIndexOf('\\'), trimmed.lastIndexOf('/'))
  return index > 0 ? trimmed.slice(0, index) : ''
}

/** 要检查的目录：根目录、主程序所在目录（Windows 路径不分大小写去重） */
export function candidateDirs(rootPath?: string | null, scriptPath?: string | null): string[] {
  const dirs: string[] = []
  if (!isUnset(rootPath)) dirs.push(trimSeparators(rootPath.trim()))
  if (!isUnset(scriptPath)) {
    const dir = parentDir(scriptPath.trim())
    if (dir) dirs.push(dir)
  }
  const seen = new Set<string>()
  return dirs.filter(dir => {
    const key = dir.replace(/\//g, '\\').toLowerCase()
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

const readMarks = (): Record<string, HintMark> => {
  try {
    const parsed = JSON.parse(localStorage.getItem(HINT_STORAGE_KEY) ?? '{}')
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

/**
 * 打开编辑页时要不要查：没查过就查；上次查时没有 MFW、现在有了，再查一次（这次能给转换）。
 * 选路径时不看这个，每次都查。
 */
export function shouldCheckOnOpen(scriptId: string, mfwAvailable: boolean): boolean {
  const mark = readMarks()[scriptId]
  if (!mark) return true
  return mark === 'no-mfw' && mfwAvailable
}

export function markChecked(scriptId: string, mfwAvailable: boolean) {
  const marks = readMarks()
  marks[scriptId] = mfwAvailable ? 'mfw' : 'no-mfw'
  try {
    localStorage.setItem(HINT_STORAGE_KEY, JSON.stringify(marks))
  } catch {
    // 存不下只是下次再提醒一次
  }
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

/** 插件检查；接口不存在（插件旧版本）返回 null，由调用方按「文件在」处理 */
export async function detectWithPlugin(path: string): Promise<DetectData | null> {
  try {
    const response = await request<{ code: number; data?: DetectData }>(OpenAPI, {
      method: 'POST',
      url: '/api/scripts/maafw/project/detect',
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
  const response = await MaaFwService.reimportMaafwEmbeddedApiScriptsMaafwEmbeddedReimportPost({
    scriptId,
    sourcePath,
  })
  if (response.code !== 200) throw new Error(response.message || '导入失败')
}
