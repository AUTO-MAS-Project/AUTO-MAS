import * as fs from 'fs'
import * as path from 'path'
import { randomUUID } from 'node:crypto'

function readConfigFile(configPath: string): Record<string, unknown> {
  if (!fs.existsSync(configPath)) return {}
  const config: unknown = JSON.parse(fs.readFileSync(configPath, 'utf8'))
  if (config === null || typeof config !== 'object' || Array.isArray(config)) {
    throw new Error('前端配置文件必须包含 JSON 对象')
  }
  return config as Record<string, unknown>
}

function writeConfigFile(configPath: string, config: Record<string, unknown>): void {
  fs.mkdirSync(path.dirname(configPath), { recursive: true })
  const tempPath = `${configPath}.${randomUUID()}.tmp`
  try {
    fs.writeFileSync(tempPath, JSON.stringify(config, null, 2), 'utf8')
    fs.renameSync(tempPath, configPath)
  } catch (error) {
    fs.rmSync(tempPath, { force: true })
    throw error
  }
}

// 备份和换入前都会核对文件内容。交接期间的窗口变化只影响当前窗口，不排队补写。
const pausedWindows = new Map<string, symbol>()

// 在主进程中同步读取、合并和写入，期间不让出事件循环给其他配置写入。
export function patchConfigFile(
  configPath: string,
  patch: Record<string, unknown>,
  defaults: Record<string, unknown> = {}
): Record<string, unknown> {
  // 窗口已隐藏到托盘。立即告知调用方本次偏好没有保存，让它恢复原选择并释放关闭按钮。
  if (
    pausedWindows.has(configPath) &&
    patch?.lastCloseAction === 'tray' &&
    typeof patch.confirmBeforeClose === 'boolean' &&
    Object.keys(patch).length === 2
  )
    throw new Error('正在备份或切换运行环境，本次未保存关闭偏好')
  const current = readConfigFile(configPath)
  const config = { ...defaults, ...current, ...patch }
  writeConfigFile(configPath, config)
  return config
}

type WindowState = { size?: string; location?: string; maximized: boolean }

export function pauseWindowStateSaves(configPath: string) {
  const owner = Symbol()
  pausedWindows.set(configPath, owner)
  return () => {
    if (pausedWindows.get(configPath) === owner) pausedWindows.delete(configPath)
  }
}

export function scheduleWindowStateSave(configPath: string, save: () => void) {
  // 移动发生在备份期间时，即使 500ms 后备份已经结束也不能补写。
  if (pausedWindows.has(configPath)) return null
  return setTimeout(save, 500)
}

export function saveWindowState(
  configPath: string,
  state: WindowState,
  defaults: Record<string, unknown> = {}
) {
  // 备份开始之前也可能已经排好了定时器，实际写入前再检查一次。
  if (pausedWindows.has(configPath)) return
  const config = { ...defaults, ...readConfigFile(configPath) }
  const ui = config.UI === undefined ? {} : config.UI
  if (!ui || typeof ui !== 'object' || Array.isArray(ui))
    throw new Error('窗口设置必须包含 JSON 对象')
  writeConfigFile(configPath, { ...config, UI: { ...ui, ...state } })
}

/** 清理旧外观前同步确认磁盘仍选中它，不覆盖其他窗口刚保存的选择。 */
export function clearAppearanceConfigIfCurrent(
  configPath: string,
  expectedId: string,
  isInvalid: () => boolean
): { cleared: boolean; config: Record<string, unknown> } {
  const current = readConfigFile(configPath)
  if (current.appearanceId !== expectedId || !isInvalid()) {
    return { cleared: false, config: current }
  }
  const config = { ...current, appearanceId: null }
  writeConfigFile(configPath, config)
  return { cleared: true, config }
}
