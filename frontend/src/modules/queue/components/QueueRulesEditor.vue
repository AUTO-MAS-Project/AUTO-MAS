<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { Dayjs } from 'dayjs'
import { CloseOutlined, DownOutlined, PlusOutlined, RightOutlined } from '@ant-design/icons-vue'
import { PowerSignal, type QueueConfig_Info, type QueueUpdateIn } from '@/api'
import SettingToggleButton from '@/core/ui/SettingToggleButton.vue'
import FieldLabelWithHint from '@/shared/ui/FieldLabelWithHint.vue'
import ExtraScriptSection from '@/modules/scripts/public/ExtraScriptSection.vue'
import { isRemoteWeb } from '@/core/runtime/environment'
import { displayUtcOffset, hostZoneLabel, restartSelfUnavailable } from '@/core/runtime/hostTime'
import { parseConfigTime, serializeConfigTime } from '@/core/runtime/configDateTime'
import { triggerBusy, waitForBackgroundTask } from '@/core/services/backgroundTasks'
import type { QueueWorkspaceRecord } from '../useQueueWorkspace'
import type { QueueTimeSet } from '../useQueueTimeSets'
import { formatCycleDuration, formatWeekdaySummary, normalizeClockInput } from '../queueFormat'
import QueueWeekdaysSelect from './QueueWeekdaysSelect.vue'

const props = defineProps<{
  queue: QueueWorkspaceRecord
  displayTime: (raw: string) => string
  updateInfo: (
    patch: Partial<QueueConfig_Info>,
    field?: string,
    before?: string,
    after?: string
  ) => Promise<boolean>
  updateCycle: (
    patch: NonNullable<QueueUpdateIn['data']['Cycle']>,
    field?: string,
    before?: string,
    after?: string
  ) => Promise<{ ok: boolean; taskId?: string }>
  addTime: () => Promise<QueueTimeSet | null>
  updateTime: (
    ts: QueueTimeSet,
    patch: { enabled?: boolean; days?: string[]; timeHHmm?: string },
    field: string,
    before: string,
    after: string
  ) => Promise<boolean>
  deleteTime: (timeSetId: string) => Promise<boolean>
  onCreateFirstTask: () => void
}>()

const { t } = useI18n()
const clockErrorId = ref('')
const delayDraft = ref(1)
const intervalDraft = ref(480)
const extraSaving = ref(false)
const resetting = ref(false)
const advancedOpen = ref(false)
const extraScriptForm = ref({
  Info: {
    IfScriptBeforeTask: false,
    ScriptBeforeTask: '',
    IfScriptAfterTask: false,
    ScriptAfterTask: '',
  },
})

const hasActiveExtraScript = computed(
  () => Boolean(props.queue.info.IfScriptBeforeTask) || Boolean(props.queue.info.IfScriptAfterTask)
)

watch(
  () => props.queue.id,
  () => {
    clockErrorId.value = ''
    advancedOpen.value = hasActiveExtraScript.value
  },
  { immediate: true }
)

watch(
  () => props.queue.info,
  info => {
    delayDraft.value = info?.AfterAccomplishDelay ?? 1
    extraScriptForm.value = {
      Info: {
        IfScriptBeforeTask: info?.IfScriptBeforeTask ?? false,
        ScriptBeforeTask: info?.ScriptBeforeTask ?? '',
        IfScriptAfterTask: info?.IfScriptAfterTask ?? false,
        ScriptAfterTask: info?.ScriptAfterTask ?? '',
      },
    }
  },
  { immediate: true, deep: true }
)

watch(
  () => props.queue.cycle?.IntervalMinutes,
  val => {
    intervalDraft.value = val ?? 480
  },
  { immediate: true }
)

const zoneNote = computed(() =>
  isRemoteWeb ? ` (${t('bootstrap.comp.remoteHostTime', { zone: hostZoneLabel() })})` : ''
)

const startupOptions = computed(() => [
  { value: 'Never', label: t('core.queue.never') },
  { value: 'Always', label: t('core.queue.always') },
  { value: 'DailyFirst', label: t('core.queue.dailyFirst') },
])

const afterOptions = computed(() =>
  [
    PowerSignal.NO_ACTION,
    PowerSignal.SHUTDOWN,
    PowerSignal.SHUTDOWN_FORCE,
    PowerSignal.REBOOT,
    PowerSignal.HIBERNATE,
    PowerSignal.SLEEP,
    PowerSignal.KILL_SELF,
    PowerSignal.RESTART_SELF,
    PowerSignal.LOGOFF,
  ].map(value => ({
    value,
    label: t(`core.queue.action.${value}`),
    disabled: value === PowerSignal.RESTART_SELF && restartSelfUnavailable(),
  }))
)

const boolLabel = (value: boolean) =>
  value ? t('core.queue.flow.enabled') : t('core.queue.flow.disabled')

const nextRunOverride = computed(() =>
  parseConfigTime(props.queue.cycle?.NextRunAtOverride ?? '', displayUtcOffset())
)
const nextRunAuto = computed(() =>
  parseConfigTime(props.queue.cycle?.NextRunAt ?? '', displayUtcOffset())
)
const nextRunPlaceholder = computed(
  () => nextRunAuto.value?.format('YYYY-MM-DD HH:mm') ?? t('core.queue.cycle.nextRun')
)
const resetBusy = computed(
  () => resetting.value || triggerBusy(props.queue.hints.find(h => h.field === 'ResetTimer'))
)

function saveName(el: HTMLInputElement) {
  const next = el.value.trim()
  if (!next || next === props.queue.name) {
    el.value = props.queue.name
    return
  }
  void props.updateInfo({ Name: next }, t('core.queue.flow.fieldName'), props.queue.name, next)
}

function saveClock(ts: QueueTimeSet, el: HTMLInputElement) {
  const normalized = normalizeClockInput(el.value)
  if (!normalized) {
    clockErrorId.value = ts.id
    el.value = props.displayTime(ts.time)
    return
  }
  clockErrorId.value = ''
  const prevDisplay = props.displayTime(ts.time)
  el.value = normalized
  if (normalized === prevDisplay) return
  void props.updateTime(
    ts,
    { timeHHmm: normalized },
    t('core.queue.time.colTime'),
    prevDisplay,
    normalized
  )
}

function saveInterval() {
  const val = intervalDraft.value
  if (!Number.isInteger(val) || val < 1 || val > 10080) {
    intervalDraft.value = props.queue.cycle?.IntervalMinutes ?? 480
    return
  }
  const prev = props.queue.cycle?.IntervalMinutes ?? 480
  if (val === prev) return
  void props.updateCycle(
    { IntervalMinutes: val },
    t('core.queue.triggers.interval'),
    formatCycleDuration(prev, t),
    formatCycleDuration(val, t)
  )
}

function saveNextRun(value: Dayjs | null) {
  if (!value && !props.queue.cycle?.NextRunAtOverride) return
  const override = value
    ? serializeConfigTime(value, props.queue.cycle?.NextRunAtOverride ?? '', displayUtcOffset())
    : null
  const before = props.queue.cycle?.NextRunAtOverride
    ? (nextRunOverride.value?.format('MM-DD HH:mm') ?? '')
    : t('core.queue.cycle.followInterval')
  const after = value ? value.format('MM-DD HH:mm') : t('core.queue.cycle.followInterval')
  void props.updateCycle(
    { NextRunAtOverride: override },
    t('core.queue.cycle.nextRun'),
    before,
    after
  )
}

async function resetCycleTimer() {
  if (resetBusy.value) return
  resetting.value = true
  try {
    const res = await props.updateCycle({ ResetTimer: true })
    if (!res.ok) return
    const result = await waitForBackgroundTask(res.taskId)
    if (!result) throw new Error(t('core.plugins.outcomeUnknown'))
    if (result.state !== 'succeeded') {
      throw new Error(result.message || t('core.plugins.actionFailed'))
    }
    message.success(t('core.queue.triggers.reset'))
  } catch (error) {
    message.error(error instanceof Error ? error.message : String(error))
  } finally {
    resetting.value = false
  }
}

function onStartupChange(val: QueueConfig_Info['StartUpMode']) {
  const prev =
    startupOptions.value.find(o => o.value === (props.queue.info.StartUpMode ?? 'Never'))?.label ??
    ''
  const next = startupOptions.value.find(o => o.value === val)?.label ?? ''
  void props.updateInfo({ StartUpMode: val }, t('core.queue.runOnStart'), prev, next)
}

function onAfterChange(val: PowerSignal) {
  const prev = t(`core.queue.action.${props.queue.info.AfterAccomplish ?? PowerSignal.NO_ACTION}`)
  void props.updateInfo(
    { AfterAccomplish: val },
    t('core.queue.afterDone'),
    prev,
    t(`core.queue.action.${val}`)
  )
}

function saveDelay() {
  const val = delayDraft.value ?? 1
  if (!Number.isInteger(val) || val < 1 || val > 1440) {
    delayDraft.value = props.queue.info.AfterAccomplishDelay ?? 1
    return
  }
  const prev = props.queue.info.AfterAccomplishDelay ?? 1
  if (val === prev) return
  void props.updateInfo(
    { AfterAccomplishDelay: val },
    t('core.queue.afterDoneDelay'),
    `${prev} ${t('core.queue.afterDoneDelayUnit')}`,
    `${val} ${t('core.queue.afterDoneDelayUnit')}`
  )
}

async function onExtraScriptSave(key: string, value: boolean | string) {
  extraSaving.value = true
  try {
    const field = key.replace(/^Info\./, '') as keyof QueueConfig_Info
    await props.updateInfo({ [field]: value })
  } finally {
    extraSaving.value = false
  }
}
</script>

<template>
  <div class="rules-editor">
    <h2>{{ t('core.queue.configTitle') }}</h2>

    <div class="field">
      <h4>
        <span>{{ t('core.queue.flow.fieldName') }}</span>
      </h4>
      <a-input
        :value="queue.name"
        :maxlength="50"
        :placeholder="t('core.queue.namePlaceholder')"
        @press-enter="(e: KeyboardEvent) => (e.target as HTMLInputElement).blur()"
        @blur="(e: FocusEvent) => saveName(e.target as HTMLInputElement)"
      />
    </div>

    <div class="field">
      <h4>
        <span>{{ t('core.queue.scheduled') }}{{ zoneNote }}</span>
        <SettingToggleButton
          size="small"
          :model-value="Boolean(queue.info.TimeEnabled)"
          @change="
            value =>
              updateInfo(
                { TimeEnabled: value },
                t('core.queue.scheduled'),
                boolLabel(Boolean(queue.info.TimeEnabled)),
                boolLabel(value)
              )
          "
        />
      </h4>
      <template v-if="queue.info.TimeEnabled">
        <div v-for="ts in queue.times" :key="ts.id" class="clock-line">
          <a-checkbox
            :checked="ts.enabled"
            :aria-label="t('core.queue.time.colStatus')"
            @change="
              (e: any) =>
                updateTime(
                  ts,
                  { enabled: e.target.checked },
                  displayTime(ts.time),
                  boolLabel(ts.enabled),
                  boolLabel(e.target.checked)
                )
            "
          />
          <a-input
            class="clock"
            :status="clockErrorId === ts.id ? 'error' : undefined"
            :aria-label="t('core.queue.time.colTime')"
            :value="displayTime(ts.time)"
            :maxlength="5"
            @press-enter="(e: KeyboardEvent) => (e.target as HTMLInputElement).blur()"
            @blur="(e: FocusEvent) => saveClock(ts, e.target as HTMLInputElement)"
          />
          <div class="week-box">
            <QueueWeekdaysSelect
              :model-value="ts.days"
              @change="
                days =>
                  updateTime(
                    ts,
                    { days },
                    t('core.queue.time.colDays'),
                    formatWeekdaySummary(ts.days, t),
                    formatWeekdaySummary(days, t)
                  )
              "
            />
          </div>
          <a-button
            size="small"
            type="text"
            :aria-label="t('core.queue.time.deleteConfirm')"
            @click="deleteTime(ts.id)"
          >
            <CloseOutlined />
          </a-button>
          <div v-if="clockErrorId === ts.id" class="warning">
            {{ t('core.queue.flow.invalidClock') }}
          </div>
        </div>
        <button type="button" class="link" @click="addTime">
          <PlusOutlined /> {{ t('core.queue.time.add') }}
        </button>
      </template>
    </div>

    <div class="field">
      <h4>
        <span>{{ t('core.queue.triggers.cycleEnabled') }}</span>
        <SettingToggleButton
          size="small"
          :model-value="Boolean(queue.info.CycleEnabled)"
          @change="
            value =>
              updateInfo(
                { CycleEnabled: value },
                t('core.queue.triggers.cycleEnabled'),
                boolLabel(Boolean(queue.info.CycleEnabled)),
                boolLabel(value)
              )
          "
        />
      </h4>
      <div v-if="queue.info.CycleEnabled" class="cycle-controls">
        <a-input-number
          v-model:value="intervalDraft"
          :min="1"
          :max="10080"
          :precision="0"
          :addon-after="t('core.queue.cycle.minuteUnit')"
          @blur="saveInterval"
          @press-enter="saveInterval"
        />
        <div class="cycle-next-run">
          <span class="cycle-label">{{ t('core.queue.cycle.nextRun') }}</span>
          <a-date-picker
            show-time
            format="YYYY-MM-DD HH:mm"
            style="width: 100%"
            :value="nextRunOverride"
            :allow-clear="false"
            :placeholder="nextRunPlaceholder"
            :aria-label="t('core.queue.cycle.nextRun')"
            @change="(value: Dayjs | null) => saveNextRun(value)"
          />
          <small class="context">
            {{
              queue.cycle?.NextRunAtOverride
                ? t('core.queue.cycle.manualHint')
                : t('core.queue.cycle.autoHint')
            }}
          </small>
          <div class="cycle-actions">
            <a-button v-if="queue.cycle?.NextRunAtOverride" @click="saveNextRun(null)">
              {{ t('core.queue.cycle.followInterval') }}
            </a-button>
            <a-button :loading="resetBusy" @click="resetCycleTimer">
              {{ t('core.queue.triggers.reset') }}
            </a-button>
          </div>
        </div>
      </div>
    </div>

    <div class="field">
      <h4>
        <span>{{ t('core.queue.runOnStart') }}</span>
      </h4>
      <a-select
        :value="queue.info.StartUpMode ?? 'Never'"
        :options="startupOptions"
        @change="onStartupChange"
      />
    </div>

    <div class="field">
      <h4>
        <FieldLabelWithHint variant="form" :text="t('core.queue.afterDone')" />
      </h4>
      <a-select
        :value="queue.info.AfterAccomplish ?? PowerSignal.NO_ACTION"
        :options="afterOptions"
        @change="onAfterChange"
      />
      <a-input-number
        v-if="(queue.info.AfterAccomplish ?? PowerSignal.NO_ACTION) !== PowerSignal.NO_ACTION"
        v-model:value="delayDraft"
        :min="1"
        :max="1440"
        :precision="0"
        :addon-after="t('core.queue.afterDoneDelayUnit')"
        :aria-label="t('core.queue.afterDoneDelay')"
        @blur="saveDelay"
        @press-enter="saveDelay"
      />
    </div>

    <div class="field advanced-section">
      <button
        type="button"
        class="advanced-toggle"
        :aria-expanded="advancedOpen"
        @click="advancedOpen = !advancedOpen"
      >
        <DownOutlined v-if="advancedOpen" />
        <RightOutlined v-else />
        <span>{{ t('core.queue.flow.advancedSettings') }}</span>
        <span v-if="hasActiveExtraScript && !advancedOpen" class="advanced-badge">
          {{ t('core.queue.flow.enabled') }}
        </span>
      </button>
      <a-form v-if="advancedOpen" layout="vertical" class="queue-extra-form">
        <ExtraScriptSection
          :key="queue.id"
          v-model:form-data="extraScriptForm"
          :loading="extraSaving"
          scope="queue"
          @save="onExtraScriptSave"
        />
      </a-form>
    </div>

    <a-button
      v-if="!queue.items.length"
      block
      type="primary"
      class="first-task-btn"
      @click="onCreateFirstTask"
    >
      {{ t('core.queue.flow.addFirstScript') }}
    </a-button>
  </div>
</template>
