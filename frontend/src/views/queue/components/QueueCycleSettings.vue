<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { message } from 'ant-design-vue'
import type { Dayjs } from 'dayjs'
import type { ComponentHint, QueueConfig_Cycle, QueueUpdateIn } from '@/api'
import { SectionCard } from '@/components/ui'
import { triggerBusy, waitForBackgroundTask } from '@/services/backgroundTasks'
import { useSaveQueue } from '@/composables/useSaveQueue'
import { queueApi } from '@/composables/useQueueApi'
import { displayUtcOffset } from '@/utils/hostTime'
import { parseConfigTime, serializeConfigTime } from '@/utils/configDateTime'
import { nextRunAfter } from '../cycleNextRun'

const props = defineProps<{
  queueId: string
  cycle?: QueueConfig_Cycle | null
  hints?: ComponentHint[]
}>()
const emit = defineEmits<{ refresh: [] }>()
const { t } = useI18n()
const interval = ref<number | null>(480)
type IntervalAnchor = NonNullable<QueueConfig_Cycle['IntervalAnchor']>
const anchor = ref<IntervalAnchor>('start')
const anchors = computed(() => [
  { value: 'start', label: t('core.queue.cycle.anchorStart') },
  { value: 'finish', label: t('core.queue.cycle.anchorFinish') },
])
const { isSaving: saving, enqueue: enqueueSave } = useSaveQueue()
const resetting = computed(() =>
  triggerBusy(props.hints?.find(item => item.field === 'ResetTimer'))
)

watch(
  () => props.cycle,
  () => {
    interval.value = props.cycle?.IntervalMinutes ?? 480
    anchor.value = props.cycle?.IntervalAnchor ?? 'start'
  },
  { immediate: true }
)

// 选择器只承载手动值；没有手动值时留空，推算时间放在占位提示里，
// 避免用户打开后原样确认就把自动时间固化成手动值。
const nextRunOverride = computed(() =>
  parseConfigTime(props.cycle?.NextRunAtOverride ?? '', displayUtcOffset())
)
const nextRunAuto = computed(() =>
  parseConfigTime(props.cycle?.NextRunAt ?? '', displayUtcOffset())
)
// 从跑完算起的，下次也是后端写在这里的，不是用户指定的
const nextRunManual = computed(() => !!nextRunOverride.value && anchor.value !== 'finish')
const nextRunHint = computed(() => {
  if (anchor.value === 'finish') return t('core.queue.cycle.finishHint')
  return t(nextRunManual.value ? 'core.queue.cycle.manualHint' : 'core.queue.cycle.autoHint')
})
const nextRunPlaceholder = computed(
  () => nextRunAuto.value?.format('YYYY-MM-DD HH:mm') ?? t('core.queue.cycle.nextRun')
)

function save(data: NonNullable<QueueUpdateIn['data']['Cycle']>) {
  if (data.ResetTimer && resetting.value) return Promise.resolve()
  const key = data.ResetTimer
    ? undefined
    : data.IntervalAnchor
      ? 'Cycle.IntervalAnchor'
      : data.IntervalMinutes
        ? 'Cycle.IntervalMinutes'
        : 'Cycle.NextRunAtOverride'
  return enqueueSave(async () => {
    try {
      const response = await queueApi.updateQueue({
        queueId: props.queueId,
        data: { Cycle: data },
      })
      if (response.code !== 200) throw new Error(response.message)
      if (data.ResetTimer) {
        const result = await waitForBackgroundTask(response.triggerTasks?.['Cycle.ResetTimer'])
        if (!result) throw new Error(t('core.plugins.outcomeUnknown'))
        if (result.state !== 'succeeded')
          throw new Error(result.message || t('core.plugins.actionFailed'))
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error))
    } finally {
      emit('refresh')
    }
  }, key)
}

function saveInterval() {
  if (
    interval.value === null ||
    !Number.isInteger(interval.value) ||
    interval.value < 1 ||
    interval.value > 10080
  ) {
    interval.value = props.cycle?.IntervalMinutes ?? 480
    return
  }
  if (interval.value === props.cycle?.IntervalMinutes) return
  const change = { IntervalMinutes: interval.value }
  void save({ ...change, ...nextRunAfter(props.cycle, change) })
}

function saveAnchor() {
  const change = { IntervalAnchor: anchor.value }
  void save({ ...change, ...nextRunAfter(props.cycle, change) })
}

function saveNextRun(value: Dayjs | null) {
  // 没有手动值时的清空动作（打开选择器未选即确认）不是用户意图，不写配置。
  if (!value && !props.cycle?.NextRunAtOverride) return
  // 清空表示回到「上次运行 + 间隔」的自动推算。
  const override = value
    ? serializeConfigTime(value, props.cycle?.NextRunAtOverride ?? '', displayUtcOffset())
    : null
  void save({ NextRunAtOverride: override })
}
</script>

<template>
  <SectionCard
    variant="plain"
    :title="t('core.queue.triggers.cycleSettings')"
    class="queue-cycle-settings"
  >
    <a-form layout="vertical" :disabled="saving">
      <a-row :gutter="[24, 16]">
        <a-col :xs="24" :sm="12" :xl="6">
          <a-form-item :label="t('core.queue.triggers.interval')">
            <a-input-number
              v-model:value="interval"
              size="large"
              :min="1"
              :max="10080"
              :precision="0"
              :addon-after="t('core.queue.cycle.minuteUnit')"
              style="width: 100%"
              @blur="saveInterval"
              @press-enter="saveInterval"
            />
          </a-form-item>
        </a-col>
        <a-col :xs="24" :sm="12" :xl="6">
          <a-form-item :label="t('core.queue.cycle.anchor')">
            <a-select
              v-model:value="anchor"
              size="large"
              :options="anchors"
              :aria-label="t('core.queue.cycle.anchor')"
              @change="saveAnchor"
            />
          </a-form-item>
        </a-col>
        <a-col :xs="24" :xl="6">
          <a-form-item :label="t('core.queue.cycle.nextRun')" :extra="nextRunHint">
            <a-date-picker
              size="large"
              show-time
              format="YYYY-MM-DD HH:mm"
              style="width: 100%"
              :value="nextRunOverride"
              :allow-clear="false"
              :placeholder="nextRunPlaceholder"
              :aria-label="t('core.queue.cycle.nextRun')"
              :disabled="saving"
              @change="(value: Dayjs | null) => saveNextRun(value)"
            />
            <div class="cycle-next-run-actions">
              <a-button
                v-if="nextRunManual"
                size="large"
                :disabled="saving"
                @click="saveNextRun(null)"
                >{{ t('core.queue.cycle.followInterval') }}</a-button
              >
              <a-button
                size="large"
                :loading="saving || resetting"
                @click="save({ ResetTimer: true })"
                >{{ t('core.queue.triggers.reset') }}</a-button
              >
            </div>
          </a-form-item>
        </a-col>
      </a-row>
    </a-form>
  </SectionCard>
</template>

<style scoped>
.queue-cycle-settings :deep(.ant-form-item-label > label) {
  font-weight: 600;
}

.queue-cycle-settings :deep(.ant-form-item) {
  margin-bottom: 0;
}
.cycle-next-run-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}

.cycle-next-run-actions > .ant-btn {
  flex: 1;
}
</style>
