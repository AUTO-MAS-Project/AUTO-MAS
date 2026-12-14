import type { PluginPanelContext } from './usePluginUiRuntime'

export function usePanel(panel: PluginPanelContext): PluginPanelContext {
  // 宿主注入的 saveConfig 已经入队，直接复用同一份上下文。
  return panel
}
