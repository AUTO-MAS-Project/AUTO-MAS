import type { Minute, TimelineItem, TimelineRun, TimelineScript } from './types'

/** 没跑过的先按这么久画：托管半小时，脚本文件 5 分钟。 */
const SCRIPT_MINUTES = 30
const FILE_MINUTES = 5

/**
 * 从跑完算起的循环，跑着的时候后端一直把下次推在十分钟以内（run_follow.py 的 _AHEAD）。
 * 推算用的「现在」十几秒才走一次，多留半分钟，不然刚写好的那一下会当成用户自己挪的。
 */
const HELD_AHEAD = 10.5

/** 离现在这么近的下次，当成正跑着、后端推出来的，不是真的排期。 */
export const isHeld = (next: Minute, now: Minute): boolean => next - now <= HELD_AHEAD

export const enabledUsers = (script: TimelineScript): string[] =>
  script.users.filter(user => user.enabled).map(user => user.id)

/** 按历史用时算几个账号要多久；没跑过为 null。 */
export function estimateFor(
  script: TimelineScript,
  users: readonly string[] | null
): number | null {
  if (script.estimate === null) return null
  const all = enabledUsers(script).length
  const share = !users?.length || !all ? 1 : Math.min(users.length, all) / all
  return Math.max(1, Math.round(script.estimate * share))
}

/** 历史用时从哪查。 */
export interface EstimateSource {
  scriptOf(id: string | null): TimelineScript | undefined
  fileOf(path: string): number | null | undefined
}

/** 一块画多长：自己填了的照填的，没填按历史，没跑过按默认。 */
export function estimateOf(
  item: Pick<TimelineItem, 'scriptId' | 'file'> & {
    users: readonly string[] | null
    estimate?: number | null
  },
  { scriptOf, fileOf }: EstimateSource
): number {
  if (item.estimate) return item.estimate
  if (item.file) return fileOf(item.file) ?? FILE_MINUTES
  const script = scriptOf(item.scriptId)
  return (script && estimateFor(script, item.users)) ?? SCRIPT_MINUTES
}

export const isAccepted = (run: TimelineRun): boolean => run.taskId !== null

/** 还没开跑的计划，和因为星期不对、动作被别的抢先，推算出来就跑不了的 */
export const isPlanned = (run: TimelineRun): boolean =>
  run.state === 'plan' || (run.state === 'skipped' && !isAccepted(run))

/** 已经受理、还没完的，和到了点在排队的 */
export const isBusy = ({ state }: TimelineRun): boolean =>
  state === 'running' || state === 'waiting' || state === 'next'

export const isOver = (run: TimelineRun): boolean => !isPlanned(run) && !isBusy(run)

/** 别的队列先跑完、它的动作算数，这一个这次不做。只有完成后的动作会这样。 */
export const isBlocked = (run: TimelineRun): boolean =>
  run.state === 'skipped' && run.blockedBy !== null

/** 那天不跑的不画。 */
export const isDrawn = (run: TimelineRun): boolean => run.state !== 'skipped' || isBlocked(run)
