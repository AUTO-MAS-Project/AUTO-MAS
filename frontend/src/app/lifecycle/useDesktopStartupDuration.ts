import { onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'

/** 领取主进程的一次性启动结果，窗口显示前只报告就绪，不开始展示计时。 */
export function useDesktopStartupDuration(usable: Readonly<Ref<boolean>>) {
  const seconds = ref<string | null>(null)
  let mounted = false
  let unsubscribe: (() => void) | undefined

  async function request(visible: boolean) {
    if (!mounted || !usable.value || seconds.value !== null) return
    // 提示失败不影响进入，也不阻塞原本的初始化链。
    const received = await window.electronAPI?.desktopStartupDuration?.(visible)?.catch(() => null)
    if (mounted && usable.value && typeof received === 'string') seconds.value = received
  }

  onMounted(() => {
    mounted = true
    // 托盘启动时不能仅依赖 DOM 的初始 visibilityState。
    unsubscribe = window.electronAPI?.onWindowActivityChange?.(activity => {
      if (activity === 'visible') void request(true)
    })
    void request(!document.hidden)
  })
  watch(
    usable,
    ready => {
      if (ready) void request(!document.hidden)
    },
    { flush: 'post' }
  )
  onBeforeUnmount(() => {
    mounted = false
    unsubscribe?.()
  })
  return seconds
}
