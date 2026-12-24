import { computed, onUnmounted, ref, type Ref } from 'vue'
import { usePerformanceStore } from '@/host/appearance/performance'

/** 首页模块可滚出视口或因侧栏改变尺寸。窗口 resize 另用于捕捉跨屏的像素比变化。 */
export function useSatelliteViewport(
  container: Ref<HTMLElement | null>,
  handleResize: () => void,
  refresh: () => void
) {
  const performanceStore = usePerformanceStore()
  const inViewport = ref(true)
  const suspended = computed(() => performanceStore.isBackgrounded || !inViewport.value)
  const visibility = new IntersectionObserver(entries => {
    inViewport.value = entries[entries.length - 1].isIntersecting
  })
  const size = new ResizeObserver(handleResize)

  // 配置和持久化历史不通过 task.* 推送。可见时立即同步一次，再每十秒刷新。
  let timer: ReturnType<typeof setInterval> | null = null
  function startStatusPolling() {
    if (suspended.value || timer !== null) return
    void refresh()
    timer = setInterval(() => void refresh(), 10000)
  }
  function stopStatusPolling() {
    if (timer === null) return
    clearInterval(timer)
    timer = null
  }

  function observe() {
    if (!container.value) return
    visibility.observe(container.value)
    size.observe(container.value)
    window.addEventListener('resize', handleResize)
  }
  onUnmounted(() => {
    visibility.disconnect()
    size.disconnect()
    window.removeEventListener('resize', handleResize)
  })
  return { suspended, observe, startStatusPolling, stopStatusPolling }
}
