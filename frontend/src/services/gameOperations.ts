import { triggerBusy } from '@/services/backgroundTasks'
import { shallowReactive } from 'vue'
import { gameActionHint, type GameRow } from '@/types/games'

// 刷新、设备按钮和配置保存分属不同组件，共用同一目标的在途请求。
const refreshing = shallowReactive(new Map<string, { row: GameRow; done: Promise<void> }>())
// 按游戏统计进行中的用户操作。搜索、新建和导入不指定现有游戏，仍暂停全页探测。
const foreground = new Map<string | undefined, number>()

export function isRefreshingGame(uid: string) {
  return refreshing.has(uid)
}

export function displayGameRow(row: GameRow): GameRow {
  // 只忽略本页自动刷新产生的短暂忙态，其他操作与最终结果照常使用后端快照。
  const previous = refreshing.get(row.uid)?.row
  return previous && triggerBusy(gameActionHint(row, row.uid, 'refresh')) ? previous : row
}

export async function refreshIdleGame(row: GameRow, run: () => Promise<void>) {
  if (foreground.has(undefined) || foreground.has(row.uid) || refreshing.has(row.uid)) return
  const done = run()
  refreshing.set(row.uid, { row, done })
  try {
    await done
  } finally {
    refreshing.delete(row.uid)
  }
}

export async function runGameOperation<T>(uid: string | undefined, run: () => Promise<T>) {
  foreground.set(uid, (foreground.get(uid) ?? 0) + 1)
  try {
    // 点击恰好落在静默刷新期间时，等本目标刷新结束，避免宿主拒绝用户操作。
    const pending = uid && refreshing.get(uid)
    if (pending) await pending.done
    return await run()
  } finally {
    const count = foreground.get(uid)!
    if (count === 1) foreground.delete(uid)
    else foreground.set(uid, count - 1)
  }
}
