<template>
  <div class="launch-status" aria-live="polite">
    <p class="launch-title">{{ title }}</p>

    <OperationProgress :title="title" :progress="progress" class="launch-progress" />
    <ul v-if="details" class="launch-details" aria-live="off">
      <li v-for="(line, index) in details" :key="index" class="launch-detail">{{ line }}</li>
    </ul>

    <a-steps
      v-if="steps.length"
      size="small"
      label-placement="vertical"
      :responsive="false"
      class="launch-track"
    >
      <a-step
        v-for="step in steps"
        :key="step.key"
        :status="stepStatus[step.state]"
        :aria-current="step.state === 'current' ? 'step' : undefined"
        :title="step.label"
      />
    </a-steps>

    <p v-if="hint" class="launch-hint">{{ hint }}</p>

    <a-button
      v-if="actionLabel"
      type="link"
      size="small"
      class="launch-action"
      @click="emit('action')"
    >
      {{ actionLabel }}
    </a-button>
  </div>
</template>

<script setup lang="ts">
import OperationProgress from '../../core/plugins/OperationProgress.vue'
import type { LaunchStep } from '@/core/runtime/launchTypes'

defineOptions({ name: 'LaunchStatus' })

const stepStatus = { done: 'finish', current: 'process', todo: 'wait' } as const

interface Props {
  /** 主状态句，例如「正在安装依赖」。 */
  title: string
  /** 次要说明，没有就不占位。 */
  hint?: string
  /** 0–100 的真实进度；后端给不出时留空走不定态，不显示百分比。 */
  progress?: number
  /**
   * 进度条下面的细节行，例如正在下载的文件名与速度。
   *
   * 传了数组（哪怕为空）就把两行的位置固定留出来：细节随事件一条条出现又消失，
   * 不留位的话整块居中内容会跟着上下跳。不传就完全不占位。
   */
  details?: string[]
  steps?: LaunchStep[]
  /** 可点的出口文案，例如「查看日志」。 */
  actionLabel?: string
}

withDefaults(defineProps<Props>(), {
  hint: '',
  progress: undefined,
  details: undefined,
  steps: () => [],
  actionLabel: '',
})

const emit = defineEmits<{ action: [] }>()
</script>

<style scoped>
.launch-status {
  inline-size: min(100%, 360px);
}

.launch-title {
  margin: 0;
  color: var(--ant-color-text);
  font-size: 20px;
  font-weight: 500;
  line-height: 1.5;
}

.launch-progress {
  height: 2px;
  margin-top: 18px;
}
.launch-details {
  /* 两行的位置固定留出来，细节出现和消失时下面的步骤条不会上下跳。 */
  min-height: calc(2 * 12px * 1.7);
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
  color: var(--ant-color-text-tertiary);
  font-size: 12px;
  line-height: 1.7;
}

.launch-detail {
  /* 文件名没有空格可断，让它在任意位置折行而不是撑宽整块。 */
  overflow-wrap: anywhere;
}

.launch-track {
  margin-top: 20px;
}

.launch-hint {
  margin: 16px 0 0;
  color: var(--ant-color-text-tertiary);
  font-size: 12.5px;
  line-height: 1.7;
}

.launch-action {
  margin-top: 14px;
}
</style>
