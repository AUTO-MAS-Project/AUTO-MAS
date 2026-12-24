<template>
  <Teleport to="body">
    <div
      ref="box"
      class="timeline-clip-menu"
      role="dialog"
      :aria-label="t('core.timeline.block.quickSet')"
      :style="{ left: `${left}px`, top: `${top}px` }"
      @contextmenu.prevent
      @keydown.esc.stop="emit('close')"
    >
      <ClipSettings v-if="panel.queue" :panel="panel" :run="run" :focus-link="focusLink" />
      <div v-if="actions.length" class="actions">
        <button
          v-for="action in actions"
          :key="action.key"
          type="button"
          :class="{ danger: action.danger }"
          @click="choose(action)"
        >
          <component :is="action.icon" /><span>{{ action.label }}</span>
        </button>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useElementSize } from '@vueuse/core'
import { useTimelineContext } from '../context'
import ClipSettings from './ClipSettings.vue'
import type { BlockView } from './blockModel'
import { clipActions } from './clipActions'
import type { ClipAction } from './clipActions'
import { realRun } from './dragPlan'
import { useRunPanel } from './useRunPanel'
import { useRunText } from './useRunText'

/** 右键一块：上半直接改开始、预计、循环、完成后，下半是动作。和右上「设置」改的是同一份。 */
interface Props {
  id: number
  block: BlockView
  /** 那一块在屏幕上的位置 */
  anchor: DOMRect
  x: number
  /** 点「每 120 分钟」「隔 5 分钟」打开的，光标直接放进那个框 */
  focusLink: boolean
}

const props = defineProps<Props>()
const emit = defineEmits<{ close: [] }>()

const WIDTH = 292
const GAP = 8

const ctx = useTimelineContext()
const text = useRunText()
const { t } = text
const panel = useRunPanel()
// 菜单开着时刚好存完，新建的那块会换 id；换的时候安排跟着变，借它重算
const run = computed(() => ctx.plan.value && realRun(props.block.run, ctx.realId))
const actions = computed(() => clipActions(ctx, text, { ...props.block, run: run.value }))

const box = ref<HTMLElement | null>(null)
const { height } = useElementSize(box, undefined, { box: 'border-box' })
const left = Math.max(GAP, Math.min(props.x, window.innerWidth - WIDTH - GAP))
// 让开正在改的那一行：下面放得下就放下面，不然放上面，改的时候看得到它在动
const top = computed(() => {
  const below = props.anchor.bottom + GAP
  if (below + height.value <= window.innerHeight - GAP) return below
  return Math.max(GAP, props.anchor.top - height.value - GAP)
})

function choose(action: ClipAction) {
  emit('close')
  action.act()
}

/** 点别处就关；下拉的选项挂在 body 上，点它不算。 */
function onPointerDown(event: PointerEvent) {
  const target = event.target as HTMLElement
  if (box.value?.contains(target) || target.closest('.ant-select-dropdown')) return
  emit('close')
}
const onKey = (event: KeyboardEvent) => event.key === 'Escape' && emit('close')

onMounted(() => {
  window.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => {
  window.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('keydown', onKey)
})
</script>

<style scoped>
.timeline-clip-menu {
  position: fixed;
  z-index: 1050;
  width: 292px;
  padding: 5px;
  border-radius: var(--ant-border-radius-lg);
  background: var(--ant-color-bg-elevated);
  box-shadow: var(--ant-box-shadow-secondary);
  color: var(--ant-color-text);
  /* 挂在 body 上，拿不到页面的字号 */
  font-size: 14px;
}

.actions:not(:first-child) {
  padding-top: 5px;
  border-top: 1px solid var(--app-page-divider-color);
}

.actions button {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  height: 32px;
  padding: 0 9px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: inherit;
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
}

.actions button:hover,
.actions button:focus-visible {
  background: var(--ant-color-fill-tertiary);
}

.actions .danger {
  color: var(--ant-color-error);
}
</style>
