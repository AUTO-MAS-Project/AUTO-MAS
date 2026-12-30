<template>
  <a-tooltip
    v-if="compact"
    :title="compactTooltip"
    placement="right"
  >
    <button
      type="button"
      class="dock-compact"
      :class="statusClass"
      :aria-label="compactTooltip"
      @click="emit('navigate', '/scheduler')"
    >
      <span class="dock-dot" :class="{ 'dock-dot--pulse': isRunning }" />
    </button>
  </a-tooltip>

  <button
    v-else
    type="button"
    class="sidebar-dock"
    :class="statusClass"
    @click="emit('navigate', '/scheduler')"
  >
    <div class="dock-header">
      <span class="dock-status">
        <span class="dock-dot" :class="{ 'dock-dot--pulse': isRunning }" />
        <span class="dock-label">{{ statusLabel }}</span>
      </span>
      <span class="dock-ws" :class="{ 'dock-ws--online': wsOnline }">
        {{ wsOnline ? 'WS' : 'OFF' }}
      </span>
    </div>

    <template v-if="isRunning">
      <div class="dock-detail" :title="activeDetailText">
        <span class="dock-task-name">{{ activeTaskName }}</span>
        <span v-if="activeAccountName" class="dock-account">{{ activeAccountName }}</span>
      </div>
      <div v-if="accountProgress.total > 0" class="dock-progress">
        <div class="dock-progress-track">
          <div class="dock-progress-fill" :style="{ width: `${accountProgress.percent}%` }" />
        </div>
        <span class="dock-progress-text">
          {{ accountProgress.done }}/{{ accountProgress.total }}
        </span>
      </div>
    </template>

    <div v-else class="dock-meta">
      <span class="dock-meta-item">
        {{ deviceSummary }}
      </span>
    </div>
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { connectionState } from '@/core/websocket/connection'
import { useTaskRuntimeState } from '@/core/tasks/useTaskRuntimeState'
import { useGamesApi } from '@/core/games/useGamesApi'
import { gameDevices } from '@/core/games/games'

defineProps<{
  compact?: boolean
}>()

const emit = defineEmits<{
  navigate: [path: string]
}>()

const { t } = useI18n()
const wsState = connectionState()
const { tasks } = useTaskRuntimeState()
const gamesApi = useGamesApi()

const wsOnline = computed(() => wsState.value === 'open')

const activeTasks = computed(() =>
  [...tasks.value.values()].filter(task => task.phase !== 'completed')
)

const isRunning = computed(() => activeTasks.value.length > 0)

const statusClass = computed(() => ({
  'dock--running': isRunning.value,
  'dock--online': !isRunning.value && wsOnline.value,
  'dock--offline': !isRunning.value && !wsOnline.value,
}))

const statusLabel = computed(() => {
  if (isRunning.value) {
    const count = activeTasks.value.length
    return count > 1 ? `${t('core.comp.scheduler')} ×${count}` : t('core.comp.scheduler')
  }
  return wsOnline.value ? t('core.comp.scheduler') : t('bootstrap.i18n.unavailable')
})

const DONE_STATUSES = new Set(['完成', '已完成', '跳过', '失败', '错误', '异常'])
const ACTIVE_STATUSES = new Set(['运行', '运行中'])

const primaryTask = computed(() => activeTasks.value[0] ?? null)

const activeTaskName = computed(() => {
  const task = primaryTask.value
  if (!task) return ''
  const runningScript = task.taskInfo.find(info => ACTIVE_STATUSES.has(info.status))
  return (
    runningScript?.name || task.taskName || task.scripts[0]?.scriptType || t('core.comp.scheduler')
  )
})

const activeAccountName = computed(() => {
  const task = primaryTask.value
  if (!task) return ''
  for (const info of task.taskInfo) {
    const runningUser = info.userList?.find(user => ACTIVE_STATUSES.has(user.status))
    if (runningUser?.name) return runningUser.name
  }
  const firstUser = task.taskInfo[0]?.userList?.[0]?.name
  return firstUser ?? ''
})

const accountProgress = computed(() => {
  let done = 0
  let total = 0
  for (const task of activeTasks.value) {
    for (const info of task.taskInfo) {
      const users = info.userList ?? []
      if (users.length > 0) {
        total += users.length
        done += users.filter(user => DONE_STATUSES.has(user.status)).length
      } else {
        total += 1
        if (DONE_STATUSES.has(info.status)) done += 1
      }
    }
  }
  const percent = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  return { done, total, percent }
})

const deviceStats = computed(() => {
  const rows = gamesApi.rows.value
  let online = 0
  let total = 0
  for (const row of rows) {
    const devices = gameDevices(row)
    total += devices.length
    online += devices.filter(device => device.document.info?.status === 0).length
  }
  return { configs: rows.length, online, total }
})

const deviceSummary = computed(() => {
  const { configs, online, total } = deviceStats.value
  if (total > 0) return `${t('core.games.title')} ${online}/${total}`
  if (configs > 0) return `${t('core.games.title')} · ${configs}`
  return wsOnline.value ? 'OK' : 'OFFLINE'
})

const activeDetailText = computed(() =>
  [activeTaskName.value, activeAccountName.value].filter(Boolean).join(' · ')
)

const compactTooltip = computed(() =>
  isRunning.value
    ? `${activeDetailText.value} (${accountProgress.value.done}/${accountProgress.value.total})`
    : `${statusLabel.value} · ${deviceSummary.value}`
)
</script>

<style scoped>
.sidebar-dock {
  width: 100%;
  margin-top: 8px;
  padding: 9px 10px;
  border-radius: 10px;
  border: 1px solid var(--app-border);
  background: var(--app-surface-elevated);
  text-align: left;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 6px;
  transition:
    border-color var(--app-dur-fast) var(--app-ease),
    background-color var(--app-dur-fast) var(--app-ease);
}

.sidebar-dock:hover {
  border-color: var(--app-primary-border);
  background: var(--app-bg-hover);
}

.sidebar-dock.dock--running {
  border-color: var(--app-primary-border);
  background: var(--app-primary-soft);
}

.dock-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.dock-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.dock-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--ant-color-text-quaternary);
}

.dock--online .dock-dot {
  background: var(--ant-color-success);
}

.dock--running .dock-dot {
  background: var(--ant-color-primary);
  box-shadow: 0 0 0 3px var(--app-primary-soft);
}

.dock--offline .dock-dot {
  background: var(--ant-color-warning);
}

@media (prefers-reduced-motion: no-preference) {
  html:not([data-app-motion='off']) .dock-dot--pulse {
    animation: dock-pulse 1.8s ease-in-out infinite;
  }
}

@keyframes dock-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.55;
    transform: scale(0.85);
  }
}

.dock-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ant-color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dock-ws {
  font-family: var(--app-font-mono);
  font-size: 10px;
  font-weight: 600;
  line-height: 1;
  padding: 2px 5px;
  border-radius: 4px;
  background: var(--app-warning-bg);
  color: var(--app-warning-text);
  flex-shrink: 0;
}

.dock-ws--online {
  background: var(--app-success-bg);
  color: var(--app-success-text);
}

.dock-detail {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.dock-task-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--ant-color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dock-account {
  font-size: 11px;
  color: var(--ant-color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dock-progress {
  display: flex;
  align-items: center;
  gap: 6px;
}

.dock-progress-track {
  flex: 1;
  height: 4px;
  border-radius: 999px;
  background: var(--app-border);
  overflow: hidden;
}

.dock-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--ant-color-primary);
  transition: width 240ms var(--app-ease);
}

.dock-progress-text {
  font-family: var(--app-font-mono);
  font-size: 10.5px;
  font-weight: 600;
  color: var(--app-primary-text);
  flex-shrink: 0;
}

.dock-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--ant-color-text-secondary);
}

.dock-meta-item {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dock-compact {
  width: 38px;
  height: 36px;
  margin: 8px auto 0;
  border-radius: 9px;
  border: 1px solid var(--app-border);
  background: var(--app-surface-elevated);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.dock-compact:hover {
  border-color: var(--app-primary-border);
}
</style>
