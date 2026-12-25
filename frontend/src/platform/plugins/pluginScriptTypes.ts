import {
  PluginProvidedScriptType,
  PluginState,
  type FrontendSurfaceMount,
  type PanelBinding,
  type PluginRegistryDocument,
} from '@/api'
import { pluginIconSrc } from '@/platform/plugins/pluginIcon'

export interface PluginAdapterBinding {
  scriptType: string
  planConfigType?: string
  logo?: string
}

/** 从注册表投影已校验的清单入口。只提供局部面板的专项仍由 Python 声明标识。 */
export function getPluginAdapterBinding(
  document?: PluginRegistryDocument
): PluginAdapterBinding | null {
  if (!document) return null
  const { frontend, iconPng, providedScript } = document
  const bindings = frontend?.bindings.filter(binding => frontend.pages[binding.page]) ?? []
  const scriptType =
    bindings.find(binding => binding.scriptType)?.scriptType ?? providedScript?.scriptKey
  if (!scriptType) return null
  return {
    scriptType,
    planConfigType:
      bindings.find(binding => binding.surface === 'plan')?.planType ??
      providedScript?.planConfigType ??
      undefined,
    logo: pluginIconSrc(iconPng),
  }
}

type PluginScriptType = PluginProvidedScriptType & {
  firstAccountMode: PluginProvidedScriptType.firstAccountMode
  displayName: string
  description: string
  keywords?: string[]
  iconSrc?: string
  i18nNamespace?: string
}

export function compatibleWheel(mount?: FrontendSurfaceMount | null) {
  const web = mount?.artifacts.web
  if (mount && web?.panelApi === 2 && (web.entry || web.blueprint?.length)) {
    const blueprint = web.blueprint?.map(node => ({
      use: node.use,
      ...(node.key != null && { key: node.key }),
      ...(node.group != null && { group: node.group }),
      ...(node.field != null && { field: node.field }),
      ...(node.showWhen != null && { showWhen: node.showWhen }),
      ...(node.span != null && { span: node.span }),
      ...(node.props != null && { props: node.props }),
    }))
    return {
      ...mount,
      ...(web.entry && { entry: web.entry }),
      styles: web.styles ?? [],
      ...(web.components && Object.keys(web.components).length && { components: web.components }),
      ...(blueprint?.length && { blueprint }),
    }
  }
}

export function indexPluginScriptTypes(documents: Record<string, PluginRegistryDocument> = {}) {
  const byScriptKey = new Map<string, PluginScriptType>()
  const byScriptConfigType = new Map<string, PluginScriptType>()
  const byUserConfigType = new Map<string, PluginScriptType>()
  const byPlanConfigType = new Map<string, PluginScriptType>()
  const frontendByScriptKey = new Map<
    string,
    Partial<Record<PanelBinding['surface'], FrontendSurfaceMount>>
  >()
  const frontendByPlanConfigType = new Map<string, FrontendSurfaceMount>()
  const blockSurfacesByScriptKey = new Map<string, Set<string>>()
  const blockPlanConfigTypes = new Set<string>()

  const gamePanels = new Map<string, FrontendSurfaceMount>()
  const settingsPanels = new Map<string, FrontendSurfaceMount>()
  const notificationPanels = new Map<string, FrontendSurfaceMount>()
  for (const document of Object.values(documents)) {
    const { uid, providedScript, frontend, info } = document
    if (frontend && info?.plugin_name && info.state === PluginState.ENABLED) {
      for (const { surface, page, scriptType, planType, channel } of frontend.bindings) {
        const artifacts = frontend.pages[page]
        if (!artifacts || surface === 'extra') continue
        const mount = {
          pluginName: info.plugin_name,
          pageId: page,
          revision: frontend.revision,
          activationId: frontend.activationId,
          artifacts,
        }
        if (surface === 'game') gamePanels.set(info.plugin_name, mount)
        if (surface === 'settings') settingsPanels.set(uid, mount)
        if (surface === 'notification' && channel === info.plugin_name)
          notificationPanels.set(channel, mount)
        if (scriptType && scriptType === providedScript?.scriptKey) {
          const surfaces = frontendByScriptKey.get(scriptType) ?? {}
          surfaces[surface] = mount
          frontendByScriptKey.set(scriptType, surfaces)
        }
        if (surface === 'plan' && planType) frontendByPlanConfigType.set(planType, mount)
      }
    }
    if (!providedScript) continue
    if (info?.state === PluginState.ENABLED && providedScript.blockSurfaces?.length) {
      const surfaces = new Set(providedScript.blockSurfaces)
      blockSurfacesByScriptKey.set(providedScript.scriptKey, surfaces)
      if (surfaces.has('plan') && providedScript.planConfigType)
        blockPlanConfigTypes.add(providedScript.planConfigType)
    }
    const adapter = getPluginAdapterBinding(document)
    const script = {
      ...providedScript,
      firstAccountMode:
        providedScript.firstAccountMode ?? PluginProvidedScriptType.firstAccountMode.DIRECT,
      displayName: info?.display_name || info?.plugin_name || providedScript.scriptKey,
      description: info?.description ?? '',
      keywords: [providedScript.scriptKey, info?.plugin_name ?? '', ...(info?.tags ?? [])].filter(
        Boolean
      ),
      iconSrc: adapter?.logo,
      i18nNamespace: info?.plugin_name ? `plugins.${info.plugin_name}.config` : undefined,
    }
    byScriptKey.set(script.scriptKey, script)
    byScriptConfigType.set(script.scriptConfigType, script)
    byUserConfigType.set(script.userConfigType, script)
    if (adapter?.planConfigType) byPlanConfigType.set(adapter.planConfigType, script)
  }
  return {
    byScriptKey,
    byScriptConfigType,
    byUserConfigType,
    byPlanConfigType,
    settingsPanels,
    gamePanels,
    notificationPanels,
    frontendByScriptKey,
    frontendByPlanConfigType,
    blockSurfacesByScriptKey,
    blockPlanConfigTypes,
  }
}

export type PluginScriptTypes = ReturnType<typeof indexPluginScriptTypes>
