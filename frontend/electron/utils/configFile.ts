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

// 在主进程中同步读取、合并和写入，期间不让出事件循环给其他配置写入。
export function patchConfigFile(
  configPath: string,
  patch: Record<string, unknown>,
  defaults: Record<string, unknown> = {}
): Record<string, unknown> {
  const current = readConfigFile(configPath)
  const config = { ...defaults, ...current, ...patch }
  writeConfigFile(configPath, config)
  return config
}

type WindowState = { size?: string; location?: string; maximized: boolean }
type PendingWindowState = {
  state?: WindowState
  defaults?: Record<string, unknown>
  tray?: {
    confirmBeforeClose: boolean
    resolve: () => void
    reject: (error: unknown) => void
  }
}
const pausedWindows = new Map<string, PendingWindowState>()

// 启动和在线插件批次均在持有独占锁时调用。备份与换入都要核对配置摘要，不能回写整份旧配置。
export function pauseWindowStateSaves(configPath: string) {
  const pending: PendingWindowState = {}
  pausedWindows.get(configPath)?.tray?.reject(new Error('上次交接已失效，未保存关闭偏好'))
  pausedWindows.set(configPath, pending)
  return (committed: boolean) => {
    if (pausedWindows.get(configPath) !== pending) return
    pausedWindows.delete(configPath)
    if (!committed) {
      pending.tray?.reject(new Error('交接未完成，未保存关闭偏好'))
      return
    }
    if (!pending.state && !pending.tray) return
    try {
      writeWindowState(configPath, pending)
      pending.tray?.resolve()
    } catch (error) {
      pending.tray?.reject(error)
      throw error
    }
  }
}

// 关闭到托盘已隐藏主窗口，偏好保存等落盘后再向渲染端确认。退出操作不能等待交接结束。
export function deferTrayPreferenceSave(configPath: string, patch: Record<string, unknown>) {
  const pending = pausedWindows.get(configPath)
  if (
    !pending ||
    patch?.lastCloseAction !== 'tray' ||
    typeof patch.confirmBeforeClose !== 'boolean' ||
    Object.keys(patch).length !== 2
  )
    return
  const { confirmBeforeClose } = patch
  pending.tray?.reject(new Error('关闭偏好已被更新的选择替代'))
  return new Promise<void>((resolve, reject) => {
    pending.tray = { confirmBeforeClose, resolve, reject }
  })
}

export function saveWindowState(
  configPath: string,
  state: WindowState,
  defaults: Record<string, unknown> = {}
) {
  const pending = pausedWindows.get(configPath)
  if (pending) {
    pending.state = { ...pending.state, ...state }
    pending.defaults = defaults
    return
  }
  writeWindowState(configPath, { state, defaults })
}

function writeWindowState(configPath: string, { state, defaults, tray }: PendingWindowState) {
  const config = { ...defaults, ...readConfigFile(configPath) }
  if (state) {
    const ui = config.UI === undefined ? {} : config.UI
    if (!ui || typeof ui !== 'object' || Array.isArray(ui))
      throw new Error('窗口设置必须包含 JSON 对象')
    config.UI = { ...ui, ...state }
  }
  if (tray) {
    config.confirmBeforeClose = tray.confirmBeforeClose
    config.lastCloseAction = 'tray'
  }
  writeConfigFile(configPath, config)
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
