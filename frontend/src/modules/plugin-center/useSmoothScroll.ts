import { nextTick, onBeforeUnmount, watch, type Ref, type WatchSource } from 'vue'

const SCROLL_KEYS = new Set(['PageDown', 'PageUp', 'Home', 'End', 'ArrowDown', 'ArrowUp', ' '])

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value))

const canAnimate = () =>
  typeof requestAnimationFrame === 'function' && typeof performance !== 'undefined'

/**
 * 插件中心滚动容器的平滑滚轮：把每个滚轮增量累加成目标位置，
 * 再用逐帧缓动推进 scrollTop，避免一格格直接跳过去；滚轮连续滚动时目标位置会自然叠加。
 */
export function useSmoothScroll(surface: Ref<HTMLElement | null>, resetKey?: WatchSource<unknown>) {
  let targetTop = 0
  let frame = 0
  let lastFrameTime = 0
  let bound: HTMLElement | null = null

  const maxScroll = (el: HTMLElement) => Math.max(0, el.scrollHeight - el.clientHeight)

  const stop = (sync: boolean) => {
    if (frame) {
      cancelAnimationFrame(frame)
      frame = 0
    }
    if (sync && bound) targetTop = bound.scrollTop
  }

  const tick = (now: number) => {
    const el = bound
    if (!el) {
      frame = 0
      return
    }
    const dt = Math.max(8, Math.min(48, now - lastFrameTime || 16))
    lastFrameTime = now
    targetTop = clamp(targetTop, 0, maxScroll(el))
    const current = el.scrollTop
    const diff = targetTop - current
    if (Math.abs(diff) < 0.5) {
      el.scrollTop = targetTop
      frame = 0
      return
    }
    // 指数阻尼缓动：距离越远每帧移动越多，接近目标时自然减速停住。
    const ease = 1 - Math.exp(-dt / 75)
    el.scrollTop = current + diff * ease
    const applied = el.scrollTop
    // 浏览器会按物理像素量化 scrollTop；步长小于 1px 时赋值可能不生效，直接落到目标。
    if (applied === current || Math.abs(targetTop - applied) < 0.5) {
      el.scrollTop = targetTop
      frame = 0
      return
    }
    frame = requestAnimationFrame(tick)
  }

  const start = (el: HTMLElement) => {
    if (frame || typeof requestAnimationFrame !== 'function') return
    targetTop = el.scrollTop
    lastFrameTime = performance.now()
    frame = requestAnimationFrame(tick)
  }

  const wheelDelta = (event: WheelEvent, el: HTMLElement) => {
    if (event.deltaMode === 1) return event.deltaY * 16
    if (event.deltaMode === 2) return event.deltaY * el.clientHeight
    return event.deltaY
  }

  const onWheel = (event: WheelEvent) => {
    const el = bound
    if (!el || event.ctrlKey || event.metaKey || event.deltaY === 0) return
    // 横向手势交给原生处理，只接管纵向滚动。
    if (Math.abs(event.deltaY) < Math.abs(event.deltaX)) return
    const max = maxScroll(el)
    if (max <= 0) return
    const delta = wheelDelta(event, el)
    if (!delta) return
    event.preventDefault()
    if (!canAnimate()) {
      stop(false)
      el.scrollTop = clamp(el.scrollTop + delta, 0, max)
      targetTop = el.scrollTop
      return
    }
    if (!frame) start(el)
    targetTop = clamp(targetTop + delta, 0, max)
  }

  const onPointerDown = (event: PointerEvent) => {
    // 点中滚动条时立即交回原生拖动，避免动画把位置拉回去。
    if (event.target === bound) stop(true)
  }

  const onKeyDown = (event: KeyboardEvent) => {
    if (SCROLL_KEYS.has(event.key)) stop(true)
  }

  const unbind = () => {
    if (!bound) return
    bound.removeEventListener('wheel', onWheel)
    bound.removeEventListener('pointerdown', onPointerDown)
    bound.removeEventListener('keydown', onKeyDown)
    stop(false)
    bound = null
  }

  const bind = (el: HTMLElement | null) => {
    if (el === bound) return
    unbind()
    if (!el || typeof el.addEventListener !== 'function') return
    bound = el
    targetTop = el.scrollTop
    el.addEventListener('wheel', onWheel, { passive: false })
    el.addEventListener('pointerdown', onPointerDown)
    el.addEventListener('keydown', onKeyDown)
  }

  watch(surface, el => bind(el), { immediate: true, flush: 'post' })

  if (resetKey) {
    watch(
      resetKey,
      async () => {
        await nextTick()
        const el = bound
        if (!el) return
        if (!canAnimate() || maxScroll(el) <= 0) {
          stop(false)
          el.scrollTop = 0
          targetTop = 0
          return
        }
        start(el)
        targetTop = 0
      },
      { flush: 'post' }
    )
  }

  onBeforeUnmount(unbind)
}
