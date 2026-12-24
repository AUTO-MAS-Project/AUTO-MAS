/** 按着拖：window 上听移动和松开，松开或被打断都只收一次尾。 */
export function trackPointer(move: (event: PointerEvent) => void, done?: () => void): () => void {
  const onMove = (event: PointerEvent) => {
    event.preventDefault()
    move(event)
  }
  const stop = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', stop)
    window.removeEventListener('pointercancel', stop)
    document.body.classList.remove('timeline-tracking')
    done?.()
  }
  // 拖的时候别把字选中
  document.body.classList.add('timeline-tracking')
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', stop)
  window.addEventListener('pointercancel', stop)
  return stop
}
