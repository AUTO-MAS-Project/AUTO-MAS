import { onScopeDispose } from 'vue'

type Bounds = { x: number; y: number; width: number; height: number }

export function useSessionPreviewBounds<T extends Bounds>(
  viewport: () => HTMLElement | undefined,
  measure: (rect: DOMRect) => T,
  send: (bounds: T) => void | Promise<void>
) {
  let frame: number | undefined
  let last: T | undefined

  function sync(force = false) {
    const element = viewport()
    if (!element) return
    const bounds = measure(element.getBoundingClientRect())
    if (bounds.width < 1 || bounds.height < 1) return
    if (!force && JSON.stringify(last) === JSON.stringify(bounds)) return
    last = bounds
    // 旧请求失败时不能清掉后续已上报的位置。
    send(bounds)?.catch(() => {
      if (last === bounds) last = undefined
    })
  }

  function reportBounds() {
    if (frame !== undefined) return
    frame = requestAnimationFrame(() => {
      frame = undefined
      sync()
    })
  }

  onScopeDispose(() => {
    if (frame !== undefined) cancelAnimationFrame(frame)
  })

  return { reportBounds, syncBoundsNow: () => sync(true) }
}
