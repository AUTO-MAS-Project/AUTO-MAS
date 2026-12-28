<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineProps<{
  status: 'processing' | 'warning' | 'error' | 'success' | 'default'
  text: string
  size?: [number, number]
}>()

const emit = defineEmits<{ resize: [] }>()
const viewport = ref<HTMLElement>()
const bar = ref<HTMLElement>()
defineExpose({ viewport })

let observer: ResizeObserver | undefined
onMounted(() => {
  observer = new ResizeObserver(() => emit('resize'))
  if (bar.value) observer.observe(bar.value)
  if (viewport.value) observer.observe(viewport.value)
})
onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <main class="desktop-window">
    <header ref="bar" class="desktop-bar">
      <a-flex align="center" wrap="wrap" gap="small">
        <a-badge :status="status" :text="text" />
        <a-typography-text v-if="size" type="secondary">{{ size.join(' × ') }}</a-typography-text>
        <slot name="status" />
      </a-flex>
      <a-flex align="center" wrap="wrap" gap="small">
        <slot name="actions" />
      </a-flex>
    </header>
    <slot name="alerts" />
    <div ref="viewport" class="desktop-viewport">
      <slot />
    </div>
    <slot name="footer" />
  </main>
</template>

<style scoped src="./sessionPreviewFrame.css"></style>
