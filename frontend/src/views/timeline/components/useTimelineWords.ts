import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { POWER_ACTION_LABEL_KEY } from '@/views/scheduler/schedulerConstants'
import { useTimelineContext } from '../context'
import { DAY, dayOf, minuteOfDay, wholeMinutes } from '../model/clock'
import { fileName } from '../model/names'
import type { DayIndex, Minute } from '../model/types'
import type { PanelWords, Phrase } from './runPanelModel'

const pad = (value: number) => String(value).padStart(2, '0')

/** 当天第几分钟写成 08:05。 */
export const clockText = (minute: Minute): string => {
  // 推算出来的时刻会差一点点不到整分
  const whole = Math.floor(minuteOfDay(minute + 1e-6))
  return `${pad(Math.floor(whole / 60))}:${pad(whole % 60)}`
}

/** 时间轴上的时刻、行名、托管名怎么写成字。 */
export function useTimelineWords() {
  const { t, locale } = useI18n()
  const ctx = useTimelineContext()

  const relative = computed(() => new Intl.RelativeTimeFormat(locale.value, { numeric: 'auto' }))
  const weekdayDate = computed(
    () =>
      new Intl.DateTimeFormat(locale.value, { weekday: 'short', month: 'numeric', day: 'numeric' })
  )
  const monthDay = computed(
    () => new Intl.DateTimeFormat(locale.value, { month: 'numeric', day: 'numeric' })
  )
  // 中日文一个字就认得出是周几，别的语言要写短名
  const oneLetter = computed(() => /^(zh|ja)/.test(locale.value))
  const weekdays = computed(() => {
    const format = new Intl.DateTimeFormat(locale.value, {
      weekday: oneLetter.value ? 'narrow' : 'short',
    })
    // 2024-01-01 是周一
    return Array.from({ length: 7 }, (_, i) => format.format(new Date(2024, 0, 1 + i)))
  })

  const dateOf = (day: DayIndex) => ctx.clock.value.toDate(day * DAY)
  const shortDate = (day: DayIndex) => monthDay.value.format(dateOf(day))
  const dayText = (day: DayIndex) => {
    const offset = day - dayOf(ctx.beat.value)
    return Math.abs(offset) < 2
      ? relative.value.format(offset, 'day')
      : weekdayDate.value.format(dateOf(day))
  }

  /** 在哪几天跑：每天、工作日、周一三五。 */
  const daysText = (days: readonly boolean[]) => {
    if (days.every(Boolean)) return t('core.plan.week.ALL')
    const key = days.map(Number).join('')
    if (key === '1111100') return t('core.timeline.panel.days.workdays')
    if (key === '0000011') return t('core.timeline.panel.days.weekend')
    const names = weekdays.value.filter((_, i) => days[i])
    return t('core.timeline.panel.days.some', { days: names.join(oneLetter.value ? '' : ' ') })
  }

  const laneName = (id: string) =>
    [...ctx.lanes.value, ...ctx.addableLanes.value].find(lane => lane.id === id)?.name ?? id

  const powerName = (signal: string) =>
    signal in POWER_ACTION_LABEL_KEY
      ? t(POWER_ACTION_LABEL_KEY[signal as keyof typeof POWER_ACTION_LABEL_KEY])
      : signal
  /** 托管名、文件名或者动作名。 */
  const targetName = (target: {
    scriptId: string | null
    name?: string
    file: string | null
    power?: string | null
  }) => {
    if (target.power) return powerName(target.power)
    if (target.file) return fileName(target.file)
    const name = ctx.scriptOf(target.scriptId)?.name ?? target.name
    return name || t('core.scheduler.overview.unknownScript')
  }

  const words: PanelWords = {
    time: clockText,
    when: minute =>
      dayOf(minute) === dayOf(ctx.beat.value)
        ? clockText(minute)
        : `${dayText(dayOf(minute))} ${clockText(minute)}`,
    length: value => {
      const minutes = wholeMinutes(value)
      if (minutes >= 2 * DAY) {
        const hours = Math.floor((minutes % DAY) / 60)
        return t('core.timeline.panel.length.days', { days: Math.floor(minutes / DAY), hours })
      }
      if (minutes < 120) return t('core.timeline.panel.length.minutes', { minutes })
      const named = { hours: Math.floor(minutes / 60), minutes: minutes % 60 }
      return t('core.timeline.panel.length.hours', named)
    },
    lane: laneName,
    target: targetName,
    power: powerName,
  }
  const say = (value: string | Phrase) =>
    typeof value === 'string' ? value : t(value.key, value.named ?? {})

  return {
    t,
    words,
    say,
    weekdays,
    shortDate,
    dayText,
    daysText,
    laneName,
    targetName,
    powerName,
  }
}
