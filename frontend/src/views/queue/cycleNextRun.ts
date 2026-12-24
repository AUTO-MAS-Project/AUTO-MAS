import type { QueueConfig_Cycle } from '@/api'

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
  const shift = (change.IntervalMinutes - (cycle.IntervalMinutes ?? 480)) * 60_000
  return {
    NextRunAtOverride: new Date(Math.max(now, Date.parse(planned) + shift)).toISOString(),
  }
}
