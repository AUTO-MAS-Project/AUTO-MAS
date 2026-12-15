import type { InjectionKey, Ref } from 'vue'
import type { PluginPanelContext } from './usePluginUiRuntime'

// 仅显式恢复或放弃草稿时清空宿主区块的本地输入。
export const panelDraftResetKey: InjectionKey<Readonly<Ref<number>>> = Symbol('panelDraftReset')

export function usePanel(panel: PluginPanelContext): PluginPanelContext {
  // 宿主注入的 saveConfig 已经入队，直接复用同一份上下文。
  return panel
}
