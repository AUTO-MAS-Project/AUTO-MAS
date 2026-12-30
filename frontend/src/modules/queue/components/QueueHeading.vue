<script setup lang="ts">
import {
  ClockCircleOutlined,
  DownOutlined,
  HolderOutlined,
  OrderedListOutlined,
  PlusOutlined,
  PoweroffOutlined,
  RightOutlined,
  SyncOutlined,
} from '@ant-design/icons-vue'
import { useI18n } from 'vue-i18n'
import type { QueueWorkspaceRecord } from '../useQueueWorkspace'

defineProps<{
  queue: QueueWorkspaceRecord
  time: string
  collapsed: boolean
  detailed: boolean
  draggable: boolean
}>()

defineEmits<{
  move: [delta: number]
  fold: []
  settings: []
  add: []
}>()

const { t } = useI18n()
</script>

<template>
  <div :data-key="queue.id" class="group-title">
    <button
      v-if="draggable"
      type="button"
      class="qhandle"
      :aria-label="t('core.queue.flow.moveQueueAria', { name: queue.name })"
      :title="t('core.queue.flow.moveQueueTip')"
      @keydown.up.prevent="$emit('move', -1)"
      @keydown.down.prevent="$emit('move', 1)"
    >
      <HolderOutlined />
    </button>
    <button
      type="button"
      class="fold"
      :aria-expanded="!collapsed"
      :aria-label="
        t(collapsed ? 'core.queue.flow.expandQueue' : 'core.queue.flow.collapseQueue', {
          name: queue.name,
        })
      "
      @click="$emit('fold')"
    >
      <RightOutlined v-if="collapsed" />
      <DownOutlined v-else />
      <OrderedListOutlined class="queue-icon" />
    </button>
    <button
      type="button"
      class="trigger"
      :title="t('core.queue.flow.editQueueTip')"
      @click="$emit('settings')"
    >
      <strong>{{ queue.name }}</strong>
      <span v-if="collapsed || detailed" class="amount">
        {{ t('core.queue.flow.taskCount', { count: queue.items.length }, queue.items.length) }}
      </span>
      <span class="times" :title="time">
        <ClockCircleOutlined v-if="queue.info.TimeEnabled" />
        <SyncOutlined v-else-if="queue.info.CycleEnabled" />
        <PoweroffOutlined v-else />
        {{ time }}
      </span>
    </button>
    <button
      v-if="queue.items.length"
      type="button"
      class="adder"
      :title="t('core.queue.flow.addScript')"
      :aria-label="t('core.queue.flow.addScriptForQueue', { name: queue.name })"
      @click="$emit('add')"
    >
      <PlusOutlined />
    </button>
  </div>
</template>
