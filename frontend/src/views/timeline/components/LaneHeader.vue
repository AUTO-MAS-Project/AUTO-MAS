<template>
  <div
    class="lane-head"
    :class="{ busy: entry.busy, target: isTarget, dark, raised }"
    :style="{ '--lane-color': lane.color }"
  >
    <span class="icon">
      <LockOutlined v-if="drag.moving && drag.only === lane.id" />
      <component :is="laneIcon(lane)" v-else />
    </span>
    <div class="text">
      <a-input
        v-if="renaming"
        ref="input"
        v-model:value="draft"
        size="small"
        :aria-label="t('core.timeline.lane.name')"
        @blur="rename"
        @press-enter="rename"
        @keydown.esc.stop="renaming = false"
      />
      <b v-else :title="lane.name" @dblclick="startRename">{{ lane.name }}</b>
      <small>{{ note }}</small>
    </div>

    <a-popover
      v-model:open="menuOpen"
      trigger="click"
      placement="rightTop"
      :arrow="false"
      overlay-class-name="timeline-lane-menu"
      :overlay-inner-style="{ padding: '6px' }"
    >
      <template #content>
        <LaneMenu :lane="lane" @pick="pick" @rename="startRename" @close="menuOpen = false" />
      </template>
      <a-button
        type="text"
        size="small"
        class="more"
        :class="{ open: menuOpen }"
        :title="t('core.comp.more')"
        :aria-label="t('core.comp.more')"
      >
        <template #icon><EllipsisOutlined /></template>
      </a-button>
    </a-popover>
    <a-button
      v-if="entry.busy"
      type="text"
      size="small"
      class="stop"
      :title="stopText"
      :aria-label="stopText"
      @click="ctx.stopLane(lane.id)"
    >
      <template #icon><StopSquareIcon /></template>
    </a-button>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { EllipsisOutlined, LockOutlined } from '@ant-design/icons-vue'
import { useTimelineContext } from '../context'
import LaneMenu from './LaneMenu.vue'
import { laneIcon, StopSquareIcon } from './boardIcons'
import type { DragState } from './dragSession'
import type { LaneBoard } from './useBoardBlocks'

const props = defineProps<{ entry: LaneBoard; drag: DragState }>()
const emit = defineEmits<{ pick: [itemId: string] }>()

const ctx = useTimelineContext()
const { t } = useI18n()
const lane = computed(() => props.entry.lane)

const allowed = computed(() => props.drag.allowed.has(lane.value.id))
const dark = computed(() => props.drag.moving && !allowed.value)
const raised = computed(() => props.drag.moving && props.drag.picky && allowed.value)
const isTarget = computed(() => props.drag.active && props.drag.lane === lane.value.id)
const note = computed(() =>
  raised.value && props.drag.allowed.size === 1
    ? t('core.timeline.lane.onlyHere')
    : props.entry.note
)

const stopText = computed(() =>
  t(ctx.stopsOthers(lane.value.id) ? 'core.timeline.lane.stopQueue' : 'core.timeline.lane.stop')
)

const menuOpen = ref(false)
function pick(itemId: string) {
  menuOpen.value = false
  emit('pick', itemId)
}

// 只有后台行的名字是自己起的，别的跟着设备和会话走
const renaming = ref(false)
const draft = ref('')
const input = ref<{ focus(): void; select(): void } | null>(null)

async function startRename() {
  menuOpen.value = false
  if (lane.value.kind !== 'background') return
  draft.value = lane.value.name
  renaming.value = true
  await nextTick()
  input.value?.focus()
  input.value?.select()
}

function rename() {
  if (!renaming.value) return
  renaming.value = false
  const name = draft.value.trim()
  if (name && name !== lane.value.name) ctx.renameLane(lane.value.id, name)
}
</script>

<style scoped>
.lane-head {
  display: flex;
  align-items: center;
  gap: 2px;
  height: var(--lane-height);
  padding: 0 12px 3px 14px;
  transition:
    background-color 0.16s,
    opacity 0.16s;
}

.icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 28px;
  height: 28px;
  margin-right: 8px;
  border-radius: 8px;
  background: var(--lane-solid);
  color: #fff;
  font-size: 15px;
}

.text {
  flex: 1;
  min-width: 0;
  margin-right: 4px;
}

.text b,
.text small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.text b {
  font-weight: 600;
  line-height: 21px;
}

.text small {
  color: var(--ant-color-text-secondary);
  font-size: 12px;
  line-height: 17px;
}

.more,
.stop {
  flex: none;
}

.more {
  display: none;
}

.lane-head:hover .more,
.lane-head:focus-within .more,
.more.open {
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.stop {
  color: var(--ant-color-text-secondary);
}

.stop:hover {
  color: var(--ant-color-error);
}

.busy small {
  color: var(--app-theme-secondary-color);
  font-weight: 600;
}

.target {
  background: color-mix(in srgb, var(--ant-color-primary) 16%, transparent);
}

.dark {
  opacity: 0.3;
}

/* 拖的时候，能放的行抬起来：同色底、上下描边、投影，和右边连成一条 */
.raised {
  position: relative;
  isolation: isolate;
  background: none;
}

.raised::before {
  position: absolute;
  z-index: -1;
  inset: 0 0 3px;
  border-left: 4px solid var(--lane-solid);
  background: color-mix(in srgb, var(--lane-solid) 22%, var(--ant-color-bg-container));
  box-shadow: var(--raised-shadow);
  content: '';
}

.raised small {
  color: var(--ant-color-text);
  font-weight: 600;
}

@media (max-width: 1180px) {
  .lane-head {
    padding-left: 10px;
  }
}
</style>
