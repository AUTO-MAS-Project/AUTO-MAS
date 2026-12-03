import type { PluginPanelContext } from './usePluginUiRuntime'

type SaveConfig = PluginPanelContext['saveConfig']

const panelWriters = new WeakMap<SaveConfig, SaveConfig>()

export function registerPanelWriter(saveConfig: SaveConfig, write: SaveConfig): void {
  panelWriters.set(saveConfig, write)
}

// 自定义控件的校验、写入和回读必须在同一队列项中完成，避免在队列中再次入队。
export function getPanelWriter(panel: PluginPanelContext): SaveConfig | undefined {
  return panelWriters.get(panel.saveConfig)
}

export function usePanel(panel: PluginPanelContext): PluginPanelContext {
  // 宿主注入的 saveConfig 已经入队，直接复用同一份上下文。
  return panel
}
