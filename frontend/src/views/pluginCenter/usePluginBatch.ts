import { computed, onScopeDispose, ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import type { PluginCatalogDocument } from '@/api'
import { connectionState, onConnected } from '@/services/websocket/connection'
import { apiErrorMessage } from '@/utils/apiResult'
import type {
  PluginBatchSelection,
  PluginBatchSnapshot,
} from '../../../electron/services/runtime/pluginConflictReport'

export function usePluginBatch(reload: () => Promise<unknown>) {
  const { t } = useI18n()
  const api = typeof window === 'undefined' ? undefined : window.electronAPI
  const available = ref(false)
  const draft = ref<PluginBatchSelection>({ installs: [], uninstalls: [] })
  const state = ref<PluginBatchSnapshot>({ phase: 'idle' })
  const operationId = ref<string>()
  const open = ref(false)
  const running = computed(() =>
    ['planning', 'applying', 'handoff', 'repair'].includes(state.value.phase)
  )
  const count = computed(() => draft.value.installs.length + draft.value.uninstalls.length)
  const initial = api?.pluginBatchStatus?.().then(result => {
    available.value = result.available
    if (result.snapshot.selection && !count.value) {
      draft.value = result.snapshot.selection
      operationId.value = result.snapshot.operationId
    }
    if (state.value.phase === 'idle') state.value = result.snapshot
    if (['planning', 'confirm', 'applying', 'handoff', 'repair'].includes(state.value.phase)) {
      open.value = true
      operationId.value = state.value.operationId
    }
  })
  void initial?.catch(() => {})
  let reloadPending = false
  const reloadWhenConnected = () => {
    if (!reloadPending) return
    reloadPending = false
    void reload().catch(() => {})
  }
  const offConnected = onConnected(reloadWhenConnected)
  const unlisten = api?.onPluginBatch?.(next => {
    state.value = next
    if (next.operationId) operationId.value = next.operationId
    if (next.phase === 'done' || next.phase === 'rolled_back') {
      draft.value = { installs: [], uninstalls: [] }
      reloadPending = true
      if (connectionState().value === 'open') reloadWhenConnected()
    }
  })
  onScopeDispose(() => {
    unlisten?.()
    offConnected()
    if (state.value.phase === 'confirm' || state.value.phase === 'planning')
      void api?.pluginBatchCancel(operationId.value).catch(() => {})
  })

  async function enabled() {
    if (initial)
      await initial.catch(error => {
        message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
        throw error
      })
    return available.value
  }

  async function queueInstalls(rows: readonly PluginCatalogDocument[]) {
    if (!(await enabled())) return false
    if (running.value || state.value.phase === 'confirm') return true
    const added = rows.flatMap(row => {
      const { plugin_name, package_name, version } = row.info ?? {}
      return plugin_name && package_name && version
        ? [{ uid: row.uid, pluginName: plugin_name, packageName: package_name, version }]
        : []
    })
    if (state.value.phase === 'done' || state.value.phase === 'rolled_back') {
      state.value = { phase: 'idle' }
      operationId.value = undefined
    }
    if (added.length !== rows.length) {
      message.error(t('core.plugins.actionFailed'))
      return true
    }
    const all = new Map(draft.value.installs.map(item => [item.pluginName, item]))
    for (const item of added) all.set(item.pluginName, item)
    draft.value = {
      installs: [...all.values()],
      uninstalls: draft.value.uninstalls.filter(name => !all.has(name)),
    }
    message.success(t('bootstrap.pluginBatch.added'))
    return true
  }

  function queueUninstall(name: string) {
    if (running.value || state.value.phase === 'confirm') return false
    if (state.value.phase === 'done' || state.value.phase === 'rolled_back') {
      state.value = { phase: 'idle' }
      operationId.value = undefined
    }
    draft.value = {
      installs: draft.value.installs.filter(p => p.pluginName !== name),
      uninstalls: [...new Set([...draft.value.uninstalls, name])],
    }
    message.success(t('bootstrap.pluginBatch.added'))
    return true
  }

  function remove(name: string) {
    draft.value = {
      installs: draft.value.installs.filter(p => p.pluginName !== name),
      uninstalls: draft.value.uninstalls.filter(p => p !== name),
    }
  }

  function edit() {
    // 取消预览并释放操作租约；草稿与编号在同一页面保留，下一次重新预览。
    const cancelling = state.value.phase === 'confirm' || state.value.phase === 'planning'
    open.value = false
    if (cancelling)
      void api
        ?.pluginBatchCancel(operationId.value)
        .catch(error => message.error(apiErrorMessage(error, t('core.plugins.actionFailed'))))
    if (state.value.phase === 'done' || state.value.phase === 'rolled_back')
      operationId.value = undefined
  }

  async function preview(uninstalls?: string[]) {
    if (!api || running.value) return
    if (uninstalls) draft.value = { ...draft.value, uninstalls }
    if (!count.value) {
      edit()
      return
    }
    open.value = true
    try {
      await api.pluginBatchPreview(
        {
          installs: draft.value.installs.map(item => ({ ...item })),
          uninstalls: [...draft.value.uninstalls],
        },
        operationId.value
      )
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    }
  }

  async function confirm(policy: 'wait' | 'stop') {
    const plan = state.value.plan
    if (!api || state.value.phase !== 'confirm' || !plan?.changes.lockSha256) return
    try {
      await api.pluginBatchConfirm(plan.operationId, plan.changes.lockSha256, policy)
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    }
  }

  async function cancel() {
    try {
      await api?.pluginBatchCancel(operationId.value)
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    }
  }

  return {
    available,
    draft,
    state,
    open,
    running,
    count,
    enabled,
    queueInstalls,
    queueUninstall,
    remove,
    preview,
    confirm,
    edit,
    cancel,
  }
}

export type PluginBatchController = ReturnType<typeof usePluginBatch>
