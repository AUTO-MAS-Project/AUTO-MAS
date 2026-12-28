import { DAY } from './clock'
import {
  addQueue,
  clamp,
  dropQueue,
  newQueue,
  newSlot,
  queueById,
  triggerCount,
  updateQueue,
} from './editBase'
import type { EditContext, Naming } from './editBase'
import { leadOf } from './fileQueue'
import { moveSlot, removeSlot } from './editTriggers'
import type { Lane, Minute, TimelinePlan } from './types'

export const setPaused = (plan: TimelinePlan, queueId: string, paused: boolean): TimelinePlan =>
  updateQueue(plan, queueId, queue => (queue.paused === paused ? queue : { ...queue, paused }))

/** 清空就用主角的名字。 */
export const setName = (
  plan: TimelinePlan,
  queueId: string,
  name: string,
  { nameOf }: Pick<EditContext, 'nameOf'>
): TimelinePlan =>
  updateQueue(plan, queueId, queue => {
    const lead = leadOf(queue.items)
    const next = name.trim() || (lead ? nameOf(lead) : queue.name)
    return next === queue.name ? queue : { ...queue, name: next }
  })

/** 完成后的动作；不给 delay 就留着原来的延时。没有块的队列去掉动作就什么都不剩，整条删掉。 */
export function setPower(
  plan: TimelinePlan,
  queueId: string,
  signal: string | null,
  delay?: number
): TimelinePlan {
  const queue = queueById(plan, queueId)
  if (!queue) return plan
  if (signal === null && !queue.items.length) return dropQueue(plan, queueId)
  const powerDelay = delay === undefined ? queue.powerDelay : clamp(delay, 1, DAY)
  if (signal === queue.power && powerDelay === queue.powerDelay) return plan
  return updateQueue(plan, queueId, old => ({ ...old, power: signal, powerDelay }))
}

export interface NewPower {
  signal: string
  /** 队列名，用动作的名字 */
  name: string
  delay?: number
}

/** 动作拖到空处：只有动作、没有块的定时队列。 */
export const insertPower = (
  plan: TimelinePlan,
  { signal, name, delay = 1 }: NewPower,
  minute: Minute,
  ctx: Naming
): TimelinePlan =>
  addQueue(
    plan,
    newQueue(
      {
        name,
        items: [],
        slots: [newSlot(minute, ctx.newId)],
        power: signal,
        powerDelay: clamp(delay, 1, DAY),
      },
      ctx
    )
  )

export type PowerTarget = { kind: 'at'; minute: Minute } | { kind: 'queue'; queueId: string }

/** 挪已经排着的动作：贴到另一条队列最后，或者单独成一条定时的。延时跟着走，from 同 MoveOptions。 */
export function movePower(
  plan: TimelinePlan,
  queueId: string,
  target: PowerTarget,
  { slotId = null, name, from }: { slotId?: string | null; name: string; from?: Minute },
  ctx: EditContext
): TimelinePlan {
  const queue = queueById(plan, queueId)
  if (!queue?.power) return plan
  const { power: signal, powerDelay: delay } = queue
  const alone = !queue.items.length
  const slot = queue.slots.find(old => old.id === slotId) ?? queue.slots.find(old => old.enabled)
  if (target.kind === 'at') {
    if (!alone || !slot) {
      return insertPower(setPower(plan, queueId, null), { signal, name, delay }, target.minute, ctx)
    }
    return moveSlot(plan, queueId, slot.id, target.minute, from)
  }
  const to = queueById(plan, target.queueId)
  if (!to || to === queue) return plan
  // 定时关机一天几次的，只拿走拖着的那一次
  const rest =
    alone && slot && triggerCount(queue) > 1
      ? removeSlot(plan, queueId, slot.id)
      : setPower(plan, queueId, null)
  return setPower(rest, to.id, signal, delay)
}

/** 时间轴上还没有这一行就加上；和放下那一块算同一步，撤销时一起回去。 */
export const addLane = (plan: TimelinePlan, lane: Lane): TimelinePlan =>
  plan.lanes.some(old => old.id === lane.id) ? plan : { ...plan, lanes: [...plan.lanes, lane] }
