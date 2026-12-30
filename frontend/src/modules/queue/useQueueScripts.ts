import { computed, ref } from 'vue'
import { Service } from '@/api'
import { SCRIPT_METADATA, isBuiltinScriptType } from '@/core/scripts/scriptMetadata'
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

interface RawScriptEntry {
  Info?: {
    Name?: string | null
    ProjectLabel?: string | null
  }
}

const DEFAULT_FALLBACK_ICON = SCRIPT_METADATA.General.logo

function resolveScriptIcon(id: string, type: string): { iconUrl: string; fallbackIconUrl: string } {
  if (maafwUsesProjectIcon(type)) {
    return {
      iconUrl: buildMaaFWScriptIconUrl(id),
      fallbackIconUrl: maafwLogo(type) || DEFAULT_FALLBACK_ICON,
    }
  }
  if (isMaaFWFamily(type)) {
    const logo = maafwLogo(type) || DEFAULT_FALLBACK_ICON
    return { iconUrl: logo, fallbackIconUrl: DEFAULT_FALLBACK_ICON }
  }
  if (isBuiltinScriptType(type)) {
    return { iconUrl: SCRIPT_METADATA[type].logo, fallbackIconUrl: DEFAULT_FALLBACK_ICON }
  }
  return { iconUrl: DEFAULT_FALLBACK_ICON, fallbackIconUrl: DEFAULT_FALLBACK_ICON }
}

function resolveTypeLabel(type: string, projectLabel?: string | null): string {
  if (isMaaFWFamily(type)) return projectLabel?.trim() || maafwLabel(type)
  if (isBuiltinScriptType(type)) return SCRIPT_METADATA[type].label
  return type || t('core.queue.item.selectScript')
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
      const [scriptsRes, comboxRes] = await Promise.all([
        Service.getScriptApiScriptsGetPost({}),
        Service.getScriptComboxApiInfoComboxScriptPost().catch(() => null),
      ])
      if (scriptsRes.code !== 200) {
        catalogFailed.value = true
        return
      }
      const labelById = new Map<string, string>()
      if (comboxRes?.code === 200 && Array.isArray(comboxRes.data)) {
        for (const option of comboxRes.data) {
          if (typeof option.value === 'string' && option.label) {
            labelById.set(option.value, option.label)
          }
        }
      }
      const dataMap = (scriptsRes.data ?? {}) as Record<string, RawScriptEntry>
      const items: QueueScriptCatalogItem[] = (scriptsRes.index ?? []).map(entry => {
        const raw = dataMap[entry.uid]
        const type = entry.type || 'General'
        const name = raw?.Info?.Name?.trim() || labelById.get(entry.uid) || entry.uid
        const { iconUrl, fallbackIconUrl } = resolveScriptIcon(entry.uid, type)
        return {
          id: entry.uid,
          name,
          type,
          typeLabel: resolveTypeLabel(type, raw?.Info?.ProjectLabel),
          iconUrl,
          fallbackIconUrl,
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
