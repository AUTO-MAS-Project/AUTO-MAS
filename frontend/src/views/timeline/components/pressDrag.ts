const START_PX = 5
const EDGE_MS = 30

export interface Point {
  clientX: number
  clientY: number
  altKey: boolean
  shiftKey: boolean
}

export const pointOf = ({ clientX, clientY, altKey, shiftKey }: Point): Point => ({
  clientX,
  clientY,
  altKey,
  shiftKey,
})

/** 拖完在原处松手也会来一个 click，吃掉它，不然又当成点了一下。 */
function swallowClick() {
  const stop = (event: MouseEvent) => event.stopPropagation()
  window.addEventListener('click', stop, { capture: true, once: true })
  setTimeout(() => window.removeEventListener('click', stop, { capture: true }), 0)
}

export interface Press {
  start(point: Point): boolean
  move(point: Point): void
  /** ok = 正常松手，不是取消 */
  end(ok: boolean): void
  /** 靠边滚动，交回滚了没有 */
  scroll?(point: Point): boolean
  /** 没拖起来就松手 */
  click?(event: PointerEvent): void
}

/** 按下以后挪过 5 像素才算拖；Esc 取消；Shift、Alt 随时按随时变。 */
export function press(event: PointerEvent, actions: Press) {
  if (event.button !== 0) return
  const { clientX, clientY } = event
  let last = pointOf(event)
  let phase: 'waiting' | 'dragging' | 'refused' = 'waiting'
  let timer: ReturnType<typeof setInterval> | undefined

  const onMove = (next: PointerEvent) => {
    last = pointOf(next)
    if (phase === 'refused') return
    if (phase === 'waiting') {
      if (Math.hypot(next.clientX - clientX, next.clientY - clientY) < START_PX) return
      phase = actions.start(last) ? 'dragging' : 'refused'
      if (phase === 'refused') return
      document.body.classList.add('timeline-dragging')
      timer = setInterval(() => actions.scroll?.(last) && actions.move(last), EDGE_MS)
    }
    next.preventDefault()
    actions.move(last)
  }
  const onKey = (key: KeyboardEvent) => {
    if (phase !== 'dragging') return
    if (key.key === 'Escape' && key.type === 'keydown') {
      key.preventDefault()
      key.stopPropagation()
      finish(false)
    } else if (key.key === 'Shift' || key.key === 'Alt') {
      key.preventDefault()
      last = { ...last, altKey: key.altKey, shiftKey: key.shiftKey }
      actions.move(last)
    }
  }
  const finish = (ok: boolean, up?: PointerEvent) => {
    clearInterval(timer)
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
    window.removeEventListener('pointercancel', onCancel)
    window.removeEventListener('keydown', onKey, true)
    window.removeEventListener('keyup', onKey, true)
    document.body.classList.remove('timeline-dragging')
    if (phase === 'dragging') {
      if (ok) swallowClick()
      actions.end(ok)
    } else if (phase === 'waiting' && up) actions.click?.(up)
  }
  const onUp = (up: PointerEvent) => finish(true, up)
  const onCancel = () => finish(false)
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
  window.addEventListener('pointercancel', onCancel)
  window.addEventListener('keydown', onKey, true)
  window.addEventListener('keyup', onKey, true)
}
