<script setup lang="ts">
import { CloseOutlined, DownOutlined, OrderedListOutlined, UpOutlined } from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'

defineProps<{
  queueName: string
  hasSelectedRow: boolean
  stepNumber: number
  showStepNav: boolean
  canPrev: boolean
  canNext: boolean
  isSmall: boolean
}>()

defineEmits<{
  openRules: []
  step: [delta: number]
  close: []
}>()

const { t } = useI18n()
</script>

<template>
  <div class="side-top">
    <OrderedListOutlined class="queue-icon" />
    <button
      v-if="hasSelectedRow"
      type="button"
      class="jump-queue"
      :title="t('core.queue.flow.editQueueTip')"
      @click="$emit('openRules')"
    >
      {{ queueName }}
    </button>
    <span v-else class="queue-name">{{ queueName }}</span>
    <span v-if="hasSelectedRow" class="task-position">
      / {{ t('core.queue.flow.stepLabel', { step: stepNumber }) }}
    </span>
    <div class="actions">
      <template v-if="showStepNav">
        <a-button
          type="text"
          size="small"
          :aria-label="t('core.queue.flow.prevTask')"
          :disabled="!canPrev"
          @click="$emit('step', -1)"
        >
          <UpOutlined />
        </a-button>
        <a-button
          type="text"
          size="small"
          :aria-label="t('core.queue.flow.nextTask')"
          :disabled="!canNext"
          @click="$emit('step', 1)"
        >
          <DownOutlined />
        </a-button>
      </template>
      <a-button
        v-if="isSmall"
        type="text"
        size="small"
        :aria-label="t('core.queue.flow.backToList')"
        @click="$emit('close')"
      >
        <CloseOutlined />
      </a-button>
    </div>
  </div>
</template>
