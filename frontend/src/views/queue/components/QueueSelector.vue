<template>
  <div class="queue-selection-container">
    <!-- 队列按钮组：拖手柄换位置，点按钮切队列，Alt+←/→ 也能移动 -->
    <div class="queue-buttons-container">
      <draggable
        :model-value="dragQueues ?? queues"
        item-key="id"
        :animation="180"
        :disabled="pending"
        handle=".queue-drag-handle"
        ghost-class="queue-ghost"
        chosen-class="queue-chosen"
        class="queue-button-list"
        @start="dragQueues = queues"
        @end="dragQueues = undefined"
        @update:model-value="emit('reorder', $event)"
      >
        <template #item="{ element: queue }">
          <div
            class="queue-button"
            :class="{ 'queue-button-active': activeId === queue.id }"
            role="button"
            tabindex="0"
            :aria-keyshortcuts="canMove ? 'Alt+ArrowLeft Alt+ArrowRight' : undefined"
            @click="emit('select', queue.id)"
            @keydown.enter.prevent="emit('select', queue.id)"
            @keydown.space.prevent="emit('select', queue.id)"
            @keydown.alt.left.prevent="moveQueue($event, queue.id, -1)"
            @keydown.alt.right.prevent="moveQueue($event, queue.id, 1)"
          >
            <span
              class="queue-drag-handle"
              aria-hidden="true"
              :title="t('core.comp.dragReorder')"
              @click.stop
            >
              <span class="queue-drag-dots" aria-hidden="true"></span>
            </span>
            <span class="queue-name">{{ queue.name }}</span>
          </div>
        </template>
      </draggable>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import draggable from 'vuedraggable'

export interface QueueButton {
  id: string
  name: string
}

const props = defineProps<{
  queues: QueueButton[]
  activeId: string
  pending: boolean
}>()
const emit = defineEmits<{
  select: [queueId: string]
  reorder: [queues: QueueButton[]]
}>()

const { t } = useI18n()

// 拖动库用起拖时的下标移动条目，松手前保持列表不变，避免刷新后挪错队列。
const dragQueues = shallowRef<QueueButton[]>()
const canMove = computed(() => props.queues.length > 1 && !props.pending)

function moveQueue(event: KeyboardEvent, queueId: string, offset: number) {
  if (!canMove.value || dragQueues.value) return
  const queues = [...props.queues]
  const from = queues.findIndex(queue => queue.id === queueId)
  const to = from + offset
  if (from < 0 || to < 0 || to >= queues.length) return
  const [moved] = queues.splice(from, 1)
  queues.splice(to, 0, moved)
  emit('reorder', queues)
  const target = event.currentTarget
  if (typeof HTMLElement !== 'undefined' && target instanceof HTMLElement)
    void nextTick(() => target.focus())
}
</script>

<style scoped>
.queue-buttons-container {
  margin-bottom: 16px;
}

.queue-button-list {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  width: 100%;
}

.queue-button {
  flex: 1 1 120px;
  min-height: 40px;
  padding: 0 12px 0 4px;
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--ant-color-text);
  background: var(--ant-color-bg-container);
  border: 1px solid var(--ant-color-border);
  border-radius: 8px;
  cursor: pointer;
  transition: all 0.2s ease;
}

.queue-button:hover {
  color: var(--ant-color-primary-hover);
  border-color: var(--ant-color-primary-hover);
}

.queue-button:focus-visible {
  outline: none;
  border-color: var(--ant-color-primary);
  box-shadow: 0 0 0 2px var(--ant-color-primary-bg);
}

.queue-button-active {
  color: var(--ant-color-primary);
  background: var(--ant-color-primary-bg);
  border-color: var(--ant-color-primary);
  font-weight: 600;
}

.queue-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.queue-drag-handle {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--ant-color-text-tertiary);
  border-radius: 4px;
  cursor: grab;
  user-select: none;
}

.queue-drag-handle:active,
.queue-chosen .queue-drag-handle {
  cursor: grabbing;
}

.queue-drag-dots {
  width: 10px;
  height: 16px;
  display: block;
  background-image: radial-gradient(currentColor 1.2px, transparent 1.2px);
  background-size: 5px 5px;
  opacity: 0.65;
}

.queue-drag-handle:hover .queue-drag-dots {
  opacity: 0.85;
}

.queue-ghost {
  opacity: 0.35;
}
</style>
