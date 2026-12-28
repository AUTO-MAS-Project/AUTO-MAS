import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTimelineContext } from '../context'
import { DAY } from '../model/clock'
import { gapOf, previousItem } from '../model/edit'
import { leadOf } from '../model/fileQueue'
import type { DayIndex, TimelineItem, TimelineRun, TimelineSlot } from '../model/types'
import { everyText } from './blockModel'
import { stateTag, waitReason } from './runPanelModel'
import { useTimelineEdit } from './useTimelineEdit'
import { useTimelineWords } from './useTimelineWords'

/** 时间轴上的块怎么写成字：叫什么、怎么开始、为什么在等。 */
export function useRunText() {
  const ctx = useTimelineContext()
  const base = useTimelineWords()
  const { editContext, createId } = useTimelineEdit()
  const { t, words, say, daysText, shortDate, targetName } = base

  const { locale } = useI18n()
  const weekday = computed(() => new Intl.DateTimeFormat(locale.value, { weekday: 'short' }))
  /** 周三 */
  const weekdayText = (day: DayIndex) => weekday.value.format(ctx.clock.value.toDate(day * DAY))

  const slotDays = (slot: TimelineSlot) =>
    slot.once === null
      ? daysText(slot.days)
      : t('core.timeline.set.onceOn', { date: shortDate(slot.once) })
  /** 19:00；不是每天都跑的带上哪几天 */
  const slotText = (slot: TimelineSlot) => {
    const daily = slot.once === null && slot.days.every(Boolean)
    return daily ? words.time(slot.minute) : `${words.time(slot.minute)} ${slotDays(slot)}`
  }

  /** 接在谁后面、隔几分钟。 */
  const afterText = (item: Pick<TimelineItem, 'scriptId' | 'file'>, gap: number | null) => {
    const name = targetName(item)
    return gap
      ? t('core.timeline.drag.afterGap', { name, n: gap })
      : t('core.timeline.drag.after', { name })
  }

  /** 一项怎么开始，行菜单和提示里用。代表整条的那一块写整条怎么开始，哪怕前面粘着脚本文件。 */
  function howText(item: TimelineItem): string {
    const queue = ctx.queueOf(item.id)
    if (!queue) return ''
    const plan = ctx.plan.value
    const first = leadOf(queue.items)?.id === item.id ? queue.items[0] : item
    const before = previousItem(plan, first.id)
    const parts = before ? [afterText(before, gapOf(plan, first.id))] : []
    if (first === queue.items[0]) {
      parts.push(...queue.slots.filter(slot => slot.enabled).map(slotText))
      if (queue.startup !== 'Never') parts.push(t('core.timeline.panel.trigger.startup'))
      if (queue.loop) parts.push(everyText(queue.loop, t))
    }
    if (queue.paused) parts.push(t('core.timeline.panel.idle.paused'))
    return parts.join(' · ') || t('core.timeline.panel.idle.none')
  }

  const whyText = (run: TimelineRun): string => {
    const reason = waitReason(run, words)
    return reason ? say(reason) : ''
  }
  const stateText = (run: TimelineRun) => say(stateTag(run, ctx.beat.value, words).text)

  return {
    ...base,
    weekdayText,
    slotDays,
    slotText,
    afterText,
    howText,
    whyText,
    stateText,
    editContext,
    createId,
  }
}

export type RunText = ReturnType<typeof useRunText>
