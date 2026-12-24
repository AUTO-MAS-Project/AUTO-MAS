import { clamp, itemOf, MAX_MINUTES, queueOf, updateQueue } from './editBase'
import { isFile } from './fileQueue'
import type { TimelineItem, TimelinePlan } from './types'

/** 改一块；change 交回原对象就当没改。 */
export function updateItem(
  plan: TimelinePlan,
  itemId: string,
  change: (item: TimelineItem) => TimelineItem
): TimelinePlan {
  const item = itemOf(plan, itemId)
  const queue = queueOf(plan, itemId)
  const next = item && change(item)
  if (!queue || !next || next === item) return plan
  return updateQueue(plan, queue.id, old => ({
    ...old,
    items: old.items.map(other => (other === item ? next : other)),
  }))
}

/** 选哪几个账号；all 是这个托管的全部账号，全选存成 null，一个都不选不算。 */
export const setUsers = (
  plan: TimelinePlan,
  itemId: string,
  users: readonly string[] | null,
  all: readonly string[]
): TimelinePlan =>
  updateItem(plan, itemId, item => {
    const picked = all.filter(user => users === null || users.includes(user))
    if (users !== null && !picked.length) return item
    const next = users === null || picked.length === all.length ? null : picked
    return String(next) === String(item.users) ? item : { ...item, users: next }
  })

/** 这一块在哪几天跑。脚本文件没有地方存，队列哪天跑它就哪天跑。 */
export const setDays = (plan: TimelinePlan, itemId: string, days: boolean[]): TimelinePlan =>
  updateItem(plan, itemId, item =>
    isFile(item) || String(days) === String(item.days) ? item : { ...item, days: [...days] }
  )

/** 预计几分钟，null = 按历史。脚本文件没有地方存，只能按历史。 */
export const setEstimate = (
  plan: TimelinePlan,
  itemId: string,
  estimate: number | null
): TimelinePlan =>
  updateItem(plan, itemId, item => {
    const next = estimate === null || isFile(item) ? null : clamp(estimate, 1, MAX_MINUTES)
    return next === item.estimate ? item : { ...item, estimate: next }
  })
