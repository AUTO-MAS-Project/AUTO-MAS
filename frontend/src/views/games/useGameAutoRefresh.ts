import { computed, onActivated, onDeactivated, ref, watch, type Ref } from 'vue'
import { useDocumentVisibility, useIntervalFn } from '@vueuse/core'
import { useGameTriggers } from '@/composables/useGameTriggers'
import { refreshIdleGame } from '@/services/gameOperations'
import { gameActionHint, gameDevices, type GameRow } from '@/types/games'
import { buildTargetOperationsMap, isTargetInUse } from './gamePresentation'

/** 只有游戏管理页需要轮询实际设备。托管配置等页面共用游戏快照，不启动轮询。 */
export function useGameAutoRefresh(rows: Ref<GameRow[]>, activeKey: Ref<string | undefined>) {
  const { refreshAutomatically } = useGameTriggers()
  const visibility = useDocumentVisibility()
  const active = ref(true)
  const failed = new Set<string>()
  const operations = computed(() => buildTargetOperationsMap(rows.value))
  const busy = computed(
    () =>
      operations.value.size > 0 ||
      rows.value.some(
        row => isTargetInUse(row) || gameDevices(row).some(device => device.document.ui?.usage)
      )
  )

  // 每秒检查一次。侧栏目标从上次实际发起探测起等 10 秒，选中后直接恢复每秒刷新。
  let tick = 0
  const nextBackgroundTick = new Map<string, number>()

  async function refresh(row: GameRow) {
    const { uid } = row
    nextBackgroundTick.set(uid, tick + 10)
    try {
      await refreshAutomatically(row)
      failed.delete(uid)
    } catch (error) {
      if (!failed.has(uid)) {
        window.electronAPI
          .getLogger('游戏管理')
          .warn(`自动刷新设备失败，将继续重试：${String(error)}`)
        failed.add(uid)
      }
    }
  }

  const { pause, resume } = useIntervalFn(
    () => {
      tick++
      if (busy.value) return
      for (const row of rows.value) {
        if (row.uid !== activeKey.value && tick < (nextBackgroundTick.get(row.uid) ?? 0)) continue
        const hint = gameActionHint(row, row.uid, 'refresh')
        if (hint?.editable && hint.state !== 'busy') void refreshIdleGame(row, () => refresh(row))
      }
    },
    1000,
    { immediate: false, immediateCallback: true }
  )
  onActivated(() => (active.value = true))
  onDeactivated(() => (active.value = false))
  watch(
    () => active.value && visibility.value === 'visible' && rows.value.length > 0,
    enabled => {
      if (enabled) resume()
      else {
        pause()
        nextBackgroundTick.clear()
      }
    },
    { immediate: true }
  )

  return operations
}
