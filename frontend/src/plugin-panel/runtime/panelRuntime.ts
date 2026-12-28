import type { PluginPanelContext } from './usePluginUiRuntime'
import { getPanelWriter } from './panelWriter'

export function usePanel(
  panel: PluginPanelContext,
  options?: { checkpoint?: boolean }
): PluginPanelContext {
  if (!options?.checkpoint || !panel.checkpoint) return panel
  const saveConfig = getPanelWriter(panel)?.savePage
  return saveConfig ? { ...panel, editPhase: 'draft', saveConfig } : panel
}
