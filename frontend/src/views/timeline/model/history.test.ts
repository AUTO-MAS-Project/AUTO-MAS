import { describe, expect, it } from 'vite-plus/test'
import { createHistory } from './history'

function setup() {
  let time = 0
  const history = createHistory<string>({ clock: () => time })
  const push = (before: string, after: string, key?: string) => history.push({ before, after }, key)
  return { history, push, wait: (ms: number) => (time += ms) }
}

describe('撤销', () => {
  it('一步步撤回再重做，每步都带着改前、改后', () => {
    const { history, push } = setup()
    push('a', 'b')
    push('b', 'c')
    expect(history.undo()).toEqual({ before: 'b', after: 'c' })
    expect(history.undo()).toEqual({ before: 'a', after: 'b' })
    expect(history.undo()).toBeNull()
    expect([history.canUndo, history.canRedo]).toEqual([false, true])
    expect(history.redo()?.after).toBe('b')
    expect(history.redo()?.after).toBe('c')
    expect(history.canRedo).toBe(false)
  })

  it('撤回以后再改，就没有重做了', () => {
    const { history, push } = setup()
    push('a', 'b')
    history.undo()
    push('a', 'x')
    expect(history.redo()).toBeNull()
  })

  it('同一个 key 800 毫秒内连着改只算一步，停久了、换了 key、没给 key 都另算', () => {
    const steps = (keys: (string | undefined)[], waits: number[]) => {
      const { history, push, wait } = setup()
      keys.forEach((key, i) => (wait(waits[i]), push(String(i), String(i + 1), key)))
      const spans = []
      for (let step = history.undo(); step; step = history.undo())
        spans.push(step.before + step.after)
      return spans
    }
    // 每按一下都重新数 800 毫秒
    expect(steps(['move', 'move', 'move'], [0, 700, 700])).toEqual(['03'])
    expect(steps(['move', 'move'], [0, 900])).toEqual(['12', '01'])
    expect(steps(['move', 'other'], [0, 0])).toEqual(['12', '01'])
    expect(steps([undefined, undefined], [0, 0])).toEqual(['12', '01'])
  })

  it('撤过一次马上再改同一处，要另记一步', () => {
    const { history, push } = setup()
    push('a', 'b', 'move')
    push('b', 'c', 'other')
    history.undo()
    push('b', 'd', 'other')
    expect(history.undo()).toEqual({ before: 'b', after: 'd' })
  })

  it('最多记 80 步，丢最早的', () => {
    const { history, push } = setup()
    for (let i = 0; i < 100; i++) push(String(i), String(i + 1))
    let last = ''
    for (let step = history.undo(); step; step = history.undo()) last = step.before
    expect(last).toBe('20')
  })

  it('换 id、换基准日时，撤销和重做里的两份都改', () => {
    const { history, push } = setup()
    push('a', 'b')
    push('b', 'c')
    history.undo()
    history.rewrite(state => state + '+')
    expect(history.redo()).toEqual({ before: 'b+', after: 'c+' })
    history.undo()
    expect(history.undo()).toEqual({ before: 'a+', after: 'b+' })
  })

  it('没存进去的那步退回来，撤销里不留', () => {
    const { history, push } = setup()
    push('a', 'b')
    const back = history.mark()
    push('b', 'c')
    back()
    expect(history.undo()).toEqual({ before: 'a', after: 'b' })
  })
})
