<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { InstallTask } from '../usePluginInstallation'
import { installPhaseLabelKey, type InstallPhase } from '../pluginCenterModel'

/**
 * 卡片的状态位：排队、安装阶段进度、需要重启后端的提示、失败。
 * 没有任务或已完成时保留高度、不显示内容（完成后由卡片的「已安装」标识说明结果）。
 */
const props = defineProps<{ task: InstallTask | null }>()
const { t, te } = useI18n()

/** 重启阶段才有确定百分比；安装运行中后端不报字节进度，用不定进度动画配实时步骤文案。 */
const STAGE_PERCENT: Partial<Record<InstallPhase, number>> = {
  restarting: 67,
  recovering: 67,
}

const phase = computed(() => props.task?.phase ?? null)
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
const percent = computed(() => (phase.value ? STAGE_PERCENT[phase.value] : undefined))
</script>

<template>
  <div class="market-install-status">
    <div v-if="phase === 'running'" role="status" class="market-install-progress">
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
      <div class="market-install-text" :title="label">{{ label }}</div>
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
.market-install-status {
  display: flex;
  flex-direction: column;
  justify-content: center;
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

.market-install-notice {
  display: -webkit-box;
  overflow: hidden;
  padding: 0 8px;
  border-radius: 6px;
  color: var(--ant-color-warning-text);
  background: var(--ant-color-warning-bg);
  font-size: 12px;
  line-height: 20px;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
</style>
