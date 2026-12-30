import { computed, onScopeDispose, ref } from 'vue'
import { message } from 'ant-design-vue'
import { useI18n } from 'vue-i18n'
import type { PluginCatalogDocument } from '@/api'
import { connectionState, onConnected } from '@/core/websocket/connection'
import { apiErrorMessage } from '@/core/api/apiResult'
import type {
  PluginBatchSelection,
  PluginBatchSnapshot,
} from '../../../electron/services/runtime/pluginConflictReport'

import { linkedRemovals, remainingCascade } from '../../../electron/services/runtime/pluginCascade'
import { actionEditable, type InstalledPluginView } from './pluginCenterModel'

export function usePluginBatch(
  reload: () => Promise<unknown>,
  installed: () => readonly InstalledPluginView[] = () => []
) {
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
  const graph = computed(
    () =>
      state.value.plan?.choices ??
      state.value.report?.choices ??
      installed().map(view => ({
        pluginName: view.pluginId ?? '',
        dependents: view.document.uninstallCascade ?? [],
        protected: !actionEditable(view, 'uninstall'),
      }))
  )
  const linked = computed(() => linkedRemovals(graph.value, draft.value.uninstalls))
  function updateDraft(next: PluginBatchSelection) {
    const allowed = remainingCascade(
      graph.value,
      next.uninstalls,
      next.installs,
      draft.value.allowedCascade
    )
    draft.value = allowed.length
      ? { ...next, allowedCascade: allowed }
      : { installs: next.installs, uninstalls: next.uninstalls }
  }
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
  let directFlights = 0
  onScopeDispose(() => {
    unlisten?.()
    offConnected()
    // 直达安装离页后仍由主进程继续；只有用户手动预览/确认中的草稿才随页面取消。
    if (!directFlights && (state.value.phase === 'confirm' || state.value.phase === 'planning'))
      void api?.pluginBatchCancel(operationId.value).catch(() => {})
  })

  async function enabled() {
    try {
      await initial
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      return false
    }
    if (!available.value) message.error(t('bootstrap.pluginConflict.runtimeUnsupported'))
    return available.value
  }

  async function queueInstalls(rows: readonly PluginCatalogDocument[]) {
    if (!(await enabled())) return false
    if (running.value || state.value.phase === 'confirm') return false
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
      return false
    }
    const all = new Map(draft.value.installs.map(item => [item.pluginName, item]))
    for (const item of added) all.set(item.pluginName, item)
    updateDraft({
      installs: [...all.values()],
      uninstalls: draft.value.uninstalls.filter(name => !all.has(name)),
    })
    message.success(t('bootstrap.pluginBatch.added'))
    return true
  }

  async function queueUninstall(name: string) {
    if (!(await enabled())) return false
    if (running.value || state.value.phase === 'confirm') return false
    if (state.value.phase === 'done' || state.value.phase === 'rolled_back') {
      state.value = { phase: 'idle' }
      operationId.value = undefined
    }
    updateDraft({
      installs: draft.value.installs.filter(p => p.pluginName !== name),
      uninstalls: [...new Set([...draft.value.uninstalls, name])],
    })
    message.success(t('bootstrap.pluginBatch.added'))
    return true
  }

  function remove(name: string) {
    updateDraft({
      installs: draft.value.installs.filter(p => p.pluginName !== name),
      uninstalls: draft.value.uninstalls.filter(p => p !== name),
    })
  }

  function edit() {
    // 保留草稿和上一轮编号；主进程根据选择是否变化决定是否换号。
    const cancelling = state.value.phase === 'confirm' || state.value.phase === 'planning'
    open.value = false
    if (cancelling)
      void api
        ?.pluginBatchCancel(operationId.value)
        .catch(error => message.error(apiErrorMessage(error, t('core.plugins.actionFailed'))))
    if (state.value.phase === 'done' || state.value.phase === 'rolled_back')
      operationId.value = undefined
  }

  const needsAttention = (snapshot: PluginBatchSnapshot) =>
    snapshot.phase === 'repair' ||
    snapshot.phase === 'rolled_back' ||
    (snapshot.phase === 'failed' && Boolean(snapshot.report))

  /**
   * 普通点击安装/卸载/更新的直达入口：沿用现有批量流程自动检查并确认，
   * 正常情况不弹出批量面板；只有冲突、回滚或需要修复时才把面板打开。
   */
  async function runDirect(selection: PluginBatchSelection): Promise<PluginBatchSnapshot> {
    if (!api) return { phase: 'failed', message: t('core.plugins.actionFailed') }
    try {
      if (!(await enabled())) return { phase: 'failed', message: t('core.plugins.actionFailed') }
    } catch {
      return { phase: 'failed', message: t('core.plugins.actionFailed') }
    }
    if (running.value || state.value.phase === 'confirm')
      return { phase: 'failed', message: t('core.plugins.actionFailed') }

    directFlights += 1
    try {
      const nextSelection: PluginBatchSelection = {
        installs: selection.installs.map(item => ({ ...item })),
        uninstalls: [...selection.uninstalls],
      }
      if (['done', 'rolled_back', 'failed', 'cancelled'].includes(state.value.phase)) {
        state.value = { phase: 'idle' }
        operationId.value = undefined
      }
      draft.value = nextSelection
      open.value = false
      try {
        const preview = await api.pluginBatchPreview(nextSelection)
        if (preview.operationId) operationId.value = preview.operationId
        state.value = preview
        if (preview.phase === 'confirm' && preview.plan?.changes.lockSha256) {
          await api.pluginBatchConfirm(
            preview.plan.operationId,
            preview.plan.changes.lockSha256,
            'wait'
          )
          try {
            const settled = await api.pluginBatchStatus()
            if (settled.snapshot) state.value = settled.snapshot
          } catch {
            // 状态事件仍会到达；读取失败时保留事件驱动的最新快照。
          }
        }
        if (needsAttention(state.value)) open.value = true
        return state.value
      } catch (error) {
        if (state.value.phase === 'confirm' || state.value.phase === 'planning')
          void api.pluginBatchCancel?.().catch(() => {})
        const failed: PluginBatchSnapshot = {
          phase: 'failed',
          message: apiErrorMessage(error, t('core.plugins.actionFailed')),
        }
        state.value = failed
        return failed
      }
    } finally {
      directFlights -= 1
    }
  }

  async function preview() {
    if (!api || running.value) return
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
          ...(draft.value.allowedCascade?.length && {
            allowedCascade: [...draft.value.allowedCascade],
          }),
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
      await api.pluginBatchConfirm(
        plan.operationId,
        plan.changes.lockSha256,
        policy,
        plan.lifecycle?.digest
      )
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
    }
  }

  async function cancel() {
    try {
      await api?.pluginBatchCancel(operationId.value)
    } catch (error) {
      message.error(apiErrorMessage(error, t('core.plugins.actionFailed')))
      throw error
    }
  }

  return {
    graph,
    linked,
    updateDraft,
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
    runDirect,
    edit,
    cancel,
  }
}

export type PluginBatchController = ReturnType<typeof usePluginBatch>
