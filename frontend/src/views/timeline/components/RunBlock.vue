<template>
  <div
    class="run-block"
    :class="[block.shape, ...block.classes, { grab: block.draggable }]"
    :style="{ left: `${block.x}px`, width: `${block.width}px`, paddingLeft: padding, ...level }"
    :data-run="block.run.key"
    tabindex="0"
    role="button"
    :aria-label="block.label"
    @pointerdown.stop="emit('press', $event)"
    @pointermove="emit('hover', $event)"
    @pointerleave="emit('leave')"
    @contextmenu.prevent.stop="emit('menu', $event)"
    @keydown="emit('key', $event)"
  >
    <i v-if="block.filled !== null" class="filled" :style="{ width: `${block.filled}px` }"></i>
    <i v-for="cut in block.cuts" :key="cut" class="cut" :style="{ left: `${cut}px` }"></i>
    <i v-if="logLeft !== null" class="log-at" :style="{ left: `${logLeft}px` }"></i>

    <template v-if="block.shape === 'power'">
      <span v-if="block.name" class="text">
        <b><PoweroffOutlined />{{ block.name }}</b>
        <small>{{ block.note }}</small>
      </span>
      <PoweroffOutlined v-else-if="block.width >= 20" class="side-icon" />
    </template>
    <template v-else>
      <RunIcon v-if="block.picture" :script-id="block.run.scriptId" class="picture" />
      <span v-if="block.name" class="text">
        <b>{{ block.name }}</b>
        <small v-if="block.note">
          <component :is="BLOCK_ICONS[block.noteIcon]" v-if="block.noteIcon" />{{ block.note }}
        </small>
      </span>
      <component :is="BLOCK_ICONS[block.mark]" v-if="block.mark" class="side-icon mark" />
      <i
        v-if="block.resizable"
        class="edge"
        :title="t('core.timeline.block.resize')"
        @pointerdown.stop="emit('resize', $event)"
      ></i>
    </template>
  </div>

  <span v-if="block.tail" class="tail" :style="{ left: `${block.x + block.width}px` }">
    {{ block.tail }}
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { PoweroffOutlined } from '@ant-design/icons-vue'
import type { Minute } from '../model/types'
import RunIcon from './RunIcon.vue'
import type { BlockView } from './blockModel'
import { BLOCK_ICONS } from './boardIcons'
import { useBoardView } from './useBoardView'

interface Props {
  block: BlockView
  /** 日志正看着哪一刻；没选中它的不给 */
  logAt: Minute | null
}

const props = defineProps<Props>()
const emit = defineEmits<{
  press: [event: PointerEvent]
  resize: [event: PointerEvent]
  menu: [event: MouseEvent]
  hover: [event: PointerEvent]
  leave: []
  key: [event: KeyboardEvent]
}>()

const { t } = useI18n()
const view = useBoardView()

const level = computed(() => ({
  top: `${props.block.y}px`,
  height: `${props.block.height}px`,
}))
const padding = computed(() => (props.block.pad ? `${props.block.pad + 9}px` : undefined))
const logLeft = computed(() =>
  props.logAt === null || props.block.run.start === null
    ? null
    : (props.logAt - props.block.at) * view.scale.value
)
</script>

<style scoped src="./runBlock.css"></style>
