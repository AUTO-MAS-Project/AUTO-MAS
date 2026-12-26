import type { InjectionKey } from 'vue'
import type { PluginPanelContext, PluginUiChange } from '@/plugin-panel/runtime/usePluginUiRuntime'

export const commitAccountFieldKey: InjectionKey<
  (group: string, field: string, panel: PluginPanelContext) => Promise<void>
> = Symbol('commitAccountField')

export async function saveBlockField(panel: PluginPanelContext, change: PluginUiChange) {
  const result = await panel.saveConfig([change], panel.editPhase ?? 'commit')
  if (result.ok) return
  const key = change.group + '.' + change.field
  // 已由表单展示的字段错误无需再次弹出。
  if (result.fieldErrors?.[key] && panel.fieldErrors.value[key] === result.fieldErrors[key]) return
  panel.notify('error', result.message)
}
