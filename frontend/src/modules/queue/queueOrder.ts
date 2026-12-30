const QUEUE_ORDER_STORAGE_KEY = 'auto-mas.queue.displayOrder.v1'
const SHOW_DETAILS_STORAGE_KEY = 'auto-mas.queue.showDetails.v1'
const INSPECTOR_WIDTH_STORAGE_KEY = 'auto-mas.queue.inspectorWidth.v1'

/** 读取本地保存的队列展示顺序；损坏或不可用时安全回退为空数组。 */
export function loadQueueOrder(): string[] {
  try {
    const raw = window.localStorage.getItem(QUEUE_ORDER_STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed.filter((id): id is string => typeof id === 'string' && id.length > 0)
  } catch {
    return []
  }
}

/** 仅在浏览器可用时持久化队列展示顺序（不影响后端执行语义）。 */
export function saveQueueOrder(ids: readonly string[]): void {
  try {
    window.localStorage.setItem(QUEUE_ORDER_STORAGE_KEY, JSON.stringify([...new Set(ids)]))
  } catch {
    // 隐私模式或存储受限时忽略写入错误，不阻断页面交互
  }
}

/** 按本地顺序重排队列列表：保留已有相对顺序，未登记的新队列保持后端返回位置接在后面。 */
export function applyQueueOrder<T extends { id: string }>(
  queues: readonly T[],
  savedOrder: readonly string[]
): T[] {
  if (!savedOrder.length) return [...queues]
  const rank = new Map<string, number>()
  savedOrder.forEach((id, index) => {
    if (!rank.has(id)) rank.set(id, index)
  })
  return queues
    .map((item, originalIndex) => ({
      item,
      order: rank.get(item.id) ?? Number.MAX_SAFE_INTEGER,
      originalIndex,
    }))
    .sort((a, b) => a.order - b.order || a.originalIndex - b.originalIndex)
    .map(entry => entry.item)
}

export function loadShowQueueDetails(): boolean {
  try {
    return window.localStorage.getItem(SHOW_DETAILS_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

export function saveShowQueueDetails(value: boolean): void {
  try {
    window.localStorage.setItem(SHOW_DETAILS_STORAGE_KEY, value ? '1' : '0')
  } catch {
    // 忽略本地偏好写入失败
  }
}

export function loadInspectorWidth(): number | null {
  try {
    const raw = window.localStorage.getItem(INSPECTOR_WIDTH_STORAGE_KEY)
    if (!raw) return null
    const parsed = Number(raw)
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : null
  } catch {
    return null
  }
}

export function saveInspectorWidth(width: number | null): void {
  try {
    if (width === null) {
      window.localStorage.removeItem(INSPECTOR_WIDTH_STORAGE_KEY)
    } else {
      window.localStorage.setItem(INSPECTOR_WIDTH_STORAGE_KEY, String(Math.round(width)))
    }
  } catch {
    // 忽略本地偏好写入失败
  }
}
