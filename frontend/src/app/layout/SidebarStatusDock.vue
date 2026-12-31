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
    </div>

    <template v-if="isRunning">
      <div class="dock-detail" :title="activeDetailText">
        <span class="dock-task-name">{{ activeProjection.taskName }}</span>
        <span v-if="activeProjection.accountName" class="dock-account">
          {{ activeProjection.accountName }}
        </span>
      </div>
      <div v-if="activeProjection.progress.total > 0" class="dock-progress">
        <div class="dock-progress-track">
          <div
            class="dock-progress-fill"
            :style="{ width: `${activeProjection.progress.percent}%` }"
          />
        </div>
        <span class="dock-progress-text">
          {{ activeProjection.progress.done }}/{{ activeProjection.progress.total }}
        </span>
      </div>
    </template>

    <div v-else-if="connectionDescriptor.badgeKey || extraSummary" class="dock-meta">
      <span
        v-if="connectionDescriptor.badgeKey"
        class="dock-ws"
        :class="`dock-ws--${connectionDescriptor.tone}`"
      >
        {{ t(connectionDescriptor.badgeKey) }}
      </span>
      <span v-if="extraSummary" class="dock-meta-item">
        {{ extraSummary }}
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
import {
  isLiveTaskDockActive,
  projectActiveTaskDock,
  resolveConnectionDescriptor,
} from './sidebarStatusDockModel'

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

const connectionDescriptor = computed(() => resolveConnectionDescriptor(wsState.value))

const activeTasks = computed(() =>
  [...tasks.value.values()].filter(task => task.phase !== 'completed')
)

const isRunning = computed(() =>
  isLiveTaskDockActive(wsState.value, activeTasks.value.length)
)

const statusClass = computed(() => ({
  'dock--running': isRunning.value,
  'dock--online': !isRunning.value && connectionDescriptor.value.tone === 'online',
  'dock--connecting': !isRunning.value && connectionDescriptor.value.tone === 'connecting',
  'dock--offline': !isRunning.value && connectionDescriptor.value.tone === 'offline',
}))

const statusLabel = computed(() => {
  if (isRunning.value) {
    const count = activeTasks.value.length
    return count > 1 ? `${t('core.comp.scheduler')} ×${count}` : t('core.comp.scheduler')
  }
  return t(connectionDescriptor.value.labelKey)
})

const activeProjection = computed(() =>
  projectActiveTaskDock(activeTasks.value, t('core.comp.scheduler'))
)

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

const extraSummary = computed(() => {
  if (connectionDescriptor.value.extraDetailKey) {
    return t(connectionDescriptor.value.extraDetailKey)
  }
  if (connectionDescriptor.value.tone !== 'online') {
    return ''
  }
  const { configs, online, total } = deviceStats.value
  if (total > 0) return `${t('core.games.title')} ${online}/${total}`
  if (configs > 0) return `${t('core.games.title')} · ${configs}`
  return ''
})

const activeDetailText = computed(() =>
  [activeProjection.value.taskName, activeProjection.value.accountName].filter(Boolean).join(' · ')
)

const compactTooltip = computed(() => {
  if (isRunning.value) {
    const { done, total } = activeProjection.value.progress
    return total > 0 ? `${activeDetailText.value} (${done}/${total})` : activeDetailText.value
  }
  const schedulerTitle = t('core.comp.scheduler')
  if (connectionDescriptor.value.tone === 'online') {
    const statusText = extraSummary.value || t('bootstrap.uiEnhance.wsConnected')
    return `${schedulerTitle} · ${statusText}`
  }
  if (connectionDescriptor.value.extraDetailKey) {
    return `${schedulerTitle} · ${t(connectionDescriptor.value.extraDetailKey)}`
  }
  return `${schedulerTitle} · ${statusLabel.value}`
})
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
  align-items: flex-start;
  min-width: 0;
}

.dock-status {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  min-width: 0;
  width: 100%;
}

.dock-dot {
  width: 7px;
  height: 7px;
  margin-top: 5px;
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

.dock--connecting .dock-dot {
  background: var(--ant-color-warning);
}

.dock--offline .dock-dot {
  background: var(--ant-color-text-quaternary);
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
  flex: 1;
  min-width: 0;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.38;
  color: var(--ant-color-text);
  white-space: normal;
  overflow-wrap: break-word;
}

.dock-ws {
  font-size: 10px;
  font-weight: 600;
  line-height: 1.25;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--app-surface-panel);
  color: var(--ant-color-text-secondary);
  flex-shrink: 0;
  white-space: nowrap;
}

.dock-ws--online {
  background: var(--app-success-bg);
  color: var(--app-success-text);
}

.dock-ws--connecting {
  background: var(--app-warning-bg);
  color: var(--app-warning-text);
}

.dock-ws--offline {
  background: var(--app-surface-panel);
  color: var(--ant-color-text-secondary);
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
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  min-width: 0;
  font-size: 11px;
  line-height: 1.4;
  color: var(--ant-color-text-secondary);
}

.dock-meta-item {
  min-width: 0;
  white-space: normal;
  overflow-wrap: break-word;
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

.dock-compact .dock-dot {
  margin-top: 0;
}

.dock-compact:hover {
  border-color: var(--app-primary-border);
}
</style>
