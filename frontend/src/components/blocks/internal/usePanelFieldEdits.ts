import { inject, onScopeDispose, shallowReactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { panelDraftResetKey } from '@/host/panelRuntime'
import type { PluginPanelContext, PluginUiChange } from '@/host/usePluginUiRuntime'

// 每次输入都有独立的编辑记录。排队期间保留显示值，旧回执只结算自己的那一次。
export function usePanelFieldEdits(panel: () => PluginPanelContext) {
  const { t } = useI18n()
  const reset = inject(panelDraftResetKey, null)
  const edits = shallowReactive(new Map<string, { change: PluginUiChange; saving: boolean }>())
  watch([panel, () => reset?.value], () => edits.clear(), { flush: 'sync' })
  onScopeDispose(() => edits.clear())

  function valuesFor(group: string) {
    const values = { ...panel().values.value[group] }
    for (const { change } of edits.values()) {
      if (change.group === group) values[change.field] = change.value
    }
    return values
  }

  function update(group: string, field: string, value: unknown, sendDraft = true) {
    const change = { group, field, value }
    edits.set(`${group}.${field}`, { change, saving: false })
    if (sendDraft) void panel().saveConfig([change], 'draft')
  }

  async function commit(group: string, field: string) {
    const key = `${group}.${field}`
    const edit = edits.get(key)
    if (!edit || edit.saving) return
    edit.saving = true
    const result = await panel().saveConfig([edit.change], 'commit')
    if (edits.get(key) !== edit) return
    if (result.ok || result.code === 'cancelled' || result.code === 'stale_config')
      edits.delete(key)
    else edit.saving = false
    if (!result.ok && result.code !== 'cancelled')
      panel().notify('error', result.message || t('core.plugins.saveFailed'))
  }

  return { valuesFor, update, commit }
}
