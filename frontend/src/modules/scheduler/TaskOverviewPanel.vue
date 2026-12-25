<template>
  <div class="scheduler-panel overview-panel app-page-section">
    <div class="scheduler-panel-header">
      <h3>{{ t('core.scheduler.overview.title') }}</h3>
      <!--      <a-badge :count="totalTaskCount" :overflow-count="99" />-->
    </div>
    <div v-if="current" class="current-details">
      <span>{{ t('core.scheduler.session.currentScript') }}: {{ current.name }}</span>
      <span v-if="current.currentUserName"
        >{{ t('core.scheduler.session.currentUser') }}: {{ current.currentUserName }}</span
      >
      <span v-if="current.session">
        {{ t('core.scheduler.session.label') }}:
        <TaskSessionTag :session="current.session" />
      </span>
      <span>{{ t('core.scheduler.session.status') }}: {{ statusLabel(current.status) }}</span>
    </div>
    <div class="overview-content">
      <TaskTree :task-data="taskData" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import TaskTree from '@/platform/tasks/TaskTree.vue'
import TaskSessionTag from '@/platform/tasks/TaskSessionTag.vue'
import { useStatusLabel } from '@/platform/i18n/status'
import type { WSTaskScriptInfoData } from '@/platform/websocket/types'

const props = defineProps<{ taskInfo: WSTaskScriptInfoData[]; running?: boolean }>()
const { t } = useI18n()
const statusLabel = useStatusLabel()
const current = computed(() =>
  props.running ? props.taskInfo.find(row => row.current) : undefined
)
const taskData = computed(() =>
  props.taskInfo.map(script => ({
    ...script,
    name: script.name || t('core.scheduler.overview.unknownScript'),
    user_list: script.userList,
  }))
)
</script>

<style scoped src="@/shared/styles/schedulerPanel.css"></style>

<style scoped>
.current-details {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  padding: 8px var(--app-page-content-padding);
  border-bottom: 1px solid var(--ant-color-border-secondary);
  overflow-wrap: anywhere;
}

.overview-content {
  flex: 1;
  overflow-y: auto;
  padding: var(--app-page-content-padding);
}

/* 滚动条样式 - 浅色 */
.overview-content::-webkit-scrollbar {
  width: 8px;
}

.overview-content::-webkit-scrollbar-track {
  background: transparent;
}

.overview-content::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.15);
  border-radius: 4px;
}

.overview-content::-webkit-scrollbar-thumb:hover {
  background: rgba(0, 0, 0, 0.25);
}

.empty-state-mini {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
}
</style>

<style>
/* 深色模式滚动条 - 需要全局样式 */
.dark .overview-content::-webkit-scrollbar-thumb {
  background: rgba(255, 255, 255, 0.15) !important;
}

.dark .overview-content::-webkit-scrollbar-thumb:hover {
  background: rgba(255, 255, 255, 0.25) !important;
}
</style>
