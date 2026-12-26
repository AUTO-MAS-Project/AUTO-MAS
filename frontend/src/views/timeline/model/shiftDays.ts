import { DAY } from './clock'
import type { TimelinePlan } from './types'

/** 基准日往后挪了几天，只跑这一次的那天、手动指定的下次跟着平移；别的定时只记钟点，不用动。 */
export const shiftDays = (plan: TimelinePlan, days: number): TimelinePlan => ({
  ...plan,
  queues: plan.queues.map(queue => ({
    ...queue,
    slots: queue.slots.map(slot =>
      slot.once === null ? slot : { ...slot, once: slot.once + days }
    ),
    loop:
      queue.loop && queue.loop.next !== null
        ? { ...queue.loop, next: queue.loop.next + days * DAY }
        : queue.loop,
  })),
})
