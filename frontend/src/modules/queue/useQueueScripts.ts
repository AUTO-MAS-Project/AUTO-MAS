import { computed, ref } from 'vue'
import { Service } from '@/api'
import DEFAULT_SCRIPT_ICON from '@/shared/assets/AUTO-MAS.ico'
import { fetchPluginScriptTypes } from '@/core/plugins/usePluginScriptTypes'
import {
  isMaaFWFamily,
  maafwLabel,
  maafwLogo,
  maafwUsesProjectIcon,
} from '@/core/scripts/maafwFamily'
import { buildMaaFWScriptIconUrl } from '@/core/plugins/maafwProjectIcon'
import { translate as t } from '@/core/i18n'

export interface QueueScriptCatalogItem {
  id: string
  name: string
  type: string
  typeLabel: string
  iconUrl: string
  fallbackIconUrl: string
}

export function resolveScriptIcon(
  id: string,
  type: string,
  iconSrc?: string
): { iconUrl: string; fallbackIconUrl: string } {
  const logo = iconSrc ?? (isMaaFWFamily(type) ? maafwLogo(type) : DEFAULT_SCRIPT_ICON)
  return maafwUsesProjectIcon(type)
    ? { iconUrl: buildMaaFWScriptIconUrl(id), fallbackIconUrl: logo }
    : { iconUrl: logo, fallbackIconUrl: DEFAULT_SCRIPT_ICON }
}

// 跨页面重挂载缓存，避免每次切回调度队列先闪空白图标和原始 ID。
const sharedCatalog = ref<QueueScriptCatalogItem[]>([])
const catalogLoading = ref(false)
const catalogFailed = ref(false)

export function useQueueScripts() {
  const catalog = sharedCatalog
  const byId = computed(() => new Map(catalog.value.map(item => [item.id, item])))

  function getScript(scriptId: string | null | undefined): QueueScriptCatalogItem | undefined {
    if (!scriptId || scriptId === '-') return undefined
    return byId.value.get(scriptId)
  }

  function getScriptName(scriptId: string | null | undefined): string {
    if (!scriptId || scriptId === '-') return t('core.queue.item.selectScript')
    return byId.value.get(scriptId)?.name || scriptId
  }

  async function refreshCatalog(): Promise<void> {
    catalogLoading.value = true
    catalogFailed.value = false
    try {
      const [scriptsRes, plugins] = await Promise.all([
        Service.getScriptApiScriptsGetPost({}),
        fetchPluginScriptTypes(),
      ])
      if (scriptsRes.code !== 200) {
        catalogFailed.value = true
        return
      }
      const items: QueueScriptCatalogItem[] = scriptsRes.index.map(entry => {
        const info = scriptsRes.data[entry.uid]?.info
        const provided = plugins.byScriptConfigType.get(entry.type)
        const type = provided?.scriptKey ?? entry.type
        const projectLabel =
          isMaaFWFamily(type) &&
          info &&
          'project_label' in info &&
          typeof info.project_label === 'string'
            ? info.project_label.trim()
            : ''
        return {
          id: entry.uid,
          name: info?.name?.trim() || entry.uid,
          type,
          typeLabel:
            projectLabel ||
            provided?.displayName ||
            (isMaaFWFamily(type) ? maafwLabel(type) : type),
          ...resolveScriptIcon(entry.uid, type, provided?.iconSrc),
        }
      })
      catalog.value = items
    } catch {
      catalogFailed.value = true
    } finally {
      catalogLoading.value = false
    }
  }

  return {
    catalog,
    loading: catalogLoading,
    failed: catalogFailed,
    getScript,
    getScriptName,
    refreshCatalog,
  }
}
