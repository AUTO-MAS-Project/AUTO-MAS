import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { useBoardKeys } from './useBoardKeys'

/** 够用的输入框：只有 useBoardKeys 看的那几样 */
class Field {
  readOnly = false
  blur = vi.fn()
  constructor(
    public value = '',
    /** 它在哪个弹窗里 */
    private dialog = ''
  ) {}
  closest(selector: string) {
    if (selector.startsWith('input')) return this
    return this.dialog && !selector.includes(`:not(${this.dialog})`) ? this : null
  }
}

const handlers: Record<string, (event: object) => void> = {}
const ctx = { undo: vi.fn(), redo: vi.fn() }
const press = (target: object, key: string, shiftKey = false) =>
  handlers.keydown({ target, key, shiftKey, ctrlKey: true, preventDefault: vi.fn() })

beforeEach(() => {
  vi.stubGlobal('HTMLInputElement', Field)
  vi.stubGlobal('window', {
    addEventListener: (type: string, run: (event: object) => void) => (handlers[type] = run),
    removeEventListener: vi.fn(),
  })
  useBoardKeys(ctx as never, {} as never, { t: String } as never, vi.fn()).listen(true)
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it('选过下拉、光标进了框还没改字，撤销的是安排；改过字的留给输入框', () => {
  const select = new Field('')
  select.readOnly = true
  press(select, 'z')
  expect(ctx.undo).toHaveBeenCalledTimes(1)

  const time = new Field('15:00')
  handlers.focusin({ target: time })
  press(time, 'z')
  expect(ctx.undo).toHaveBeenCalledTimes(2)
  expect(time.blur).toHaveBeenCalledOnce()
  press(time, 'z', true)
  press(time, 'y')
  expect(ctx.redo).toHaveBeenCalledTimes(2)

  time.value = '16:00'
  press(time, 'z')
  expect(ctx.undo).toHaveBeenCalledTimes(2)
})

it('右键设置里也能撤销，别的弹窗里不行', () => {
  press(new Field('', '.timeline-clip-menu'), 'z')
  expect(ctx.undo).not.toHaveBeenCalled()
  const inMenu = new Field('', '.timeline-clip-menu')
  handlers.focusin({ target: inMenu })
  press(inMenu, 'z')
  expect(ctx.undo).toHaveBeenCalledOnce()
  const inModal = new Field('', '.ant-modal')
  handlers.focusin({ target: inModal })
  press(inModal, 'z')
  expect(ctx.undo).toHaveBeenCalledOnce()
})
