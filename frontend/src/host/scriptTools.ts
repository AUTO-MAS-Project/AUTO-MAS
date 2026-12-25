import { ActionService, type PushLogPattern } from '@/api'
import { provideLogPreview } from '@/composables/useGeneralLogPreview'
import { isRemoteWeb } from '@/utils/environment'
import type { PluginPanelContext } from './usePluginUiRuntime'

export { useGeneralLogPreview as useScriptLogPreview } from '@/composables/useGeneralLogPreview'
export { executableFilters } from '@/utils/scriptFileFilters'
export { isRemoteWeb }

/** 只读的本机脚本路径校验。文件选择仍经 panel.pickPath，远程网页不获取本机目录。 */
export async function scriptAppDataPath() {
  return isRemoteWeb ? '' : ((await window.electronAPI?.getAppPath?.('appData')) ?? '')
}

export async function checkLocalLogFile(path: string) {
  return isRemoteWeb ? null : ((await window.electronAPI?.checkGeneralLocalLogFile?.(path)) ?? null)
}

export async function openPlans(planId?: string) {
  const { navigateTo } = await import('@/router')
  await navigateTo('/plans', { query: planId ? { planId } : {} })
}

export function provideScriptLogPreview(
  panel: PluginPanelContext,
  source: () => { path?: string | null; root?: string | null; format?: string | null }
) {
  const { scriptId } = panel.target
  if (panel.target.kind !== 'script' || !scriptId) throw new Error('script_panel_required')
  return provideLogPreview(
    () => ({ ...source(), scriptId }),
    async () => {
      if (panel.checkpoint && !(await panel.checkpoint())) throw new Error('checkpoint_failed')
    }
  )
}

export async function debugLogPattern(pattern: object, logText: string) {
  return ActionService.debugPatternApiApiSettingDebugPatternPost({
    pattern: pattern as PushLogPattern,
    logText,
  })
}
