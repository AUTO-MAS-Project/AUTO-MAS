<template>
  <span v-if="power" class="run-icon power" aria-hidden="true"><PoweroffOutlined /></span>
  <img
    v-else-if="look"
    class="run-icon"
    :src="look.src"
    alt=""
    draggable="false"
    @error="fallbackToMaaFWLogo($event, look.fallback)"
  />
  <span v-else class="run-icon file" aria-hidden="true"><CodeOutlined /></span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { CodeOutlined, PoweroffOutlined } from '@ant-design/icons-vue'
import { fallbackToMaaFWLogo } from '@/utils/maafwProjectIcon'
import { useTimelineContext } from '../context'
import { useScriptLook } from './useScriptLook'

/** 托管用自己的图标，脚本文件和完成后的动作用固定的。 */
const props = defineProps<{ scriptId?: string | null; power?: string | null }>()

const ctx = useTimelineContext()
const lookOf = useScriptLook()
const look = computed(() => {
  const script = ctx.scriptOf(props.scriptId ?? null)
  return script ? lookOf(script) : null
})
</script>

<style scoped>
.run-icon {
  display: grid;
  place-items: center;
  flex: none;
  width: var(--run-icon-size, 26px);
  height: var(--run-icon-size, 26px);
  border-radius: 28%;
  object-fit: contain;
  font-size: calc(var(--run-icon-size, 26px) * 0.52);
}

/* 手指长按图片会出浏览器自己的菜单，按在它身上就拖不起来了 */
img.run-icon {
  background: var(--ant-color-bg-layout);
  pointer-events: none;
}

.power,
.file {
  color: var(--ant-color-text-light-solid);
  background: color-mix(in srgb, var(--ant-color-text) 52%, var(--ant-color-bg-container));
}
</style>
