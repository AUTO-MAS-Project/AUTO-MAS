<template>
  <div class="lane-blocks">
    <LoopLink
      v-for="block in linked"
      :key="block.id"
      v-memo="[block]"
      :link="block.link!"
      :run="block.run"
      :top="block.y"
      :height="block.height"
      @edit="emit('menu', $event, block, true)"
    />
    <span
      v-for="block in late"
      :key="block.id"
      v-memo="[block]"
      class="ghost"
      :class="{ power: block.shape === 'power' }"
      :style="{ ...place(block), left: `${block.ghost!.x}px`, width: `${block.ghost!.width}px` }"
    >
      <HourglassOutlined v-if="block.ghost!.label" :style="{ left: `${block.ghost!.label}px` }" />
    </span>
    <!-- 缩到看一整周时有上千条，每条一个组件太重 -->
    <div
      v-for="block in bars"
      :key="block.id"
      v-memo="[block]"
      class="run-block run"
      :class="[block.classes, { grab: block.draggable }]"
      :style="place(block)"
      :data-run="block.run.key"
      tabindex="0"
      role="button"
      @focus="nameIt($event, block)"
      @pointerenter="nameIt($event, block)"
      @pointerdown.stop="emit('press', $event, block)"
      @pointermove="emit('hover', $event, block)"
      @pointerleave="emit('leave')"
      @contextmenu.prevent.stop="emit('menu', $event, block)"
      @keydown="emit('key', $event, block)"
    ></div>
    <RunBlock
      v-for="block in full"
      :key="block.id"
      v-memo="[block, logAt(block)]"
      :block="block"
      :log-at="logAt(block)"
      @press="emit('press', $event, block)"
      @resize="emit('resize', $event, block)"
      @menu="emit('menu', $event, block)"
      @hover="emit('hover', $event, block)"
      @leave="emit('leave')"
      @key="emit('key', $event, block)"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { HourglassOutlined } from '@ant-design/icons-vue'
import { useTimelineContext } from '../context'
import type { BlockView } from './blockModel'
import LoopLink from './LoopLink.vue'
import RunBlock from './RunBlock.vue'
import type { LaneBoard } from './useBoardBlocks'

/** 一行上的块。没变的块还是原来那个对象，不重画。 */
const props = defineProps<{
  entry: LaneBoard
  /** 读屏念的那句，窄到只剩一条的用到了才算 */
  labelOf: (block: BlockView) => string
}>()
const emit = defineEmits<{
  press: [event: PointerEvent, block: BlockView]
  resize: [event: PointerEvent, block: BlockView]
  menu: [event: MouseEvent, block: BlockView, focusLink?: boolean]
  hover: [event: PointerEvent, block: BlockView]
  leave: []
  key: [event: KeyboardEvent, block: BlockView]
}>()

const ctx = useTimelineContext()
const linked = computed(() => props.entry.blocks.filter(block => block.link !== null))
const drawn = computed(() => props.entry.blocks.filter(block => block.width > 0))
const late = computed(() => drawn.value.filter(block => block.ghost !== null))
const bars = computed(() => drawn.value.filter(block => block.bare))
const full = computed(() => drawn.value.filter(block => !block.bare))
const place = ({ x, y, width, height }: BlockView) => ({
  left: `${x}px`,
  top: `${y}px`,
  width: `${width}px`,
  height: `${height}px`,
})
const logAt = (block: BlockView) => (block.classes.includes('selected') ? ctx.logAt.value : null)
const nameIt = (event: Event, block: BlockView) =>
  (event.currentTarget as HTMLElement).setAttribute('aria-label', props.labelOf(block))
</script>

<style scoped src="./runBlock.css"></style>
