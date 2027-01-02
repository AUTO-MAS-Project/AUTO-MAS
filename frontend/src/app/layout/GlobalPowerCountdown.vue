<template>
  <!-- 电源操作倒计时弹窗 - 倒计时状态由后端 power.countdown.updated 驱动 -->
  <AppModal
    v-model:open="visible"
    size="sm"
    footer="none"
    :closable="false"
    :keyboard="false"
    :mask-closable="false"
    :mask="{ blur: true }"
    wrap-class-name="power-countdown-modal"
  >
    <div class="countdown-content">
      <div class="warning-icon">⚠️</div>
      <h2 class="countdown-title">{{ title }}</h2>
      <p class="countdown-message">{{ message }}</p>
      <a-alert
        v-if="powerCountdownDisconnected"
        type="warning"
        show-icon
        :message="t('core.comp.powerCountdownConnectionLost')"
        class="countdown-disconnected"
      />
      <div class="countdown-timer">
        <span class="countdown-number">{{ remaining }}</span>
        <span class="countdown-unit">{{ t('core.comp.seconds') }}</span>
      </div>
      <a-progress
        :percent="progress"
        :show-info="false"
        :stroke-color="remaining <= 10 ? 'var(--ant-color-error)' : 'var(--ant-color-primary)'"
        :stroke-width="8"
        class="countdown-progress"
      />
      <div class="countdown-actions">
        <a-button type="primary" size="large" class="cancel-button" @click="handleCancel">
          {{ t('core.comp.cancel2') }}
        </a-button>
      </div>
    </div>
  </AppModal>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, ref, watch } from 'vue'
import AppModal from '@/shared/ui/AppModal.vue'
import { useAppLifecycle } from '@/core/lifecycle/useAppLifecycle'

const { t } = useI18n()
const logger = window.electronAPI.getLogger('全局电源倒计时')

// 电源操作显示名
const POWER_OPERATION_LABEL: Record<string, string> = {
  Shutdown: '关机',
  ShutdownForce: '强制关机',
  Reboot: '重启',
  Hibernate: '休眠',
  Sleep: '睡眠',
  KillSelf: '关闭软件',
  RestartSelf: '重启软件',
  Logoff: '注销',
}

const { powerCountdown, powerCountdownDisconnected, cancelPowerCountdown } = useAppLifecycle()

const visible = ref(false)
// 协议提供剩余秒数；以本次观察起点为基准，刷新后从当时的剩余时间继续展示。
const initialRemaining = ref(0)
const remaining = computed(() => powerCountdown.value?.remaining ?? 0)
const progress = computed(() =>
  initialRemaining.value > 0
    ? Math.max(
        0,
        Math.min(100, ((initialRemaining.value - remaining.value) / initialRemaining.value) * 100)
      )
    : 0
)
const operationLabel = computed(() => {
  const operation = powerCountdown.value?.operation || ''
  return POWER_OPERATION_LABEL[operation] || operation || '电源操作'
})
const title = computed(() => `${operationLabel.value}倒计时`)
const message = computed(() => `程序将在倒计时结束后执行 ${operationLabel.value} 操作`)

// 倒计时出现时弹窗；倒计时结束/取消时关闭。
// 拉起窗口、置顶与系统通知由 useAppLifecycle 在倒计时状态变化时统一请求。
watch(
  () => powerCountdown.value,
  (current, previous) => {
    if (current && (!previous || current.remaining > previous.remaining))
      initialRemaining.value = current.remaining
    if (current && !previous) {
      logger.info(`收到电源倒计时: ${current.operation}, 剩余 ${current.remaining} 秒`)
      visible.value = true
    } else if (!current && previous) {
      logger.info('电源倒计时结束或已取消，关闭弹窗')
      visible.value = false
    }
  },
  { immediate: true }
)

// 取消电源操作（走现有 HTTP API，后端会回发 power.countdown.cancelled；
// 断线期间收不到该事件，成功后由生命周期协调器在本地清除状态关闭弹窗）
const handleCancel = async () => {
  logger.info('用户取消电源操作')
  try {
    await cancelPowerCountdown()
    logger.info('电源操作已取消')

    // 触发全局事件，通知调度中心刷新电源状态
    window.dispatchEvent(new CustomEvent('power-state-changed'))
    logger.info('已发送电源状态变更事件')
  } catch (error) {
    const errorMsg = error instanceof Error ? error.message : String(error)
    logger.error(`取消电源操作失败: ${errorMsg}`)
  }
}
</script>

<style>
/* 电源操作倒计时 Modal 全局样式 */
.power-countdown-modal .ant-modal-content {
  padding: 48px;
  border-radius: 16px;
}

.power-countdown-modal .ant-modal-body {
  padding: 0;
}
</style>

<style scoped>
/* 倒计时内容样式 */
.countdown-content {
  text-align: center;
}

.countdown-content .warning-icon {
  width: fit-content;
  font-size: 64px;
  margin-inline: auto;
  margin-bottom: 24px;
  display: block;
  animation: pulse 2s infinite;
}

.countdown-title {
  font-size: 28px;
  font-weight: 600;
  color: var(--ant-color-text);
  margin: 0 0 16px 0;
}

.countdown-message {
  font-size: 16px;
  color: var(--ant-color-text-secondary);
  margin: 0 0 32px 0;
  line-height: 1.5;
}

.countdown-disconnected {
  margin: -16px 0 24px 0;
  text-align: left;
}

.countdown-timer {
  display: flex;
  align-items: baseline;
  justify-content: center;
  margin-bottom: 32px;
}

.countdown-number {
  font-size: 72px;
  font-weight: 700;
  color: var(--ant-color-primary);
  line-height: 1;
  margin-right: 8px;
  font-family: 'SF Mono', 'Monaco', 'Inconsolata', 'Roboto Mono', monospace;
}

.countdown-unit {
  font-size: 24px;
  color: var(--ant-color-text-secondary);
  font-weight: 500;
}

.countdown-progress {
  margin-inline-end: 0;
  margin-bottom: 32px;
}

.countdown-actions {
  display: flex;
  justify-content: center;
}

.cancel-button {
  padding: 12px 32px;
  height: auto;
  font-size: 16px;
  font-weight: 500;
}

/* 动画效果 */
@keyframes pulse {
  0%,
  100% {
    transform: scale(1);
  }

  50% {
    transform: scale(1.1);
  }
}

/* 响应式 - 移动端适配 */
@media (max-width: 768px) {
  .countdown-title {
    font-size: 24px;
  }

  .countdown-number {
    font-size: 56px;
  }

  .countdown-unit {
    font-size: 20px;
  }

  .countdown-content .warning-icon {
    font-size: 48px;
    margin-bottom: 16px;
  }
}
</style>
