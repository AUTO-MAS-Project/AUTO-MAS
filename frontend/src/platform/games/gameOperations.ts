import { triggerBusy } from '@/platform/services/backgroundTasks'
import { shallowReactive } from 'vue'
import { translate as t } from '@/platform/i18n'
import { gameActionHint, type GameRow } from '@/platform/games/games'

const SILENT_REFRESH_MS = 2000
// 刷新、设备按钮和配置保存分属不同组件，共用同一目标的在途请求。
const refreshing = shallowReactive(new Map<string, { row?: GameRow; ready: Promise<boolean> }>())
// 按游戏统计进行中的用户操作。搜索、新建和导入不指定现有游戏，仍暂停全页探测。
const foreground = new Map<string | undefined, number>()

export function displayGameRow(row: GameRow): GameRow {
  // 只忽略本页自动刷新产生的短暂忙态，其他操作与最终结果照常使用后端快照。
  const previous = refreshing.get(row.uid)?.row
  return previous && triggerBusy(gameActionHint(row, row.uid, 'refresh')) ? previous : row
}

export async function refreshIdleGame(row: GameRow, run: () => Promise<void>, onSlow: () => void) {
  const { uid } = row
  if (foreground.has(undefined) || foreground.has(uid) || refreshing.has(uid)) return
  const done = run()
  // 所有点击共用刷新开始时的期限，超时只结束静默和等待，不中断后台刷新。
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<boolean>(resolve => {
    timer = setTimeout(() => resolve(false), SILENT_REFRESH_MS)
  })
  const ready = Promise.race([done.then(() => true), timeout])
  refreshing.set(uid, { row, ready })
  try {
    if (!(await ready)) {
      refreshing.set(uid, { ready })
      onSlow()
      await done
    }
  } finally {
    clearTimeout(timer)
    refreshing.delete(uid)
  }
}

export async function runGameOperation<T>(uid: string | undefined, run: () => Promise<T>) {
  foreground.set(uid, (foreground.get(uid) ?? 0) + 1)
  try {
    const pending = uid && refreshing.get(uid)
    if (pending && !(await pending.ready)) throw new Error(t('core.games.refreshBusy'))
    return await run()
  } finally {
    const count = foreground.get(uid)!
    if (count === 1) foreground.delete(uid)
    else foreground.set(uid, count - 1)
  }
}
