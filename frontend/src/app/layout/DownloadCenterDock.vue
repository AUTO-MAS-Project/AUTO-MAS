<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowRightOutlined,
  CloseOutlined,
  CloudDownloadOutlined,
  RocketOutlined,
  StopOutlined,
} from '@ant-design/icons-vue'
import { StatusChip } from '@/shared/ui'
import {
  formatBytes,
  formatSpeed,
  taskProgressPercent,
  useDownloadCenterStore,
} from '@/core/download/useDownloadCenter'
import type { DownloadTaskSnapshot } from '@/core/download/downloadCenterApi'

defineOptions({ name: 'DownloadCenterDock' })

const STORAGE_KEY = 'auto-mas:download-dock-pos'
const FAB_ESTIMATED_WIDTH = 176
const FAB_ESTIMATED_HEIGHT = 44
const EDGE_MARGIN = 16
const TOP_SAFE_MARGIN = 48

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const store = useDownloadCenterStore()

const fabRef = ref<HTMLElement | null>(null)
const dragging = ref(false)
const pos = ref<{ x: number; y: number } | null>(null)

let dragStartPointerX = 0
let dragStartPointerY = 0
let dragStartPosX = 0
let dragStartPosY = 0
let didMoveDuringDrag = false

function clampPosition(x: number, y: number): { x: number; y: number } {
  if (typeof window === 'undefined') return { x, y }
  const rect = fabRef.value?.getBoundingClientRect()
  const width = rect?.width || FAB_ESTIMATED_WIDTH
  const height = rect?.height || FAB_ESTIMATED_HEIGHT
  const maxX = Math.max(EDGE_MARGIN, window.innerWidth - width - EDGE_MARGIN)
  const maxY = Math.max(TOP_SAFE_MARGIN, window.innerHeight - height - EDGE_MARGIN)
  return {
    x: Math.min(maxX, Math.max(EDGE_MARGIN, x)),
    y: Math.min(maxY, Math.max(TOP_SAFE_MARGIN, y)),
  }
}

function defaultPosition(): { x: number; y: number } {
  if (typeof window === 'undefined') return { x: 24, y: 24 }
  return clampPosition(
    window.innerWidth - FAB_ESTIMATED_WIDTH - 24,
    window.innerHeight - FAB_ESTIMATED_HEIGHT - 24
  )
}

function loadSavedPosition(): { x: number; y: number } {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw) {
      const parsed = JSON.parse(raw) as { x?: unknown; y?: unknown }
      if (typeof parsed.x === 'number' && typeof parsed.y === 'number') {
        return clampPosition(parsed.x, parsed.y)
      }
    }
  } catch {
    // 忽略本地存储读取异常，使用默认右下角坐标
  }
  return defaultPosition()
}

function savePosition(next: { x: number; y: number }): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
  } catch {
    // 忽略存储配额异常
  }
}

function handleResize(): void {
  if (pos.value) {
    pos.value = clampPosition(pos.value.x, pos.value.y)
  }
}

onMounted(() => {
  pos.value = loadSavedPosition()
  store.start()
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', handleResize)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', handleResize)
    window.removeEventListener('pointermove', onPointerMove)
    window.removeEventListener('pointerup', onPointerUp)
  }
  store.stop()
})

// 平时默认隐藏；仅当存在活跃下载任务且当前不在完整下载管理页时自动浮现。
const visible = computed(() => store.activeCount > 0 && route.path !== '/downloads')

const rootStyle = computed(() => {
  if (!pos.value) {
    return { right: '24px', bottom: '24px' }
  }
  return {
    left: `${pos.value.x}px`,
    top: `${pos.value.y}px`,
  }
})

// 按当前胶囊所在象限自动决定气泡展开方向，避免溢出窗口
const openUpward = computed(() => {
  if (typeof window === 'undefined' || !pos.value) return true
  return pos.value.y > window.innerHeight * 0.45
})

const alignRight = computed(() => {
  if (typeof window === 'undefined' || !pos.value) return true
  return pos.value.x > window.innerWidth * 0.5
})

function onPointerDown(event: PointerEvent): void {
  if (event.button !== 0) return
  const current = pos.value ?? defaultPosition()
  pos.value = current
  dragging.value = true
  didMoveDuringDrag = false
  dragStartPointerX = event.clientX
  dragStartPointerY = event.clientY
  dragStartPosX = current.x
  dragStartPosY = current.y
  if (typeof window !== 'undefined') {
    window.addEventListener('pointermove', onPointerMove)
    window.addEventListener('pointerup', onPointerUp)
  }
}

function onPointerMove(event: PointerEvent): void {
  if (!dragging.value) return
  const dx = event.clientX - dragStartPointerX
  const dy = event.clientY - dragStartPointerY
  if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
    didMoveDuringDrag = true
  }
  if (didMoveDuringDrag) {
    pos.value = clampPosition(dragStartPosX + dx, dragStartPosY + dy)
  }
}

function onPointerUp(): void {
  if (!dragging.value) return
  dragging.value = false
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointermove', onPointerMove)
    window.removeEventListener('pointerup', onPointerUp)
  }
  if (didMoveDuringDrag && pos.value) {
    savePosition(pos.value)
  }
}

function handleFabClick(): void {
  if (didMoveDuringDrag) {
    didMoveDuringDrag = false
    return
  }
  store.toggleOpen()
}

function openFullDownloadsPage(): void {
  store.setOpen(false)
  void router.push('/downloads')
}

const ringRadius = 12
const ringCircumference = 2 * Math.PI * ringRadius
const ringOffset = computed(() => ringCircumference * (1 - store.aggregatePercent / 100))

function taskKey(task: DownloadTaskSnapshot): string {
  return `${task.key || task.url}::${task.generation || task.identity || '0'}`
}

function modeLabel(mode: string): string {
  switch (mode) {
    case 'ota_delta':
      return t('core.downloadCenter.mode.otaDelta')
    case 'range_zip':
      return t('core.downloadCenter.mode.rangeZip')
    case 'cache_hit':
      return t('core.downloadCenter.mode.cacheHit')
    default:
      return t('core.downloadCenter.mode.full')
  }
}
</script>

<template>
  <div
    v-if="visible"
    class="download-dock-root"
    :class="{ 'is-dragging': dragging }"
    :style="rootStyle"
    role="region"
    :aria-label="t('core.downloadCenter.dockStatusTitle')"
  >
    <!-- 极简实时下载状态气泡 -->
    <Transition name="dock-panel">
      <section
        v-if="store.isOpen"
        class="dock-panel"
        :class="{
          'is-up': openUpward,
          'is-down': !openUpward,
          'is-align-right': alignRight,
          'is-align-left': !alignRight,
        }"
        data-testid="download-center-panel"
      >
        <header class="dock-panel-header">
          <div class="dock-panel-title-group">
            <CloudDownloadOutlined class="dock-panel-title-icon" />
            <span class="dock-panel-title">{{ t('core.downloadCenter.dockStatusTitle') }}</span>
            <StatusChip tone="processing" dot>
              {{ t('core.downloadCenter.activeBadge', { count: store.activeCount }) }}
            </StatusChip>
            <span v-if="store.totalSpeed > 0" class="dock-header-speed">
              {{ formatSpeed(store.totalSpeed) }}
            </span>
          </div>
          <a-button
            size="small"
            type="text"
            :aria-label="t('core.downloadCenter.close')"
            @click="store.setOpen(false)"
          >
            <template #icon><CloseOutlined /></template>
          </a-button>
        </header>

        <div class="dock-body">
          <div class="dock-task-list">
            <article
              v-for="task in store.activeTasks"
              :key="taskKey(task)"
              class="dock-task-card"
            >
              <div class="dock-task-top">
                <div class="dock-task-name-wrap">
                  <span class="dock-task-name" :title="task.display_name || task.key || task.url">
                    {{ task.display_name || task.key || task.url }}
                  </span>
                  <div class="dock-task-chips">
                    <StatusChip tone="processing" :dot="false">
                      {{ modeLabel(task.mode) }}
                    </StatusChip>
                    <StatusChip
                      v-if="task.priority === 'prefetch' && task.rate_limit_kbps > 0"
                      tone="warning"
                      :dot="false"
                    >
                      {{
                        t('core.downloadCenter.prefetchLimited', {
                          rate: formatBytes(task.rate_limit_kbps * 1024),
                        })
                      }}
                    </StatusChip>
                    <StatusChip v-if="task.active_mirror" tone="neutral" :dot="false">
                      {{ task.active_mirror }}
                    </StatusChip>
                  </div>
                </div>

                <div class="dock-task-actions">
                  <a-tooltip
                    v-if="task.priority === 'prefetch'"
                    :title="t('core.downloadCenter.promoteTooltip')"
                  >
                    <a-button
                      size="small"
                      type="primary"
                      ghost
                      @click="void store.promoteTask(task)"
                    >
                      <template #icon><RocketOutlined /></template>
                    </a-button>
                  </a-tooltip>
                  <a-tooltip
                    v-if="task.state !== 'cancelling'"
                    :title="t('core.downloadCenter.cancel')"
                  >
                    <a-button
                      size="small"
                      danger
                      type="text"
                      @click="void store.cancelTask(task)"
                    >
                      <template #icon><StopOutlined /></template>
                    </a-button>
                  </a-tooltip>
                </div>
              </div>

              <a-progress
                :percent="taskProgressPercent(task)"
                status="active"
                :show-info="false"
                size="small"
                class="dock-task-progress"
              />

              <div class="dock-task-meta">
                <span>
                  {{ formatBytes(task.downloaded) }}
                  <template v-if="task.total > 0"> / {{ formatBytes(task.total) }}</template>
                  <template v-if="task.total > 0"> ({{ taskProgressPercent(task) }}%)</template>
                </span>
                <span v-if="task.speed > 0" class="dock-speed-text">
                  {{ formatSpeed(task.speed) }}
                </span>
              </div>
            </article>
          </div>
        </div>

        <footer class="dock-panel-footer">
          <button type="button" class="dock-panel-link" @click="openFullDownloadsPage">
            <span>{{ t('core.downloadCenter.openFullCenter') }}</span>
            <ArrowRightOutlined />
          </button>
        </footer>
      </section>
    </Transition>

    <!-- 可自由拖拽的极简悬浮胶囊（仅在有活跃下载任务时显示） -->
    <button
      ref="fabRef"
      type="button"
      class="dock-fab"
      :class="{ 'is-open': store.isOpen, 'is-dragging': dragging }"
      data-testid="download-center-fab"
      :title="t('core.downloadCenter.dragHint')"
      @pointerdown="onPointerDown"
      @click="handleFabClick"
    >
      <span class="dock-fab-ring-wrap">
        <svg class="dock-fab-ring" viewBox="0 0 32 32">
          <circle class="dock-fab-ring-bg" cx="16" cy="16" :r="ringRadius" />
          <circle
            class="dock-fab-ring-fg"
            cx="16"
            cy="16"
            :r="ringRadius"
            :stroke-dasharray="ringCircumference"
            :stroke-dashoffset="ringOffset"
          />
        </svg>
        <CloudDownloadOutlined class="dock-fab-icon" />
      </span>

      <span class="dock-fab-content">
        <span class="dock-fab-primary">
          {{
            store.totalSpeed > 0
              ? formatSpeed(store.totalSpeed)
              : t('core.downloadCenter.activeBadge', { count: store.activeCount })
          }}
        </span>
        <span class="dock-fab-secondary">
          {{ store.aggregatePercent }}%
          <template v-if="store.hasThrottledPrefetch">
            · {{ t('core.downloadCenter.throttledShort') }}
          </template>
        </span>
      </span>

      <span class="dock-fab-badge">{{ store.activeCount }}</span>
    </button>
  </div>
</template>

<style scoped>
.download-dock-root {
  position: fixed;
  z-index: 960;
  user-select: none;
}

.dock-fab {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 44px;
  padding: 0 12px 0 8px;
  border: 1px solid var(--ant-color-primary-border);
  border-radius: 999px;
  background: var(--app-appearance-surface-bg, var(--ant-color-bg-elevated));
  color: var(--ant-color-text);
  box-shadow: var(--ant-box-shadow-secondary);
  cursor: grab;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
  backdrop-filter: blur(12px);
}

.dock-fab.is-dragging {
  cursor: grabbing;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.18);
}

.dock-fab:hover,
.dock-fab.is-open {
  border-color: var(--ant-color-primary);
}

.dock-fab-ring-wrap {
  position: relative;
  display: inline-flex;
  width: 30px;
  height: 30px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary);
}

.dock-fab-ring {
  position: absolute;
  inset: 0;
  width: 30px;
  height: 30px;
  transform: rotate(-90deg);
}

.dock-fab-ring-bg {
  fill: none;
  stroke: var(--ant-color-border-secondary);
  stroke-width: 2.5;
}

.dock-fab-ring-fg {
  fill: none;
  stroke: var(--ant-color-primary);
  stroke-width: 2.5;
  stroke-linecap: round;
  transition: stroke-dashoffset 0.25s ease;
}

.dock-fab-icon {
  font-size: 15px;
}

.dock-fab-content {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  line-height: 1.15;
}

.dock-fab-primary {
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.dock-fab-secondary {
  font-size: 11px;
  color: var(--ant-color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.dock-fab-badge {
  display: inline-flex;
  min-width: 20px;
  height: 20px;
  padding: 0 6px;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--ant-color-primary);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
}

.dock-panel {
  position: absolute;
  width: 380px;
  max-width: calc(100vw - 32px);
  max-height: min(460px, calc(100vh - 140px));
  display: flex;
  flex-direction: column;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: var(--ant-border-radius-lg);
  background: var(--app-appearance-surface-bg, var(--ant-color-bg-elevated));
  box-shadow: var(--ant-box-shadow-secondary);
  overflow: hidden;
  backdrop-filter: blur(16px);
}

.dock-panel.is-up {
  bottom: calc(100% + 10px);
}

.dock-panel.is-down {
  top: calc(100% + 10px);
}

.dock-panel.is-align-right {
  right: 0;
}

.dock-panel.is-align-left {
  left: 0;
}

.dock-panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  border-bottom: 1px solid var(--ant-color-border-secondary);
}

.dock-panel-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.dock-panel-title-icon {
  font-size: 15px;
  color: var(--ant-color-primary);
}

.dock-panel-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ant-color-text);
}

.dock-header-speed {
  font-size: 12px;
  font-weight: 600;
  color: var(--ant-color-primary);
  font-variant-numeric: tabular-nums;
}

.dock-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px;
}

.dock-task-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.dock-task-card {
  padding: 10px 12px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: var(--ant-border-radius);
  background: var(--ant-color-bg-container);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.dock-task-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.dock-task-name-wrap {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.dock-task-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ant-color-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dock-task-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.dock-task-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: none;
}

.dock-task-progress {
  margin: 0;
}

.dock-task-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--ant-color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.dock-speed-text {
  font-weight: 600;
  color: var(--ant-color-primary);
}

.dock-panel-footer {
  border-top: 1px solid var(--ant-color-border-secondary);
  padding: 8px 12px;
}

.dock-panel-link {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  padding: 4px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ant-color-primary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.dock-panel-link:hover {
  background: var(--ant-color-primary-bg);
}

.dock-panel-enter-active,
.dock-panel-leave-active {
  transition:
    opacity 0.15s ease,
    transform 0.15s ease;
}

.dock-panel-enter-from,
.dock-panel-leave-to {
  opacity: 0;
  transform: translateY(8px) scale(0.98);
}
</style>
