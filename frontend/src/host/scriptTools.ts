import { LogPreviewIn, OpenAPI, Service } from '@/api'
export { useShareAuthorization } from '@/composables/useShareAuthorization'
import { useScriptEditorNavigation } from '@/router/scriptEditorRoutes'
import { isRemoteWeb } from '@/utils/environment'
import type { PluginPanelContext } from './usePluginUiRuntime'

/** 限制在当前编辑的托管。面板不能取得本机凭据，也不能指定要读取的文件。 */
export function scriptDesktop(panel: PluginPanelContext) {
  const { scriptId } = panel.target
  if (panel.target.kind !== 'script' || !scriptId) throw new Error('script_panel_required')
  return {
    remote: isRemoteWeb,
    macOS: !!window.electronAPI?.isMacOS,
    appData: async () =>
      isRemoteWeb ? '' : ((await window.electronAPI?.getAppPath?.('appData')) ?? ''),
    checkLocalFile: async (path: string) =>
      isRemoteWeb ? null : ((await window.electronAPI?.checkGeneralLocalLogFile?.(path)) ?? null),
    async previewLog(mode: 'head' | 'tail', lines: number, logPathFormat?: string) {
      if (isRemoteWeb) throw new Error('local_tool_unavailable')
      const proof =
        globalThis.location?.protocol === 'file:'
          ? await window.electronAPI?.authorizeLocalTool?.(
              OpenAPI.BASE,
              'general',
              scriptId,
              'log-preview'
            )
          : undefined
      return Service.previewGeneralLogApiScriptsGeneralLogPreviewPost(
        {
          scriptId,
          mode: mode === 'head' ? LogPreviewIn.mode.HEAD : LogPreviewIn.mode.TAIL,
          lines,
          logPathFormat,
        },
        proof ?? undefined
      )
    },
  }
}

export function useScriptNavigation() {
  const openEditor = useScriptEditorNavigation()
  return {
    openSetup: (type: string, id: string) => openEditor(type, 'setup', { id }),
    async openPlans(planId?: string) {
      const { navigateTo } = await import('@/router')
      await navigateTo('/plans', { query: planId ? { planId } : {} })
    },
  }
}
