<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { t } from '@/core/i18n'

const props = defineProps<{ seconds: string | null }>()
const visible = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined

watch(
  () => props.seconds,
  seconds => {
    clearTimeout(timer)
    visible.value = seconds !== null
    if (seconds !== null) {
      timer = setTimeout(() => {
        visible.value = false
      }, 3000)
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => clearTimeout(timer))
</script>

<template>
  <Teleport to="body">
    <div class="desktop-startup-toast" role="status">
      <Transition name="desktop-startup-toast">
        <span v-if="visible && seconds !== null" class="desktop-startup-toast__pill">
          {{ t('core.app.startupDuration', { seconds }) }}
        </span>
      </Transition>
    </div>
  </Teleport>
</template>

<style scoped>
.desktop-startup-toast {
  position: fixed;
  z-index: 1100;
  top: 48px;
  left: 50%;
  transform: translateX(-50%);
  pointer-events: none;
}

.desktop-startup-toast__pill {
  display: block;
  padding: 4px 10px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 8px;
  background: var(--app-appearance-elevated-surface-bg, var(--ant-color-bg-elevated));
  box-shadow: 0 2px 8px rgb(0 0 0 / 12%);
  color: var(--ant-color-text);
  font-size: 12px;
  line-height: 18px;
  white-space: nowrap;
}

.desktop-startup-toast-enter-active,
.desktop-startup-toast-leave-active {
  transition:
    opacity 120ms ease,
    transform 120ms ease;
}

.desktop-startup-toast-enter-from,
.desktop-startup-toast-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

@media (prefers-reduced-motion: reduce) {
  .desktop-startup-toast-enter-active,
  .desktop-startup-toast-leave-active {
    transition: none;
  }
}
</style>
