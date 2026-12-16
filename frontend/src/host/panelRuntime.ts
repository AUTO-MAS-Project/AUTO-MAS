import type { PluginPanelContext } from './usePluginUiRuntime'

export function usePanel(
  panel: PluginPanelContext,
  options?: { checkpoint?: boolean }
): PluginPanelContext {
  // 按页面迁移。只改变普通控件的写入阶段，插件显式 commit 仍立即提交。
  return options?.checkpoint && panel.checkpoint ? { ...panel, editPhase: 'draft' } : panel
}
