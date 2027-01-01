<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { CloseOutlined } from '@ant-design/icons-vue'
import { parseConfigTime } from '@/core/runtime/configDateTime'
import type { QueueTimeSet, QueueTimeSetPatch } from '../useQueueTimeSets'
import { formatWeekdaySummary, normalizeClockInput, sortWeekdays } from '../queueFormat'
import {
  timeSetClock,
  timeSetDraftValues,
  timeSetDraftPatch,
  type QueueTimeDraftField,
} from '../queueTimeDraft'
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
const edited = reactive(new Set<QueueTimeDraftField>())
const dirty = computed(() => edited.size > 0)
const failed = ref(false)
const attempted = ref(false)
const draft = reactive(timeSetDraftValues(props.timeSet, props.displayTime))

function syncDraft() {
  const latest = timeSetDraftValues(props.timeSet, props.displayTime)
  for (const key of Object.keys(latest) as QueueTimeDraftField[]) {
    // 保护本窗口正在编辑的字段，其他窗口修改的启用状态和日期仍及时回显。
    if (!edited.has(key)) Object.assign(draft, { [key]: latest[key] })
  }
}

watch(() => props.timeSet, syncDraft, { immediate: true, deep: true })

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
        time: timeSetClock(ts, props.displayTime),
      })
    : formatWeekdaySummary(ts.days, t) + ' ' + props.displayTime(ts.time)
}

function edit(field: QueueTimeDraftField) {
  edited.add(field)
}

function editAndSave(field: QueueTimeDraftField) {
  edit(field)
  void save([field])
}

// 启停只跟随已保存的规则，不能被未完成的时间草稿阻止或在重试时重放。
async function setEnabled(enabled: boolean) {
  if (busy.value) return
  const label = (value: boolean) =>
    value ? t('core.queue.flow.enabled') : t('core.queue.flow.disabled')
  busy.value = true
  try {
    await props.updateTime(
      props.timeSet,
      { enabled },
      t('core.queue.time.colStatus'),
      label(props.timeSet.enabled),
      label(enabled)
    )
  } finally {
    busy.value = false
  }
}

async function save(fields?: QueueTimeDraftField[]) {
  if (busy.value) return
  const saving = new Set(fields ? fields.filter(field => edited.has(field)) : edited)
  if (!saving.size) return
  if (edited.has('scheduleType')) {
    saving.add('scheduleType')
    saving.add('timeHHmm')
    if (calendarMode.value) {
      saving.add('startDate')
      saving.add('intervalDays')
    }
  }
  attempted.value = true
  if (
    (saving.has('timeHHmm') && !validClock.value) ||
    (saving.has('startDate') && !validDate.value) ||
    (saving.has('intervalDays') && !validInterval.value)
  )
    return
  if (saving.has('timeHHmm')) {
    const clock = validClock.value
    if (!clock) return
    draft.timeHHmm = clock
  }
  const patch = timeSetDraftPatch(draft, saving)
  const after = describe({
    ...props.timeSet,
    ...patch,
    time: patch.timeHHmm ?? props.timeSet.time,
    localTime: calendarMode.value && patch.timeHHmm ? patch.timeHHmm : props.timeSet.localTime,
    days: patch.days ? sortWeekdays(patch.days) : props.timeSet.days,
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
    if (ok) {
      for (const field of saving) edited.delete(field)
      if (saving.has('scheduleType') && !calendarMode.value) {
        edited.delete('startDate')
        edited.delete('intervalDays')
      }
      syncDraft()
      if (!dirty.value) {
        failed.value = false
        attempted.value = false
      }
    } else {
      failed.value = true
    }
  } catch {
    failed.value = true
  } finally {
    busy.value = false
  }
}

function setMode(value: string | number) {
  draft.scheduleType = value as typeof draft.scheduleType
  editAndSave('scheduleType')
}

function setDays(days: string[]) {
  draft.days = days
  editAndSave('days')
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
        :checked="timeSet.enabled"
        :disabled="busy"
        :aria-label="t('core.queue.time.colStatus')"
        @update:checked="setEnabled"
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
            @change="editAndSave('startDate')"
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
            @change="edit('intervalDays')"
            @blur="save(['intervalDays'])"
            @press-enter="save(['intervalDays'])"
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
          @input="edit('timeHHmm')"
          @blur="save(['timeHHmm'])"
          @press-enter="save(['timeHHmm'])"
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
      <a-button size="small" :loading="busy" @click="save()">{{ t('core.common.retry') }}</a-button>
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
