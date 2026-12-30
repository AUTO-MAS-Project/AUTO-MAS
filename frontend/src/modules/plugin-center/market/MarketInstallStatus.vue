<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { InstallTask } from '../usePluginInstallation'
import { installPhaseLabelKey } from '../pluginCenterModel'
import { formatDownloadedBytes, installProgressPercent } from '../pluginMetrics'

/**
 * 卡片的状态位：排队、安装阶段进度、需要重启后端的提示、失败与取消。
 * 运行中优先显示 Runtime 上报的真实步骤与百分比；总量未知时用不定进度动画。
 */
const props = defineProps<{ task: InstallTask | null; inline?: boolean }>()
const i18n = useI18n()
const t = i18n.t
const te = typeof i18n.te === 'function' ? i18n.te.bind(i18n) : () => false

const phase = computed(() => props.task?.phase ?? null)
/** 已完成或已取消的旧任务不再占位，避免父容器出现空的进度卡片。 */
const hidden = computed(
  () => !phase.value || phase.value === 'succeeded' || phase.value === 'cancelled'
)
const label = computed(() => {
  if (!props.task) return ''
  if (props.task.cancelling)
    return te('core.plugins.installCancelling')
      ? t('core.plugins.installCancelling')
      : t('core.plugins.actionCancelled')
  const detail = props.task.phase === 'running' ? props.task.detail : null
  if (detail) return detail
  const key = installPhaseLabelKey(props.task.phase, props.task.upgrade)
  if (te(key)) return t(key)
  return props.task.phase === 'cancelled' ? t('core.plugins.actionCancelled') : t(key)
})
const percent = computed(() => installProgressPercent(phase.value, props.task?.progressPercent))
/** 卡片底栏内联态：运行/排队用小型旋转指示器，文字与百分比共占一行，不撑高卡片。 */
const showSpinner = computed(() => phase.value === 'running' || phase.value === 'queued')
const bytesText = computed(() => {
  if (phase.value !== 'running' || props.task?.cancelling) return null
  return formatDownloadedBytes(props.task?.downloadedBytes)
})
const inlineLabel = computed(() => {
  if (bytesText.value && phase.value === 'running' && !props.task?.cancelling) {
    return te('core.plugins.downloading') ? t('core.plugins.downloading') : '下载中'
  }
  return label.value
})
const progressTitle = computed(() => {
  const parts = [
    label.value,
    bytesText.value,
    percent.value !== undefined ? `${percent.value}%` : null,
  ]
  return parts.filter(Boolean).join(' · ')
})
const inlineTone = computed(() => {
  if (phase.value === 'failed') return 'is-error'
  if (phase.value === 'waiting') return 'is-warning'
  return null
})
</script>

<template>
  <div v-if="inline && !hidden" class="market-install-inline">
    <div
      class="market-install-inline-main"
      :class="inlineTone"
      role="status"
      :title="progressTitle"
    >
      <span v-if="showSpinner" class="market-install-spinner" aria-hidden="true"></span>
      <span class="market-install-inline-label">{{ inlineLabel }}</span>
      <span v-if="bytesText" class="market-install-inline-bytes">{{ bytesText }}</span>
      <span v-if="percent !== undefined" class="market-install-inline-percent">{{ percent }}%</span>
    </div>
    <div
      v-if="phase === 'running' && percent === undefined"
      class="market-install-line is-indeterminate"
      aria-hidden="true"
    >
      <span />
    </div>
    <div
      v-else-if="percent !== undefined"
      class="market-install-line"
      role="progressbar"
      :aria-valuenow="percent"
      aria-valuemin="0"
      aria-valuemax="100"
    >
      <span :class="{ 'is-error': phase === 'recovering' }" :style="{ width: `${percent}%` }" />
    </div>
  </div>
  <div v-else-if="!inline && !hidden" class="market-install-status">
    <div
      v-if="phase === 'running' && percent === undefined"
      role="status"
      class="market-install-progress"
    >
      <div class="market-install-indeterminate" aria-hidden="true"><span /></div>
      <div class="market-install-text" :title="label">{{ label }}</div>
    </div>
    <div v-else-if="percent !== undefined" role="status" class="market-install-progress">
      <a-progress
        :percent="percent"
        :show-info="false"
        size="small"
        :status="phase === 'recovering' ? 'exception' : 'active'"
      />
      <div class="market-install-text" :title="progressTitle">{{ label }}</div>
      <div v-if="bytesText" class="market-install-bytes">
        {{ bytesText }}<span class="market-install-bytes-percent"> · {{ percent }}%</span>
      </div>
    </div>
    <div v-else-if="phase === 'waiting'" role="status" class="market-install-notice" :title="label">
      {{ label }}
    </div>
    <div v-else-if="phase === 'queued'" role="status" class="market-install-text">
      {{ label }}
    </div>
    <div v-else-if="phase === 'failed'" class="market-install-text market-install-text--error">
      {{ label }}
    </div>
    <div v-else-if="phase === 'cancelled'" role="status" class="market-install-text">
      {{ label }}
    </div>
  </div>
</template>

<style scoped>
.market-install-inline {
  min-width: 0;
  width: 100%;
}

.market-install-inline-main {
  display: flex;
  height: 26px;
  min-width: 0;
  align-items: center;
  gap: var(--space-2);
  color: var(--ant-color-text-secondary);
}

.market-install-inline-main.is-error {
  color: var(--ant-color-error);
}

.market-install-inline-main.is-warning {
  color: var(--ant-color-warning-text);
}

.market-install-inline-label {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
  font-size: 12px;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-install-inline-bytes {
  flex-shrink: 0;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  line-height: 20px;
  white-space: nowrap;
}

.market-install-inline-percent {
  flex-shrink: 0;
  margin-left: auto;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  line-height: 20px;
  color: var(--ant-color-primary);
}

.market-install-inline-main.is-warning .market-install-inline-percent {
  color: var(--ant-color-warning-text);
}

.market-install-spinner {
  width: 12px;
  height: 12px;
  box-sizing: border-box;
  flex-shrink: 0;
  border: 2px solid color-mix(in srgb, var(--ant-color-primary) 24%, transparent);
  border-top-color: var(--ant-color-primary);
  border-radius: 50%;
  animation: market-install-spin 0.8s linear infinite;
}

@keyframes market-install-spin {
  to {
    transform: rotate(360deg);
  }
}

/* 卡片底部内边距里的胶囊进度线，左右与内容对齐，不贴圆角边缘也不参与卡片高度计算。 */
.market-install-line {
  position: absolute;
  right: var(--space-5);
  bottom: var(--space-2);
  left: var(--space-5);
  height: 3px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--ant-color-fill-secondary);
  pointer-events: none;
}

.market-install-line > span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--ant-color-primary);
  transition: width 200ms cubic-bezier(0.22, 1, 0.36, 1);
}

.market-install-line > span.is-error {
  background: var(--ant-color-error);
}

.market-install-line.is-indeterminate > span {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -40%;
  width: 40%;
  animation: market-install-indeterminate 1.2s ease-in-out infinite;
}

.market-install-status {
  display: flex;
  min-height: 40px;
  flex-direction: column;
  justify-content: center;
  gap: var(--space-1);
}

.market-install-progress {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.market-install-progress :deep(.ant-progress) {
  margin: 0;
  line-height: 1;
}

.market-install-indeterminate {
  position: relative;
  height: 6px;
  overflow: hidden;
  border-radius: 100px;
  background: var(--ant-color-fill-secondary);
}

.market-install-indeterminate span {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -40%;
  width: 40%;
  border-radius: 100px;
  background: var(--ant-color-primary);
  animation: market-install-indeterminate 1.2s ease-in-out infinite;
}

@keyframes market-install-indeterminate {
  0% {
    left: -40%;
  }

  100% {
    left: 100%;
  }
}

.market-install-text {
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.market-install-text--error {
  color: var(--ant-color-error);
}

.market-install-bytes {
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 18px;
}

.market-install-bytes-percent {
  color: var(--ant-color-primary);
  font-weight: 600;
}

.market-install-notice {
  display: -webkit-box;
  overflow: hidden;
  padding: 0 var(--space-2);
  border-radius: 8px;
  color: var(--ant-color-warning-text);
  background: var(--ant-color-warning-bg);
  font-size: 12px;
  line-height: 20px;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
</style>
