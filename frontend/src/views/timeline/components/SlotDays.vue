<template>
  <a-popover trigger="click" placement="bottomLeft">
    <button type="button" class="slot-days" :title="t('core.timeline.set.slotDays')">
      <span>{{ text }}</span>
      <DownOutlined />
    </button>
    <template #content>
      <div class="slot-days-pop">
        <OptionCapsule
          :value="time.once === null ? 'weekly' : 'once'"
          :options="kinds"
          size="small"
          :aria-label="t('core.timeline.set.slotDays')"
          @change="setKind"
        />
        <WeekdayButtons
          v-if="time.once === null"
          :days="time.days"
          keep-one
          @change="emit('days', $event)"
        />
        <template v-else>
          <a-date-picker
            :value="dateFromDay(time.once, ctx.clock.value)"
            value-format="YYYY-MM-DD"
            :allow-clear="false"
            :disabled-date="isOut"
            :aria-label="t('core.timeline.set.once')"
            @change="pickDate($event as string)"
          />
          <small v-if="kept">{{ t('core.timeline.set.onceKept') }}</small>
        </template>
      </div>
    </template>
  </a-popover>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Dayjs } from 'dayjs'
import { DownOutlined } from '@ant-design/icons-vue'
import { OptionCapsule } from '@/components/ui'
import { useTimelineContext } from '../context'
import { dayOf } from '../model/clock'
import { dateFromDay, dayFromDate } from '../model/configTime'
import { nextSlotAt } from '../model/edit'
import type { DayIndex, TimelineSlot } from '../model/types'
import { WEEK_LIMIT } from './useBoardView'
import { useTimelineWords } from './useTimelineWords'
import WeekdayButtons from './WeekdayButtons.vue'

/** 一个时间在哪几天跑，或者只在哪一天跑一次。 */
const props = defineProps<{
  time: TimelineSlot
  /** 这一块自己关掉的几天，合起来写 */
  itemDays?: readonly boolean[]
  /** 只跑一次的跑完以后，队列还在、只是不画了 */
  kept: boolean
}>()
/** day：只在那天跑一次，null = 改回按星期。不能叫 once，Vue 把 onOnce 当成修饰符 */
const emit = defineEmits<{ days: [days: boolean[]]; day: [day: DayIndex | null] }>()

const ctx = useTimelineContext()
const { t, daysText, shortDate } = useTimelineWords()

const days = computed(() => props.time.days.map((on, i) => on && (props.itemDays?.[i] ?? true)))
const text = computed(() =>
  props.time.once === null
    ? daysText(days.value)
    : t('core.timeline.set.onceOn', { date: shortDate(props.time.once) })
)
const kinds = computed(() => [
  { value: 'weekly', label: t('core.timeline.set.weekly') },
  { value: 'once', label: t('core.timeline.set.once') },
])

/** 改成只跑一次，就是本来要跑的下一次。 */
function setKind(kind: unknown) {
  if (kind !== 'once') return emit('day', null)
  const now = ctx.now.value
  const next = nextSlotAt([{ ...props.time, days: days.value }], now, ctx.clock.value.weekdayOf)
  emit('day', dayOf(next ?? now))
}

/** 过去的，和时间轴翻不到的，都不给选 */
function isOut(date: Dayjs) {
  const { now, clock } = ctx
  const last = 7 * (WEEK_LIMIT + 1) - 1 - clock.value.weekdayOf(0)
  const text = date.format('YYYY-MM-DD')
  return text < dateFromDay(dayOf(now.value), clock.value) || text > dateFromDay(last, clock.value)
}
function pickDate(date: string) {
  const day = dayFromDate(date, ctx.clock.value)
  if (day !== null) emit('day', day)
}
</script>

<style scoped>
.slot-days {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 84px;
  height: 28px;
  padding: 0 9px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
}

.slot-days:hover,
.slot-days.ant-popover-open {
  background: var(--ant-color-fill-tertiary);
  color: var(--ant-color-text);
}

.slot-days :deep(.anticon) {
  font-size: 10px;
}

.slot-days-pop {
  display: grid;
  justify-items: start;
  gap: 8px;
}

.slot-days-pop small {
  max-width: 240px;
  color: var(--ant-color-text-secondary);
}
</style>
