import type { TimelineContext } from '../context'
import { itemOf, queueOf } from '../model/edit'
import type { DropResult } from '../model/edit'
import { minuteOfDay } from '../model/clock'
import type { TimelinePlan, TimelineRun } from '../model/types'
import { joinedOnce } from './dragPlan'
import type { Dragged } from './dragPlan'
import type { Note, Session } from './dragSession'
import type { RunText } from './useRunText'

/** 拖着的时候影子上写什么。 */
export function createDragLabels(ctx: TimelineContext, text: RunText) {
  const { t, words } = text

  const nowLabel = (dragged: Dragged) =>
    dragged.kind === 'power'
      ? t('core.timeline.drag.powerOnce', { action: dragged.name })
      : t('core.timeline.drag.now')

  function draggedName({ dragged, isFile }: Session): string {
    if (dragged.kind !== 'item') return dragged.name
    if (isFile && !dragged.item.file) return t('core.timeline.panel.fact.file')
    return text.targetName({ scriptId: dragged.item.scriptId, file: dragged.item.file })
  }

  function labelOf(current: Session, plan: TimelinePlan, itemIds: string[]): string {
    const { result, copy, lane, newLane } = current.drop ?? {}
    if (!result || lane === undefined) return ''
    const label = targetLabel(current, result, plan, itemIds)
    const added = newLane
      ? t('core.timeline.drag.addRow', { row: text.laneName(lane), what: label })
      : label
    return copy ? t('core.timeline.drag.copy', { what: added }) : added
  }

  function targetLabel(
    { dragged, plan: before }: Session,
    result: DropResult,
    plan: TimelinePlan,
    [held]: string[]
  ): string {
    if (result.kind === 'next') {
      const every = plan.queues.find(queue => queue.items.some(item => item.id === held))?.loop
        ?.every
      const named = { time: words.time(result.guide), n: every ?? 0 }
      return t('core.timeline.drag.nextRound', named)
    }
    if (result.kind === 'lane') {
      return t('core.timeline.drag.moveTo', { row: text.laneName(result.lane) })
    }
    if (result.kind === 'power') {
      const last = before.queues.find(({ id }) => id === result.queueId)?.items.at(-1)
      const name = last ? text.targetName(last) : ''
      const action = dragged.kind === 'item' ? '' : dragged.name
      return t('core.timeline.drag.afterPower', { name, action })
    }
    if (result.kind !== 'place') return ''
    const { target } = result
    if (target.kind !== 'at') {
      // 脚本文件放下以后编号会变，照拖之前的找
      const beside = itemOf(before, target.itemId)
      if (!beside) return ''
      return target.kind === 'after'
        ? text.afterText(beside, target.gap ?? 0)
        : t('core.timeline.drag.before', { name: text.targetName(beside) })
    }
    const queue = queueOf(plan, held ?? '') ?? plan.queues.find(({ id }) => held === `${id}/power`)
    const slot = queue?.slots.find(({ minute }) => minute === minuteOfDay(target.minute))
    const isPower = dragged.kind === 'power' || (dragged.kind === 'run' && dragged.run.power)
    const parts = [slot && text.slotDays(slot), words.time(target.minute), isPower && dragged.name]
    return parts.filter(Boolean).join(' ')
  }

  function notesOf(
    current: Session,
    plan: TimelinePlan,
    held: string | undefined,
    /** 预览里它画成的那一次 */
    run: TimelineRun | null,
    /** 鼠标指着的那一行放不了 */
    why: Note
  ): Note[] {
    const { drop, from, dragged, plan: before } = current
    if (!drop || held === undefined) return []
    const notes: Note[] = []
    if (why.text) notes.push(why)
    const reason = run ? text.whyText(run) : ''
    const item = itemOf(plan, held)
    if (reason) notes.push({ text: reason })
    else if (
      item &&
      !why.text &&
      !drop.newLane &&
      drop.result.kind !== 'lane' &&
      item.lane !== from
    ) {
      notes.push({ text: t('core.timeline.drag.onRow', { row: text.laneName(item.lane) }) })
    }
    const once = joinedOnce(before, dragged, drop.result)
    if (once) {
      notes.push({ text: t('core.timeline.set.onceOn', { date: text.shortDate(once.day) }) })
    }
    const power = item ? queueOf(plan, held)?.power : null
    if (power) {
      const named = { action: text.powerName(power) }
      notes.push({ text: t('core.timeline.drag.withPower', named), icon: 'power' })
    }
    return notes
  }

  return { nowLabel, draggedName, labelOf, notesOf }
}
