import type { QueueConfig_Cycle } from '@/api'
import { isHeld } from '../timeline/model/runRules'

/**
 * 从跑完算起的，下次是后端跑完时写好的，改了间隔、改回从开始算，它自己不会跟着变，要一起改。
 * 用不着改的交回空对象。
 */
export function nextRunAfter(
  cycle: QueueConfig_Cycle | null | undefined,
  change: Pick<QueueConfig_Cycle, 'IntervalMinutes' | 'IntervalAnchor'>,
  now = Date.now()
): Pick<QueueConfig_Cycle, 'NextRunAtOverride'> {
  const planned = cycle?.NextRunAtOverride
  if (!planned || cycle.IntervalAnchor !== 'finish') return {}
  if (change.IntervalAnchor === 'start') return { NextRunAtOverride: null }
  if (!change.IntervalMinutes) return {}
  // 正跑着的不动：跑完后端自己会按新间隔重写，写了反而马上再来一轮、当成用户指定的
  if (isHeld(Date.parse(planned) / 60_000, now / 60_000)) return {}
  const shift = (change.IntervalMinutes - (cycle.IntervalMinutes ?? 480)) * 60_000
  return {
    NextRunAtOverride: new Date(Math.max(now, Date.parse(planned) + shift)).toISOString(),
  }
}
