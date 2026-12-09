import { onMounted, ref } from 'vue'
import { GetService } from '@/api'
import { useSaveQueue } from '@/composables/useSaveQueue'
import { useSettingsApi } from '@/composables/useSettingsApi'
import { useConfigQuery } from '@/services/configUiSync'

export function useScriptDesktopLocation() {
  const supported = ref(false)
  const saving = ref(false)
  const drafts = ref<Record<string, 'main' | 'desktop'>>({})
  const errors = ref<Record<string, string>>({})
  const saves = useSaveQueue()
  const { updateSettings, error } = useSettingsApi()
  onMounted(async () => {
    supported.value =
      (await window.electronAPI?.desktopSessionSupported?.().catch(() => false)) === true
  })
  const settings = useConfigQuery({
    queryKey: ['config', 'script-desktop-locations'],
    enabled: supported,
    queryFn: async () => {
      const result = await GetService.getScriptsApiSettingGetPost()
      if (result.code !== 200) throw new Error(result.message)
      return { uiSources: result.uiSources, targets: result.data.DesktopSession?.Targets ?? [] }
    },
  })
  async function change(id: string, desktop: boolean) {
    if (saving.value) return
    drafts.value[id] = desktop ? 'desktop' : 'main'
    delete errors.value[id]
    saving.value = true
    try {
      await saves.enqueue(async () => {
        const fresh = await settings.refetch()
        if (!fresh.isSuccess) {
          errors.value[id] = String(fresh.error)
          return
        }
        const targets = new Set(fresh.data.targets)
        if (desktop) targets.add(id)
        else targets.delete(id)
        if (await updateSettings({ DesktopSession: { Targets: [...targets] } })) {
          await settings.refetch()
          delete drafts.value[id]
        } else errors.value[id] = error.value ?? ''
      })
    } finally {
      saving.value = false
    }
  }
  return { supported, saving, settings, drafts, errors, change }
}
