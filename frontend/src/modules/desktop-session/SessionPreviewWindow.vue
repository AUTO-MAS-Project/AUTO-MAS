<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import SessionPreviewControl from './SessionPreviewControl.vue'

type Mode = 'mas' | 'manual'

defineProps<{
  control?: {
    mode: Mode
    masLabel: string
    manualLabel: string
    masHint: string
    manualHint: string
    disabled: boolean
    failure: string
    notice?: 'mas' | 'failed'
  }
  warning?: string
  status: 'processing' | 'warning' | 'error' | 'success' | 'default'
  text: string
  size?: [number, number]
}>()

const emit = defineEmits<{ resize: []; change: [mode: Mode] }>()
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
        <SessionPreviewControl
          v-if="control"
          :mode="control.mode"
          :disabled="control.disabled"
          :mas-label="control.masLabel"
          :manual-label="control.manualLabel"
          :mas-hint="control.masHint"
          :manual-hint="control.manualHint"
          @change="emit('change', $event)"
        />
        <slot name="actions" />
      </a-flex>
    </header>
    <!-- 原生 ActiveX 会盖住浮层，控制提示参与布局，让预览区域随之调整。 -->
    <a-alert
      v-if="warning || control?.notice === 'failed'"
      type="warning"
      show-icon
      :message="warning || control?.failure"
    />
    <a-alert
      v-else-if="control?.notice === 'mas' && control.mode === 'mas'"
      type="info"
      show-icon
      :message="control.masHint"
    />
    <slot name="alerts" />
    <div ref="viewport" class="desktop-viewport">
      <slot />
    </div>
    <slot name="footer" />
  </main>
</template>

<style scoped src="./sessionPreviewFrame.css"></style>
