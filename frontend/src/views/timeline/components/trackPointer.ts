/** 按着拖：window 上听移动和松开，松开或被打断都只收一次尾。只跟第一根手指。 */
export function trackPointer(move: (event: PointerEvent) => void, done?: () => void): () => void {
  const onMove = (event: PointerEvent) => {
    if (!event.isPrimary) return
    event.preventDefault()
    move(event)
  }
  const onEnd = (event: PointerEvent) => event.isPrimary && stop()
  const stop = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onEnd)
    window.removeEventListener('pointercancel', onEnd)
    document.body.classList.remove('timeline-tracking')
    done?.()
  }
  // 拖的时候别把字选中
  document.body.classList.add('timeline-tracking')
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onEnd)
  window.addEventListener('pointercancel', onEnd)
  return stop
}
