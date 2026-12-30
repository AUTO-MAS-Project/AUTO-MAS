<script setup lang="ts">
import QueueWeekdaysSelect from './QueueWeekdaysSelect.vue'
import SettingToggleButton from '@/core/ui/SettingToggleButton.vue'
import { useI18n } from 'vue-i18n'
import type { Dayjs } from 'dayjs'
import QueueDeleteButton from './QueueDeleteButton.vue'

defineProps<{
  record: { enabled: boolean; days: string[]; timeValue?: Dayjs | null }
  disabled: boolean
}>()
const emit = defineEmits<{
  enabled: [value: boolean]
  days: [value: string[]]
  time: [value: Dayjs | string | null]
  remove: []
}>()
const { t } = useI18n()
</script>

<template>
  <div class="row-cell status-cell">
    <SettingToggleButton
      :model-value="record.enabled"
      :disabled="disabled"
      size="small"
      @change="value => emit('enabled', value)"
    />
  </div>
  <div class="row-cell days-cell">
    <QueueWeekdaysSelect
      :model-value="record.days"
      :disabled="disabled"
      @change="value => emit('days', value)"
    />
  </div>
  <div class="row-cell time-cell">
    <a-time-picker
      :value="record.timeValue"
      format="HH:mm"
      :placeholder="t('core.queue.time.selectTime')"
      size="small"
      :disabled="disabled"
      @change="(value: Dayjs | string | null) => emit('time', value)"
    />
  </div>
  <div class="row-cell actions-cell">
    <a-space>
      <QueueDeleteButton
        :title="t('core.queue.time.deleteConfirm')"
        :disabled="disabled"
        :confirm="() => emit('remove')"
      />
    </a-space>
  </div>
</template>

<style scoped>
.row-cell {
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  border-right: 1px solid var(--app-border, var(--ant-color-border));
  min-width: 0;
  padding: 10px 8px;
}
.status-cell {
  padding-block: 8px;
  width: 84px;
  min-width: 84px;
  max-width: 84px;
}
.days-cell {
  flex: 1 1 120px;
  min-width: 120px;
  overflow: hidden;
}
.time-cell {
  width: 96px;
  min-width: 96px;
  max-width: 112px;
}
.actions-cell {
  width: 78px;
  min-width: 78px;
  max-width: 78px;
  padding: 10px 6px;
  flex-shrink: 0;
  border-right: none;
}

@media (max-width: 768px) {
  .row-cell {
    width: 100%;
    min-width: auto;
    max-width: none;
    border-right: none;
    border-bottom: 1px solid var(--ant-color-border);
  }
  .actions-cell {
    border-bottom: none;
  }
}
</style>
