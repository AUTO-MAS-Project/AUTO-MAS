<template>
  <Teleport to="body">
    <div
      class="timeline-drag-hint"
      :class="{ refused: drag.refused }"
      :style="{ left: `${place.x}px`, top: `${place.y}px` }"
    >
      <RunIcon
        v-if="!drag.over && drag.picture"
        :script-id="drag.picture.scriptId"
        :power="drag.picture.power"
      />
      <span>
        <b>{{ drag.label }}</b>
        <small v-for="note in drag.notes" :key="note.text">
          <LockOutlined v-if="note.icon === 'lock'" />
          <PoweroffOutlined v-else-if="note.icon === 'power'" />
          {{ note.text }}
        </small>
      </span>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { LockOutlined, PoweroffOutlined } from '@ant-design/icons-vue'
import RunIcon from './RunIcon.vue'
import type { DragState } from './dragSession'

/** 跟着鼠标的那句话：松手会怎样。 */
const props = defineProps<{ drag: DragState }>()

const place = computed(() => ({
  x: Math.min(props.drag.x + 14, window.innerWidth - 310),
  y: Math.min(props.drag.y + 18, window.innerHeight - 70),
}))
</script>

<style scoped>
.timeline-drag-hint {
  --run-icon-size: 28px;

  position: fixed;
  z-index: 1100;
  display: flex;
  align-items: center;
  gap: 9px;
  max-width: 300px;
  padding: 7px 13px;
  border-radius: 10px;
  /* 深色下正文色带透明度，垫一层实的 */
  background:
    linear-gradient(var(--ant-color-text), var(--ant-color-text)), var(--ant-color-bg-container);
  box-shadow: var(--ant-box-shadow-secondary);
  color: var(--ant-color-bg-container);
  font-size: 13px;
  line-height: 19px;
  pointer-events: none;
}

.timeline-drag-hint b,
.timeline-drag-hint small {
  display: block;
}

.timeline-drag-hint small {
  font-size: 12px;
  opacity: 0.8;
}

.refused {
  background: var(--ant-color-error);
  color: var(--ant-color-text-light-solid);
}
</style>
