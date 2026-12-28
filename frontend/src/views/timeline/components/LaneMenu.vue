<template>
  <div class="lane-menu">
    <div v-if="items.length" class="items">
      <button
        v-for="entry in items"
        :key="entry.id"
        type="button"
        :class="{ on: ctx.current.value?.itemId === entry.id }"
        @click="emit('pick', entry.id)"
      >
        <RunIcon :script-id="entry.scriptId" class="picture" />
        <b>{{ targetName(entry) }}</b>
        <small :title="howText(entry)">{{ howText(entry) }}</small>
      </button>
    </div>
    <div class="actions">
      <a-button v-if="lane.kind === 'background'" type="text" size="small" @click="emit('rename')">
        <template #icon><EditOutlined /></template>{{ t('core.timeline.lane.rename') }}
      </a-button>
      <a-button type="text" size="small" :disabled="index === 0" @click="ctx.moveLane(lane.id, -1)">
        <template #icon><ArrowUpOutlined /></template>{{ t('core.timeline.lane.up') }}
      </a-button>
      <a-button
        type="text"
        size="small"
        :disabled="index === ctx.plan.value.lanes.length - 1"
        @click="ctx.moveLane(lane.id, 1)"
      >
        <template #icon><ArrowDownOutlined /></template>{{ t('core.timeline.lane.down') }}
      </a-button>
      <a-button v-if="lane.removable" type="text" size="small" danger @click="remove">
        <template #icon><DeleteOutlined /></template>{{ t('core.timeline.panel.remove') }}
      </a-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { message } from 'ant-design-vue'
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  EditOutlined,
} from '@ant-design/icons-vue'
import { useTimelineContext } from '../context'
import type { LaneView } from '../context'
import { isScheduled } from '../model/edit'
import RunIcon from './RunIcon.vue'
import { useRunText } from './useRunText'

/** 行头「更多」：这一行排着谁，点一项跳过去；下面是行自己的动作。 */
const props = defineProps<{ lane: LaneView }>()
const emit = defineEmits<{ pick: [itemId: string]; rename: []; close: [] }>()

const ctx = useTimelineContext()
const { t, targetName, howText } = useRunText()

const index = computed(() => ctx.plan.value.lanes.findIndex(({ id }) => id === props.lane.id))
const items = computed(() =>
  ctx.plan.value.queues
    .filter(isScheduled)
    .flatMap(queue => queue.items)
    .filter(({ lane }) => lane === props.lane.id)
)

function remove() {
  const { id, name } = props.lane
  emit('close')
  ctx.removeLane(id)
  void message.success(t('core.timeline.toast.removed', { name }))
}
</script>

<style scoped>
.lane-menu {
  min-width: 260px;
  max-width: 340px;
  font-size: 13px;
}

.items {
  max-height: 272px;
  padding-bottom: 6px;
  margin-bottom: 6px;
  overflow: auto;
  border-bottom: 1px solid var(--app-page-divider-color);
}

.items button {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  height: 34px;
  padding: 0 10px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--ant-color-text);
  text-align: left;
  cursor: pointer;
}

.items button:hover,
.items button.on {
  background: var(--ant-color-fill-tertiary);
}

.items b {
  flex: none;
  max-width: 55%;
  overflow: hidden;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.items small {
  min-width: 0;
  margin-left: auto;
  overflow: hidden;
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.picture {
  --run-icon-size: 22px;
}

.actions {
  display: flex;
}

.actions :deep(.ant-btn) {
  flex: 1;
}
</style>
