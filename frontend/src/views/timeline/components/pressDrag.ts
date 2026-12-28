const START_PX = 5
const EDGE_MS = 30
/** 手指按住这么久再挪才算拖，没按住的是在划 */
const HOLD_MS = 250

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
  /** 手指没按住就划走了 */
  swipe?(): void
  /** 没拖起来就松手 */
  click?(event: PointerEvent): void
}

/** 按下以后挪过 5 像素才算拖，手指还要先按住一会儿；Esc 取消；Shift、Alt 随时按随时变。 */
export function press(event: PointerEvent, actions: Press) {
  if (event.button !== 0 || !event.isPrimary) return
  const { clientX, clientY } = event
  let last = pointOf(event)
  let phase: 'waiting' | 'dragging' | 'refused' = 'waiting'
  let timer: ReturnType<typeof setInterval> | undefined

  const onMove = (next: PointerEvent) => {
    if (!next.isPrimary) return
    last = pointOf(next)
    if (phase === 'refused') return
    if (phase === 'waiting') {
      if (Math.hypot(next.clientX - clientX, next.clientY - clientY) < START_PX) return
      if (event.pointerType === 'touch' && next.timeStamp - event.timeStamp < HOLD_MS) {
        finish(false)
        return actions.swipe?.()
      }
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
  // 列表能用手指滚；拖起来以后不让浏览器再接手去滚。
  // 按着的那一行拖着时可能被筛掉，事件只有它自己收得到，不会再传到 window
  const { target } = event
  const onTouch = (touch: Event) => {
    if (phase === 'dragging' && touch.cancelable) touch.preventDefault()
  }
  // 手指按久了，安卓要出系统的菜单，会把这次按下收走，就拖不起来了
  const onMenu = (menu: Event) => {
    if (event.pointerType === 'touch') menu.preventDefault()
  }
  const finish = (ok: boolean, up?: PointerEvent) => {
    clearInterval(timer)
    target?.removeEventListener('touchmove', onTouch)
    window.removeEventListener('contextmenu', onMenu)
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
  const onUp = (up: PointerEvent) => up.isPrimary && finish(true, up)
  const onCancel = (cancel: PointerEvent) => cancel.isPrimary && finish(false)
  target?.addEventListener('touchmove', onTouch, { passive: false })
  window.addEventListener('contextmenu', onMenu)
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
  window.addEventListener('pointercancel', onCancel)
  window.addEventListener('keydown', onKey, true)
  window.addEventListener('keyup', onKey, true)
}
