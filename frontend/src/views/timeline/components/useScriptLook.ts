import { computed } from 'vue'
import { usePluginRegistry } from '@/composables/usePluginScriptTypes'
import { isMaaFWFamily, maafwLabel, maafwLogo } from '@/plugins/maafwFamily'
import { indexPluginScriptTypes } from '@/utils/pluginScriptTypes'
import { getMaaFWScriptLogo, getScriptLogo } from '@/views/scripts/scriptListPresentation'
import type { TimelineScript } from '../model/types'

interface ScriptLook {
  label: string
  src: string
  /** 图标取不到时换这个 */
  fallback: string
}

/** 托管的图标和类型标签，和托管管理页取自同一处。 */
export function useScriptLook() {
  const { data } = usePluginRegistry()
  const types = computed(() => indexPluginScriptTypes(data.value?.data))

  return (script: Pick<TimelineScript, 'id' | 'type'>): ScriptLook => {
    const provided =
      types.value.byScriptConfigType.get(script.type) ?? types.value.byScriptKey.get(script.type)
    const type = provided?.scriptKey ?? script.type.replace(/Config$/, '')
    if (provided) {
      const fallback = getScriptLogo()
      return { label: provided.displayName, src: provided.iconSrc ?? fallback, fallback }
    }
    if (isMaaFWFamily(type)) {
      const src = getMaaFWScriptLogo({ id: script.id, type })
      return { label: maafwLabel(type), src, fallback: maafwLogo(type) }
    }
    return { label: type, src: getScriptLogo(), fallback: getScriptLogo() }
  }
}
