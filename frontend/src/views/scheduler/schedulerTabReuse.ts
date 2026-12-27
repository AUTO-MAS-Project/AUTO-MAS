import type { TaskScopeDraft } from '@/composables/taskSelection'
import type { SchedulerStatus, SchedulerTab } from './schedulerConstants'

/** 队列 / 托管的默认范围：没有任何临时选择或参数覆盖。 */
export function isDefaultScopeDraft(scope: TaskScopeDraft | undefined): boolean {
  if (!scope) return true
  if (scope.selection !== 'all') return false
  if (Object.keys(scope.params ?? {}).length) return false
  if (!Array.isArray(scope.entries)) return false
  return scope.entries.every(
    entry =>
      entry.selection === 'all' &&
      !Object.keys(entry.params ?? {}).length &&
      !(entry.users ?? []).some(user => user.params && Object.keys(user.params).length)
  )
}

export interface ReusableTabOptions {
  statusFor: (tab: SchedulerTab) => SchedulerStatus
  /** 手动启动还没等到返回的标签页，跳过。 */
  startingKeys?: ReadonlySet<string>
}

/**
 * 找一个能接着跑该目标的调度台：选的是同一个目标、当前没有任务在跑、不是主调度台。
 *
 * 定时、循环、启动时运行每轮都是新的运行 ID，只按运行 ID 找台会一次多一个；
 * 主调度台留给手动操作，自动启动的任务不去覆盖上面的日志和已选的起始脚本 / 用户。
 * 没有运行记录的手动空白台、用户改过范围或参数的草稿也不参与复用。
 */
export const findReusableSchedulerTab = (
  tabs: readonly SchedulerTab[],
  targetId: string | null | undefined,
  options: ReusableTabOptions
): SchedulerTab | undefined => {
  if (!targetId) return undefined
  return tabs.find(
    tab =>
      tab.key !== 'main' &&
      !tab.starting &&
      !options.startingKeys?.has(tab.key) &&
      options.statusFor(tab) !== '运行' &&
      tab.selectedTaskId === targetId &&
      (tab.taskId !== null || tab.automatic === true) &&
      isDefaultScopeDraft(tab.scope)
  )
}
