import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { press } from './pressDrag'

/** 第几毫秒、挪到哪；默认是第一根手指 */
function pointer(type: string, at: number, x: number, more: Partial<PointerEvent> = {}) {
  const event = new Event(type, { cancelable: true })
  const fields = { button: 0, isPrimary: true, pointerType: 'touch', clientX: x, clientY: 0 }
  Object.defineProperty(event, 'timeStamp', { value: at })
  return Object.assign(event, fields, more) as unknown as PointerEvent
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('window', new EventTarget())
  vi.stubGlobal('document', { body: { classList: { add() {}, remove() {} } } })
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function setup(more: Partial<PointerEvent> = {}) {
  const calls: string[] = []
  const note = (name: string) => () => void calls.push(name)
  press(pointer('pointerdown', 0, 0, more), {
    start: () => (calls.push('start'), true),
    move: note('move'),
    end: ok => calls.push(ok ? 'drop' : 'cancel'),
    swipe: note('swipe'),
    click: note('click'),
  })
  const send = (type: string, at: number, x: number, extra: Partial<PointerEvent> = {}) => {
    const event = pointer(type, at, x, { ...more, ...extra })
    window.dispatchEvent(event)
    return event
  }
  return { calls, send }
}

it('手指一碰就划走的不算拖，也不算点；按住一会儿再挪才拖得动', () => {
  const quick = setup()
  quick.send('pointermove', 120, 30)
  quick.send('pointermove', 400, 60)
  quick.send('pointerup', 420, 60)
  expect(quick.calls).toEqual(['swipe'])

  const held = setup()
  held.send('pointermove', 260, 30)
  held.send('pointerup', 400, 30)
  expect(held.calls).toEqual(['start', 'move', 'drop'])

  const tap = setup()
  tap.send('pointerup', 80, 2)
  expect(tap.calls).toEqual(['click'])
})

it('鼠标不用按住，一挪就拖', () => {
  const { calls, send } = setup({ pointerType: 'mouse' })
  send('pointermove', 20, 30)
  send('pointerup', 40, 30)
  expect(calls).toEqual(['start', 'move', 'drop'])
})

it('拖起来以后浏览器不再滚列表，没拖的照样能滚', () => {
  const { send } = setup()
  expect(send('touchmove', 200, 2).defaultPrevented).toBe(false)
  send('pointermove', 300, 30)
  expect(send('touchmove', 310, 30).defaultPrevented).toBe(true)
  send('pointerup', 400, 30)
  expect(send('touchmove', 410, 30).defaultPrevented).toBe(false)
})

it('只认第一根手指', () => {
  const { calls, send } = setup()
  send('pointermove', 300, 30)
  send('pointermove', 310, 300, { isPrimary: false })
  send('pointerup', 320, 300, { isPrimary: false })
  expect(calls).toEqual(['start', 'move'])
  send('pointerup', 400, 30)
  expect(calls.at(-1)).toBe('drop')
})
