import { computed } from 'vue'
import type { PluginCatalogDocument } from '@/api'
import { actionEditable, type InstallPhase } from './pluginCenterModel'
import type { PluginBatchController } from './usePluginBatch'

export interface InstallTask {
  uid: string
  pluginId: string
  upgrade: boolean
  phase: InstallPhase
}

/** 单项和全部更新共用 Runtime 批次，进度从同一张草稿派生。 */
export function usePluginInstallation(
  batch: PluginBatchController,
  isUpgrade: (uid: string) => boolean
) {
  const tasks = computed(() => {
    const phase: InstallPhase =
      batch.state.value.phase === 'handoff'
        ? 'restarting'
        : batch.running.value
          ? 'running'
          : 'queued'
    return new Map(
      batch.draft.value.installs.map(item => [
        item.uid,
        { uid: item.uid, pluginId: item.pluginName, phase, upgrade: isUpgrade(item.uid) },
      ])
    )
  })
  const installSequence = (rows: readonly PluginCatalogDocument[]) => {
    const allowed = rows.filter(row => actionEditable({ ui: row.ui }, 'install'))
    return allowed.length ? batch.queueInstalls(allowed) : Promise.resolve(false)
  }
  return {
    active: computed(() =>
      batch.running.value ? (tasks.value.values().next().value ?? null) : null
    ),
    taskOf: (uid: string): InstallTask | null => tasks.value.get(uid) ?? null,
    install: (row: PluginCatalogDocument) => installSequence([row]),
    installSequence,
  }
}

export type PluginInstallationController = ReturnType<typeof usePluginInstallation>
