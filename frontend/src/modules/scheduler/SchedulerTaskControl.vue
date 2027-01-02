<template>
  <div class="task-control" :class="isRunning ? 'app-page-section' : 'draft-bar'">
    <div class="control-card">
      <div class="control-row">
        <div v-if="!isRunning" class="queue-scope-pair">
          <a-select
            :value="selectedTaskId"
            :placeholder="t('core.scheduler.control.taskPlaceholder')"
            :title="selectedTarget?.label"
            class="target-select"
            :dropdown-match-select-width="false"
            :loading="taskOptionsLoading"
            :options="taskOptions"
            :disabled="disabled || starting"
            size="large"
            @change="onTargetChange"
            @dropdown-visible-change="onDropdown"
          />
          <SchedulerRunScope
            :key="selectedTaskId ?? undefined"
            :has-target="!!selectedTarget"
            :model-value="scope"
            :loading="scopeLoading"
            :error="scopeError"
            :disabled="disabled || starting"
            @update:model-value="value => emit('update:scope', value)"
            @refresh="emit('refresh-scope')"
          />
        </div>
        <div v-else class="running-info">
          <span class="info-item">
            <span class="label">{{ t('core.scheduler.control.taskLabel') }}</span>
            <span class="value">{{ runningTaskLabel }}</span>
          </span>
          <span class="divider">|</span>
          <span class="info-item">
            <span class="label">{{ t('core.scheduler.control.modeLabel') }}</span>
            <span class="value">{{ runningModeLabel }}</span>
          </span>
        </div>
        <a-button
          class="run-action"
          :type="isRunning ? 'default' : 'primary'"
          :danger="isRunning"
          :loading="starting"
          :disabled="!isRunning && startDisabled"
          size="large"
          @click="isRunning ? emit('stop') : emit('start')"
        >
          <template #icon><StopOutlined v-if="isRunning" /><PlayCircleOutlined v-else /></template>
          {{ isRunning ? t('core.scheduler.control.stop') : t('core.scheduler.control.start') }}
        </a-button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { PlayCircleOutlined, StopOutlined } from '@ant-design/icons-vue'
import { scopeRequest, type TaskScopeDraft } from '@/core/tasks/taskSelection'
import type { TaskTarget } from '@/core/tasks/useTaskOptions'
import type { SchedulerStatus } from '@/modules/scheduler/schedulerConstants'
import SchedulerRunScope from './SchedulerRunScope.vue'

const props = defineProps<{
  selectedTaskId: string | null
  taskOptions: TaskTarget[]
  taskOptionsLoading: boolean
  status: SchedulerStatus
  scope?: TaskScopeDraft
  scopeLoading?: boolean
  scopeError?: string
  disabled?: boolean
  starting?: boolean
  runningTaskLabel?: string
  runningModeLabel?: string
}>()
const emit = defineEmits<{
  'task-changed': [value: string | null]
  'update:scope': [value: TaskScopeDraft]
  'refresh-scope': []
  'refresh-tasks': []
  start: []
  stop: []
}>()
const { t } = useI18n()
const selectedTarget = computed(() =>
  props.taskOptions.find(option => option.value === props.selectedTaskId)
)
const onTargetChange = (value: unknown) =>
  emit('task-changed', typeof value === 'string' ? value : null)
const onDropdown = (visible: boolean) => {
  if (visible) emit('refresh-tasks')
}
const isRunning = computed(() => props.status === '运行')
const startDisabled = computed(() => {
  if (
    props.disabled ||
    props.starting ||
    props.taskOptionsLoading ||
    props.scopeLoading ||
    props.scopeError ||
    !props.scope ||
    !selectedTarget.value
  )
    return true
  try {
    scopeRequest(props.scope)
    return false
  } catch {
    return true
  }
})
</script>

<style scoped>
.task-control {
  margin-bottom: var(--app-page-content-gap);
  overflow: hidden;
}

.control-card {
  padding: var(--app-page-content-padding);
}

.control-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
}

.run-action {
  margin-inline-start: auto;
}
.draft-bar {
  flex-shrink: 0;
  overflow: visible;
}
.draft-bar .control-card {
  /* 为 Select / Button 的 focus outline（含 1px 偏移及缩放取整）留出裁切余量。 */
  padding: 4px;
}
.draft-bar .control-row {
  gap: 8px;
}
.queue-scope-pair {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  max-width: 100%;
}
.target-select {
  width: 200px;
}

/* 响应式 - 移动端适配 */
@media (max-width: 768px) {
  .app-page-section .control-row {
    flex-direction: column;
    align-items: stretch;
  }

  .app-page-section .run-action {
    align-self: flex-start;
    margin-inline-start: 0;
  }
}

.running-info {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 0 8px;
}

.info-item {
  display: flex;
  align-items: center;
  font-size: 16px;
}

.info-item .label {
  color: var(--ant-color-text-secondary);
  margin-right: 4px;
}

.info-item .value {
  color: var(--ant-color-text);
  font-weight: 500;
}

.divider {
  color: var(--ant-color-border);
}
</style>
