import { computed, ref, shallowRef, watch } from 'vue'
import { type GlobalConfig } from '@/api'
import {
  fetchTaskTargetSnapshot,
  type TaskTarget,
  type TaskTargetSnapshot,
} from '@/platform/tasks/useTaskOptions'
import { getConfig, saveConfig } from '@/platform/config/config'
import type { SettingGroupChangeHandler } from '@/platform/config/settings'
import { mergeLegacyDesktopSessionTargets } from './desktopSessionTargets'
import { MAX_DESKTOP_SESSION_TARGETS } from '../../../electron/services/desktopSessionProtocol'

export interface DesktopSessionTargetRow {
  id: string
  kind?: TaskTarget['kind']
  name: string
  issue?: 'targetMissing'
  launchable: boolean
  /** 队列和托管名单里认得这一条。 */
  known: boolean
}

/** 只管理临时启动清单。执行能力由调度器在用户启动时按托管判断。 */
export function useDesktopSessionTargets(options: {
  settings: () => GlobalConfig
  save: SettingGroupChangeHandler
  onLoadFailed: () => void
}) {
  const snapshot = shallowRef<TaskTargetSnapshot>()
  const loading = ref(false)
  const adding = ref(false)
  const draft = shallowRef<string[] | null>(null)
  const startOnOpen = computed(
    () => draft.value ?? options.settings().DesktopSession?.StartOnOpen ?? []
  )
  const atLimit = computed(() => startOnOpen.value.length >= MAX_DESKTOP_SESSION_TARGETS)
  const candidates = computed(() =>
    (snapshot.value?.targets ?? []).filter(
      target => !startOnOpen.value.includes(target.value.toLowerCase())
    )
  )
  const rows = computed<DesktopSessionTargetRow[]>(() => {
    const known = new Map(snapshot.value?.targets.map(item => [item.value.toLowerCase(), item]))
    return startOnOpen.value.map(id => {
      const target = known.get(id)
      return {
        id,
        kind: target?.kind,
        name: target?.name ?? id,
        issue: !target && snapshot.value ? 'targetMissing' : undefined,
        launchable: Boolean(target),
        known: Boolean(target),
      }
    })
  })
  const launchIds = computed(() => rows.value.filter(row => row.known).map(row => row.id))

  async function load() {
    loading.value = true
    try {
      snapshot.value = await fetchTaskTargetSnapshot()
    } catch {
      options.onLoadFailed()
    } finally {
      loading.value = false
    }
  }

  async function save(ids: string[]) {
    if (adding.value) return false
    adding.value = true
    draft.value = ids
    try {
      return await options.save('DesktopSession', { StartOnOpen: ids })
    } catch {
      return false
    } finally {
      draft.value = null
      adding.value = false
    }
  }

  async function add(value: unknown) {
    if (typeof value !== 'string' || atLimit.value) return false
    const id = value.toLowerCase()
    if (!candidates.value.some(target => target.value.toLowerCase() === id)) return false
    return save([...startOnOpen.value, id])
  }

  function remove(id: string) {
    return save(startOnOpen.value.filter(value => value !== id))
  }

  let migrationStarted = false
  async function migrateLegacySelection(loaded: TaskTargetSnapshot) {
    if (migrationStarted) return
    migrationStarted = true
    let config: Awaited<ReturnType<typeof getConfig>>
    try {
      // 严格读取：配置文件读不出来时会抛错。常规读取会回落成默认配置（旧选择为空、没有标记），
      // 那样会在什么都没并进来的情况下置上迁移标记，旧选择就永久丢了。
      config = await getConfig({ strict: true })
    } catch {
      return
    }
    if (config.desktopSessionStartOnOpenMigrated === true) return
    const known = new Set(loaded.targets.map(target => target.value).map(id => id.toLowerCase()))
    const current = startOnOpen.value
    const merged = mergeLegacyDesktopSessionTargets(current, config.desktopSessionQueueIds, known)
    if (merged.length !== current.length && !(await save(merged))) return
    try {
      await saveConfig({ desktopSessionStartOnOpenMigrated: true })
    } catch {
      // 标记没写上时下次再并一次，重复的 id 会被去重。
    }
  }

  watch(
    [() => options.settings().DesktopSession, snapshot],
    ([group, loaded]) => {
      if (group && loaded) void migrateLegacySelection(loaded)
    },
    { immediate: true }
  )

  return {
    snapshot,
    loading,
    adding,
    startOnOpen,
    atLimit,
    candidates,
    rows,
    launchIds,
    load,
    add,
    remove,
  }
}
