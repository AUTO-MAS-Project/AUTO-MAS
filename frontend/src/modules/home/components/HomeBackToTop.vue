<template>
  <Transition name="back-to-top">
    <button
      v-if="visible"
      class="back-to-top"
      :aria-label="t('core.home.backToTop')"
      @click="scrollToTop"
    >
      <UpOutlined class="back-to-top-icon" />
    </button>
  </Transition>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { UpOutlined } from '@ant-design/icons-vue'
import { isInterfaceMotionActive } from '@/shared/utils/interfaceMotion'

defineOptions({ name: 'HomeBackToTop' })

const visible = ref(false)
const THRESHOLD = 300
let scrollContainer: Element | null = null

const checkScroll = () => {
  if (!scrollContainer) return
  visible.value = scrollContainer.scrollTop > THRESHOLD
}

const scrollToTop = () => {
  scrollContainer?.scrollTo({
    top: 0,
    behavior: isInterfaceMotionActive() ? 'smooth' : 'auto',
  })
}

onMounted(() => {
  scrollContainer = document.querySelector('.content-area')
  if (!scrollContainer) return
  scrollContainer.addEventListener('scroll', checkScroll, { passive: true })
  checkScroll()
})

onBeforeUnmount(() => {
  scrollContainer?.removeEventListener('scroll', checkScroll)
})
</script>

<style scoped>
.back-to-top {
  position: fixed;
  bottom: calc(24px + var(--app-tryon-dock-clearance, 0px));
  right: 24px;
  z-index: 100;
  width: 50px;
  height: 50px;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: var(--ant-color-primary);
  color: #fff;
  cursor: pointer;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.15);
  transition:
    background 0.2s,
    bottom 0.18s ease,
    transform 0.2s;
}

.back-to-top:hover {
  background: var(--ant-color-primary-hover);
  transform: translateY(-2px);
}

.back-to-top:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: 2px;
}

.back-to-top-icon {
  font-size: 16px;
}

.back-to-top-enter-active,
.back-to-top-leave-active {
  transition:
    opacity 0.3s ease,
    transform 0.3s ease;
}

.back-to-top-enter-from,
.back-to-top-leave-to {
  opacity: 0;
  transform: scale(0.8);
}
</style>
