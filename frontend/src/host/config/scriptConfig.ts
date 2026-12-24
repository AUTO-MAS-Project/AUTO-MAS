import { TaskMode, type PluginProvidedScriptType } from '@/api'

export type ConfigOperation = 'config' | 'view'

export function configOperations(info?: Record<string, unknown>): ConfigOperation[] {
  const modes = info?.supported_modes
  if (!Array.isArray(modes)) return []
  const actions: ConfigOperation[] = []
  if (modes.includes(TaskMode.SCRIPT_CONFIG)) actions.push('config')
  if (modes.includes(TaskMode.SCRIPT_VIEW)) actions.push('view')
  return actions
}

export function supportsSharedConfig(plugin?: PluginProvidedScriptType) {
  return (
    plugin?.userConfigHints?.info?.some(
      hint => hint.field === 'mode' && hint.options?.some(option => option.value === 'shared')
    ) ?? false
  )
}
