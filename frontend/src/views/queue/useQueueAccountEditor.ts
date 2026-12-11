import { ref } from 'vue'
import { queueApi } from '@/composables/useQueueApi'
import type { QueueItemRow, QueueItemScope } from './useQueueItems'

type ScopeSaved = (queueId: string, itemId: string, scope: QueueItemScope) => void

export function useQueueAccountEditor(
  queueId: () => string,
  readOnly: () => boolean,
  queued: <T>(id: string, save: () => Promise<T>) => Promise<T>,
  onSaved: ScopeSaved
) {
  const editor = ref<{ row: QueueItemRow; originalScript: string; script: string }>()
  const savingScope = ref(false)
  const scopeError = ref('')

  function openAccountEditor(row: QueueItemRow, script = row.script) {
    if (readOnly() || savingScope.value) return
    editor.value = { row, originalScript: row.script, script }
    scopeError.value = ''
  }

  async function persistScope(row: QueueItemRow, originalScript: string, scope: QueueItemScope) {
    const owner = queueId()
    savingScope.value = true
    scopeError.value = ''
    try {
      await queued(row.id, async () => {
        const result = await queueApi.updateItem({
          queueId: owner,
          queueItemId: row.id,
          expectedScriptId: originalScript,
          data: { Info: { ScriptId: scope.script, UserIds: scope.userIds } },
        })
        if (result.code !== 200)
          throw new Error(result.message?.replace(/^ValueError:\s*/, '') || String(result.code))
        Object.assign(row, scope)
        onSaved(owner, row.id, scope)
      })
      editor.value = undefined
      return true
    } catch (error) {
      scopeError.value = error instanceof Error ? error.message : String(error)
      return false
    } finally {
      savingScope.value = false
    }
  }

  async function changeScript(row: QueueItemRow, script: string | null | undefined) {
    const target = script || '-'
    if (readOnly() || savingScope.value || target === row.script) return
    if (row.userIds && target !== '-') {
      openAccountEditor(row, target)
      return
    }
    return persistScope(row, row.script, { script: target, userIds: null })
  }

  function saveAccountScope(userIds: string[] | null) {
    const current = editor.value
    if (!current || readOnly() || savingScope.value) return
    return persistScope(current.row, current.originalScript, { script: current.script, userIds })
  }

  return { editor, scopeError, savingScope, openAccountEditor, changeScript, saveAccountScope }
}
