<template>
  <a-dropdown :trigger="['click']" placement="topLeft">
    <button type="button" class="add-lane" :class="{ target }">
      <PlusOutlined />{{ t('core.timeline.lane.add') }}
    </button>
    <template #overlay>
      <a-menu @click="add">
        <a-menu-item v-for="lane in ctx.addableLanes.value" :key="lane.id">
          <template #icon><component :is="laneIcon(lane)" /></template>
          {{ lane.name }}
        </a-menu-item>
      </a-menu>
    </template>
  </a-dropdown>
</template>

<script setup lang="ts">
import { nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { PlusOutlined } from '@ant-design/icons-vue'
import { useTimelineContext } from '../context'
import { laneIcon } from './boardIcons'

/** target = 拖着的那块会加上一行 */
defineProps<{ target: boolean }>()
const emit = defineEmits<{ added: [] }>()

const ctx = useTimelineContext()
const { t } = useI18n()

async function add({ key }: { key: string | number }) {
  ctx.addLane(String(key))
  await nextTick()
  emit('added')
}
</script>

<style scoped>
.add-lane {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  height: 34px;
  padding: 0 0 0 18px;
  border: 0;
  background: none;
  color: var(--ant-color-text-secondary);
  font-size: 13px;
  cursor: pointer;
}

.add-lane:hover,
.add-lane.target {
  background: var(--ant-color-fill-quaternary);
  color: var(--ant-color-text);
}

.add-lane :deep(.anticon) {
  font-size: 12px;
}
</style>
