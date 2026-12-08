<template>
  <!-- 主要内容 -->
  <AppPage layout="fill" class="scheduler-main">
    <!-- 页面头部 -->
    <PageHeader :title="t('core.scheduler.title')">
      <template #actions>
        <a-space size="middle">
          <a-segmented v-model:value="schedulerView" :options="schedulerViewOptions" />
          <span class="power-label">{{ t('core.scheduler.powerLabel') }}</span>
          <a-select
            v-model:value="powerAction"
            class="power-select"
            size="large"
            :dropdown-match-select-width="false"
            @change="onPowerActionChange"
          >
            <a-select-option
              v-for="(labelKey, signal) in POWER_ACTION_LABEL_KEY"
              :key="signal"
              :value="signal"
              :disabled="signal === PowerSignal.RESTART_SELF && restartSelfUnavailable()"
            >
              {{ t(labelKey) }}
            </a-select-option>
          </a-select>
        </a-space>
      </template>
    </PageHeader>

    <!-- 调度台标签页 -->
    <PageSurface v-show="schedulerView === 'console'" :scrollable="false" class="scheduler-tabs">
      <a-tabs
        v-model:active-key="activeSchedulerTab"
        type="editable-card"
        :hide-add="true"
        @edit="onSchedulerTabEdit"
      >
        <template #rightExtra>
          <div class="tab-actions">
            <a-tooltip :title="t('core.scheduler.addTab')" placement="top">
              <a-button class="tab-action-btn tab-add-btn" size="middle" @click="addSchedulerTab">
                <template #icon>
                  <PlusOutlined />
                </template>
              </a-button>
            </a-tooltip>
            <a-tooltip :title="t('core.scheduler.removeIdleTabs')" placement="top">
              <a-button
                class="tab-action-btn tab-remove-btn"
                size="middle"
                :disabled="!hasNonRunningTabs"
                danger
                @click="removeAllNonRunningTabs"
              >
                <template #icon>
                  <MinusOutlined />
                </template>
              </a-button>
            </a-tooltip>
          </div>
        </template>
        <a-tab-pane
          v-for="view in schedulerPanels"
          :key="view.tab.key"
          :closable="view.tab.closable && !view.tab.starting && view.status !== '运行'"
          :data-tab-key="view.tab.key"
        >
          <template #tab>
            <div class="tab-content">
              <span class="tab-title">{{ view.title }}</span>
              <a-tag :color="TAB_STATUS_COLOR[view.status]" size="small" class="tab-status">
                {{ statusLabel(view.status) }}
              </a-tag>
            </div>
          </template>

          <!-- 任务控制与状态内容 -->
          <div class="task-unified-card" :class="`status-${view.status}`">
            <!-- 任务控制栏 -->
            <SchedulerTaskControl
              :selected-task-id="view.tab.selectedTaskId"
              v-model:scope="view.tab.scope"
              :running-task-label="view.taskLabel"
              :running-mode-label="view.modeLabel"
              :task-options="taskOptions"
              :task-options-loading="taskOptionsLoading"
              :status="view.status"
              :scope-loading="view.tab.scopeLoading"
              :scope-error="view.tab.scopeError"
              :starting="view.tab.starting"
              @task-changed="(taskId: string | null) => handleTaskSelectionChange(view.tab, taskId)"
              @refresh-scope="() => loadTaskScope(view.tab)"
              @start="onStartTaskClick(view.tab)"
              @stop="stopTask(view.tab)"
              @refresh-tasks="loadTaskOptions"
            />

            <SchedulerRunPanels
              :runtime="view.runtime"
              :active="pageActive && activeSchedulerTab === view.tab.key"
              :run-id="view.tab.taskId"
            />
          </div>
        </a-tab-pane>

        <!-- 空状态 -->
        <template #empty>
          <div class="empty-tab-content">
            <NoData :description="t('core.scheduler.emptyTabs')" />
          </div>
        </template>
      </a-tabs>
    </PageSurface>
    <ScheduleTimeline v-if="schedulerView === 'timeline'" :focus="timelineFocus" />

    <!-- 电源操作倒计时弹窗已移至全局组件 GlobalPowerCountdown.vue -->
    <OverlayRainMask
      v-model="aprilFoolsMaskVisible"
      :opacity="0.75"
      :block-size="128"
      @stopped="onAprilFoolsStopped"
    />
  </AppPage>
</template>

<script setup lang="ts">
import { isDevelopmentEnvironment as isDev } from '@/utils/environment'
import { useI18n } from 'vue-i18n'
import { onMounted, onUnmounted, onActivated, onDeactivated, computed, ref, watch } from 'vue'
import { useLocalStorage } from '@vueuse/core'
import { useRoute } from 'vue-router'
import { message } from 'ant-design-vue'
import { useTheme } from '@/composables/useTheme'
import { MinusOutlined, PlusOutlined } from '@ant-design/icons-vue'
import { AppPage, PageHeader, PageSurface } from '@/components/ui'
import { POWER_ACTION_LABEL_KEY, TAB_STATUS_COLOR } from './schedulerConstants'
import { PowerSignal } from '@/api'
import { restartSelfUnavailable } from '@/utils/hostTime'
import { useSchedulerLogic } from './useSchedulerLogic'
import SchedulerTaskControl from './SchedulerTaskControl.vue'
import SchedulerRunPanels from './SchedulerRunPanels.vue'
import OverlayRainMask from '@/components/OverlayRainMask.vue'
import ScheduleTimeline from './timeline/ScheduleTimeline.vue'
import { readTimelineQuery, type TimelineFocus } from './timeline/timelineLinks'
import { useStatusLabel } from '@/i18n/status'
import type { SchedulerTab } from './schedulerConstants'

const { t } = useI18n()

// 调度台 / 时间轴视图切换；调度台用 v-show 保留运行中的标签页状态。
const schedulerView = useLocalStorage<'console' | 'timeline'>('scheduler-view', 'console')
// 从调度队列页带 view=timeline 跳来时切到时间轴；每次跳转都是新对象，同一队列再跳一次也会重新定位。
const route = useRoute()
const timelineFocus = ref<TimelineFocus | null>(null)
watch(
  () => route.query,
  query => {
    if (route.path !== '/scheduler') return
    const target = readTimelineQuery(query)
    if (!target.timeline) return
    schedulerView.value = 'timeline'
    timelineFocus.value = { queueId: target.queueId }
  },
  { immediate: true }
)
const schedulerViewOptions = computed(() => [
  { value: 'console', label: t('core.scheduler.timeline.viewConsole') },
  { value: 'timeline', label: t('core.scheduler.timeline.viewTimeline') },
])

// 用于 keep-alive 识别
defineOptions({ name: 'SchedulerPage' })

const logger = window.electronAPI.getLogger('调度中心')

const statusLabel = useStatusLabel()

const { isDark, themeMode, appearanceId, activeAppearance } = useTheme()
const logThemeMode = useLocalStorage('auto-mas.scheduler.log-theme', 'theme', {
  onError: error => {
    logger.error(`保存日志主题失败: ${String(error)}`)
    message.error(t('core.scheduler.log.saveThemeFailed'))
  },
})

// 页面统一设置默认配色，新增日志面板时保留已有手选；外观加载期间也跟随主题色。
const resetLogThemeMode = () => {
  logThemeMode.value = appearanceId.value ? 'theme' : isDark.value ? 'dark' : 'light'
}
watch([activeAppearance, appearanceId, themeMode, isDark], resetLogThemeMode, { immediate: true })

// 使用业务逻辑层
const {
  // 状态
  schedulerPanels,
  activeSchedulerTab,
  taskOptionsLoading,
  taskOptions,
  powerAction,

  // Tab 管理
  addSchedulerTab,
  removeSchedulerTab,
  removeAllNonRunningTabs,

  // 任务操作
  startTask,
  stopTask,
  handleTaskSelectionChange,
  loadTaskScope,

  // keep-alive 激活/停用
  setSchedulerViewActive,

  // 电源操作
  onPowerActionChange,

  // 初始化与清理
  initialize,
  loadTaskOptions,
  cleanup,
} = useSchedulerLogic()

const pageActive = ref(true)
const aprilFoolsMaskVisible = ref(false)
const APRIL_FOOLS_STORAGE_PREFIX = 'scheduler-april-fools-triggered-'

const getUtc8DateParts = () => {
  const now = new Date()
  const utc8 = new Date(now.getTime() + 8 * 60 * 60 * 1000)
  return {
    year: utc8.getUTCFullYear(),
    month: utc8.getUTCMonth() + 1,
    day: utc8.getUTCDate(),
  }
}

const isAprilFoolsDayInUtc8 = () => {
  const { month, day } = getUtc8DateParts()
  return month === 4 && day === 1
}

const getAprilFoolsStorageKey = () => {
  const { year } = getUtc8DateParts()
  return `${APRIL_FOOLS_STORAGE_PREFIX}${year}`
}

const tryTriggerAprilFoolsMask = () => {
  if (!isAprilFoolsDayInUtc8()) return

  const storageKey = getAprilFoolsStorageKey()
  try {
    if (window.localStorage.getItem(storageKey) === '1') return
    window.localStorage.setItem(storageKey, '1')
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.warn(`读取/写入彩蛋本地标记失败: ${errorMsg}`)
    return
  }

  aprilFoolsMaskVisible.value = true
}

const onStartTaskClick = async (tab: SchedulerTab) => {
  tryTriggerAprilFoolsMask()
  await startTask(tab)
}

const onAprilFoolsStopped = () => {
  logger.info('愚人节彩蛋已触顶停机')
}

// 计算属性：检查是否有可删除的调度台
const hasNonRunningTabs = computed(() => {
  return schedulerPanels.value.some(
    view => view.tab.key !== 'main' && !view.tab.starting && view.status !== '运行'
  )
})

// Tab 操作
const onSchedulerTabEdit = (targetKey: string | MouseEvent, action: 'add' | 'remove') => {
  if (action === 'add') {
    addSchedulerTab()
  } else if (action === 'remove' && typeof targetKey === 'string') {
    removeSchedulerTab(targetKey)
  }
}

// 生命周期
onMounted(() => {
  logger.info('调度中心组件首次挂载')
  void initialize() // 初始化TaskManager订阅（内部会先加载任务选项）

  if (import.meta.env.DEV && isDev) {
    import('@/utils/scheduler-debug').then(() => {
      logger.info('调度中心调试工具已加载，使用 debugScheduler() 进行调试')
    })
  }
})

onUnmounted(() => {
  logger.info('调度中心组件卸载')
  cleanup()
})

// keep-alive 生命周期钩子
onActivated(() => {
  pageActive.value = true
  logger.info('调度中心组件激活（路由切回）')
  resetLogThemeMode()
  setSchedulerViewActive(true)
})

onDeactivated(() => {
  pageActive.value = false
  logger.info('调度中心组件停用（路由切走），但组件保持存活，WebSocket订阅继续运行')
  setSchedulerViewActive(false)
})
</script>

<style scoped>
.power-label {
  font-size: 14px;
  color: var(--ant-color-text-secondary);
  margin-right: 8px;
}

/* 电源操作下拉：宽度随选项文案自适应（最小 140px 保持原有视觉宽度）。
   固定 140px 会截断 ja/en 的「強制シャットダウン」「Force shut down」等长文案。 */
.power-select {
  width: max-content;
  min-width: 140px;
}

/* 标签页样式 */
.scheduler-tabs {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.scheduler-tabs :deep(.ant-tabs) {
  height: 100%;
  display: flex;
  flex-direction: column;
  background-color: transparent;
}

.scheduler-tabs :deep(.ant-tabs-content-holder) {
  min-height: 0;
}

.scheduler-tabs :deep(.ant-tabs-content),
.scheduler-tabs :deep(.ant-tabs-tabpane) {
  height: 100%;
}

/* 自定义标签页tab内容布局 */
.tab-content {
  display: flex;
  align-items: center;
  gap: 8px;
  /* 标题与徽章之间的间距 */
  position: relative;
}

.tab-title {
  display: inline-block;
  flex-shrink: 0;
}

.tab-status {
  margin: 0 !important;
  /* 清除antd默认margin */
  flex-shrink: 0;
}

/* 针对运行状态的tab，隐藏关闭按钮 */
.scheduler-tabs :deep(.ant-tabs-tab) {
  transition: all 0.2s ease-in-out;
}

/* 运行状态的标签隐藏关闭按钮并调整宽度 */
.scheduler-tabs :deep(.ant-tabs-tab[data-closable='false'] .ant-tabs-tab-remove) {
  display: none !important;
}

/* 非运行状态的标签显示关闭按钮 */
.scheduler-tabs :deep(.ant-tabs-tab[data-closable='true'] .ant-tabs-tab-remove) {
  display: flex !important;
  align-items: center;
  justify-content: center;
  margin-left: 8px;
  opacity: 0.7;
  transition: opacity 0.2s;
}

.scheduler-tabs :deep(.ant-tabs-tab[data-closable='true'] .ant-tabs-tab-remove:hover) {
  opacity: 1;
}

/* 自定义标签页操作按钮 */
.tab-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-left: 8px;
}

.tab-action-btn {
  width: 32px;
  height: 32px;
  border: 1px solid var(--ant-color-border);
  border-radius: 6px;
  background-color: var(--app-background-card-elevated-bg, var(--ant-color-bg-container));
  color: var(--ant-color-text);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all 0.2s;
}

.tab-action-btn:hover {
  border-color: var(--ant-color-primary);
  color: var(--ant-color-primary);
}

.tab-add-btn {
  border-color: var(--ant-color-border);
}

.tab-add-btn:hover {
  border-color: var(--ant-color-primary);
  color: var(--ant-color-primary);
}

.tab-remove-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.tab-remove-btn:disabled:hover {
  border-color: var(--ant-color-border);
  color: var(--ant-color-text-disabled);
}

/* 任务卡片统一容器 */
.task-unified-card {
  background-color: transparent;
  box-shadow: none;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* 根据状态变化的样式 */
.task-unified-card.status-空闲 {
  background-color: transparent;
}

.task-unified-card.status-运行 {
  background-color: transparent;
}

.task-unified-card.status-结束 {
  background-color: transparent;
}

/* 电源操作倒计时弹窗样式已移至 GlobalPowerCountdown.vue */

/* 响应式 - 移动端适配 */
@media (max-width: 768px) {
  .power-label {
    display: none;
  }
}
</style>
