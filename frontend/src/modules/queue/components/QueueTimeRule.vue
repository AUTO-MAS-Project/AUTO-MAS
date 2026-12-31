<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { CloseOutlined } from '@ant-design/icons-vue'
import { parseConfigTime } from '@/core/runtime/configDateTime'
import type { QueueTimeSet, QueueTimeSetPatch } from '../useQueueTimeSets'
import { formatWeekdaySummary, normalizeClockInput, sortWeekdays } from '../queueFormat'
import QueueWeekdaysSelect from './QueueWeekdaysSelect.vue'

const props = defineProps<{
  timeSet: QueueTimeSet
  displayTime: (raw: string) => string
  updateTime: (
    ts: QueueTimeSet,
    patch: QueueTimeSetPatch,
    field: string,
    before: string,
    after: string
  ) => Promise<boolean>
  deleteTime: (id: string) => Promise<boolean>
}>()

const { t } = useI18n()
const busy = ref(false)
const dirty = ref(false)
const failed = ref(false)
const attempted = ref(false)
const draft = reactive({
  enabled: true,
  scheduleType: 'weekly' as 'weekly' | 'calendar_interval',
  startDate: '',
  intervalDays: 2 as number | null,
  timeHHmm: '',
  days: [] as string[],
})

watch(
  () => props.timeSet,
  ts => {
    // 保存失败或未完成的输入保留在当前条目，不被后台刷新覆盖。
    if (dirty.value) return
    Object.assign(draft, {
      enabled: ts.enabled,
      scheduleType: ts.scheduleType ?? 'weekly',
      startDate: ts.startDate ?? '',
      intervalDays: ts.intervalDays ?? 2,
      timeHHmm: props.displayTime(ts.time),
      days: [...ts.days],
    })
  },
  { immediate: true, deep: true }
)

const modes = computed(() => [
  { value: 'weekly', label: t('core.queue.calendar.modeWeekly') },
  { value: 'calendar_interval', label: t('core.queue.calendar.modeInterval') },
])
const calendarMode = computed(() => draft.scheduleType === 'calendar_interval')
const validClock = computed(() => normalizeClockInput(draft.timeHHmm))
const validDate = computed(() => /^\d{4}-\d{2}-\d{2}$/.test(draft.startDate))
const validInterval = computed(
  () =>
    Number.isInteger(draft.intervalDays) &&
    Number(draft.intervalDays) >= 1 &&
    Number(draft.intervalDays) <= 365
)
const nextRun = computed(() => {
  // 后端已按目标日期的主机时区生成 ISO；保留其墙钟，避免当前偏移跨 DST 改变时刻。
  const match = props.timeSet.nextRunAt?.match(
    /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}):[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
  )
  if (!match) return undefined
  const parsed = parseConfigTime(match[1], 0)
  return parsed?.format('YYYY-MM-DDTHH:mm') === match[1]
    ? parsed.format('YYYY-MM-DD HH:mm')
    : undefined
})

function describe(ts: QueueTimeSet) {
  return ts.scheduleType === 'calendar_interval'
    ? t('core.queue.calendar.summary', {
        start: ts.startDate ?? '',
        days: ts.intervalDays ?? 2,
        time: props.displayTime(ts.time),
      })
    : formatWeekdaySummary(ts.days, t) + ' ' + props.displayTime(ts.time)
}

function edit() {
  dirty.value = true
  failed.value = false
}

async function save() {
  if (busy.value || !dirty.value) return
  attempted.value = true
  if (!validClock.value || (calendarMode.value && (!validDate.value || !validInterval.value)))
    return
  draft.timeHHmm = validClock.value
  const patch: QueueTimeSetPatch = {
    enabled: draft.enabled,
    days: sortWeekdays(draft.days),
    timeHHmm: draft.timeHHmm,
    scheduleType: draft.scheduleType,
    ...(calendarMode.value
      ? { startDate: draft.startDate, intervalDays: Number(draft.intervalDays) }
      : {}),
  }
  const after = describe({
    ...props.timeSet,
    ...patch,
    time: draft.timeHHmm,
    days: sortWeekdays(draft.days),
  })
  busy.value = true
  try {
    const ok = await props.updateTime(
      props.timeSet,
      patch,
      t('core.queue.calendar.title'),
      describe(props.timeSet),
      after
    )
    failed.value = !ok
    if (ok) {
      dirty.value = false
      attempted.value = false
    }
  } catch {
    failed.value = true
  } finally {
    busy.value = false
  }
}

function setMode(value: string | number) {
  draft.scheduleType = value as typeof draft.scheduleType
  edit()
  void save()
}

function setDays(days: string[]) {
  draft.days = days
  edit()
  void save()
}

async function remove() {
  if (busy.value) return
  busy.value = true
  try {
    await props.deleteTime(props.timeSet.id)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="time-rule" :aria-busy="busy">
    <div class="rule-heading">
      <a-checkbox
        v-model:checked="draft.enabled"
        :disabled="busy"
        :aria-label="t('core.queue.time.colStatus')"
        @change="
          edit()
          save()
        "
      />
      <a-segmented
        block
        class="rule-mode"
        :value="draft.scheduleType"
        :options="modes"
        :disabled="busy"
        :aria-label="t('core.queue.calendar.title')"
        @change="setMode"
      />
      <a-button
        size="small"
        type="text"
        :disabled="busy"
        :aria-label="t('core.queue.time.deleteConfirm')"
        @click="remove"
      >
        <CloseOutlined />
      </a-button>
    </div>
    <div class="rule-fields">
      <template v-if="calendarMode">
        <label class="rule-date">
          <span>{{ t('core.queue.calendar.startDate') }}</span>
          <a-date-picker
            v-model:value="draft.startDate"
            value-format="YYYY-MM-DD"
            format="YYYY-MM-DD"
            :allow-clear="false"
            :disabled="busy"
            :status="attempted && !validDate ? 'error' : undefined"
            :aria-label="t('core.queue.calendar.startDate')"
            @change="
              edit()
              save()
            "
          />
        </label>
        <label>
          <span>{{ t('core.queue.calendar.intervalDays') }}</span>
          <a-input-number
            v-model:value="draft.intervalDays"
            :min="1"
            :max="365"
            :precision="0"
            :disabled="busy"
            :status="attempted && !validInterval ? 'error' : undefined"
            :addon-after="t('core.queue.calendar.dayUnit')"
            :aria-label="t('core.queue.calendar.intervalDays')"
            @change="edit"
            @blur="save"
            @press-enter="save"
          />
        </label>
      </template>
      <label v-else class="rule-week">
        <span>{{ t('core.queue.time.colDays') }}</span>
        <div class="week-box">
          <QueueWeekdaysSelect :model-value="draft.days" :disabled="busy" @change="setDays" />
        </div>
      </label>
      <label class="rule-clock">
        <span>{{ t('core.queue.time.colTime') }}</span>
        <a-input
          v-model:value="draft.timeHHmm"
          :maxlength="5"
          :disabled="busy"
          :status="attempted && !validClock ? 'error' : undefined"
          :aria-label="t('core.queue.time.colTime')"
          @input="edit"
          @blur="save"
          @press-enter="save"
        />
      </label>
    </div>
    <p v-if="attempted && !validClock" class="warning" role="status">
      {{ t('core.queue.flow.invalidClock') }}
    </p>
    <p
      v-if="attempted && calendarMode && (!validDate || !validInterval)"
      class="warning"
      role="status"
    >
      {{ t('core.queue.calendar.invalid') }}
    </p>
    <div class="rule-next" aria-live="polite">
      <span
        >{{ t('core.queue.calendar.nextRun') }} ·
        {{ dirty ? t('core.queue.calendar.pending') : (nextRun ?? '—') }}</span
      >
      <small v-if="calendarMode" class="context">
        {{ t('core.queue.calendar.hint', { days: draft.intervalDays ?? 2 }) }}
      </small>
    </div>
    <div v-if="failed" class="rule-retry warning" role="status">
      <span>{{ t('core.queue.calendar.saveFailed') }}</span>
      <a-button size="small" :loading="busy" @click="save">{{ t('core.common.retry') }}</a-button>
    </div>
  </div>
</template>

<style scoped>
.time-rule {
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 6px;
  padding: 14px;
  margin: 12px 0;
}
.rule-heading,
.rule-fields,
.rule-retry {
  display: flex;
  align-items: center;
  gap: 10px;
}
.rule-mode {
  flex: 1;
  min-width: 0;
}
.rule-fields {
  align-items: stretch;
  flex-wrap: wrap;
  margin-top: 14px;
}
.rule-fields label {
  display: flex;
  flex: 1 1 120px;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.rule-fields label > span {
  color: var(--soft);
  font-size: 12px;
}
.rule-fields .rule-date {
  flex-grow: 1.5;
  flex-basis: 150px;
}
.rule-fields .rule-week {
  flex-grow: 2;
  flex-basis: 180px;
}
.rule-fields .rule-clock {
  flex-grow: 0;
  flex-basis: 90px;
}
.rule-fields :deep(.ant-input-number-group-wrapper),
.rule-fields :deep(.ant-input-number) {
  width: 100%;
}
.rule-fields .week-box {
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.rule-next {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 14px;
  padding: 10px;
  border-radius: 6px;
  background: var(--focus);
  font-variant-numeric: tabular-nums;
}
.rule-retry {
  margin-top: 10px;
  flex-wrap: wrap;
  justify-content: space-between;
}
</style>
