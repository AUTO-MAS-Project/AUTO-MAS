import { describe, expect, it } from 'vite-plus/test'
import {
  at,
  except,
  file,
  item,
  live,
  liveItem,
  loop,
  plan,
  project,
  queue,
  running,
  slot,
  task,
  waiting as queued,
} from './testKit'

const NOW = at(17)
const timed = (id: string, lane: string, hour: number, minute: number, estimate = 30, more = {}) =>
  queue(id, [item(id, lane, estimate)], { slots: [slot(hour, minute)], ...more })

// app/core/timeline/run_wait.py
describe('前台和会话到点时排队等', () => {
  it('上面还有没跑完的，跑完马上开，写明等谁', () => {
    for (const lane of ['main', 'desktop', 'user:g']) {
      const [a, b] = [timed('a', lane, 18, 0), timed('b', lane, 18, 10)]
      const shown = { ...plan(a, b), lanes: [{ id: lane, kind: 'desktop' as const, name: '' }] }
      expect(project(shown, live(NOW)).of('b')[0]).toMatchObject({
        due: at(18, 10),
        start: at(18, 30),
        occurrence: at(18, 10),
        blockedBy: { scriptId: 'a', lane },
      })
    }
    const other = project(plan(timed('a', 'main', 18, 0), timed('b', 'user:g', 18, 10)), live(NOW))
    expect(other.starts('b')).toEqual([at(18, 10)])
  })

  it('按原定时刻先后开；同一分钟到的也一个一个开', () => {
    const { starts } = project(
      plan(
        timed('a', 'main', 18, 0),
        timed('late', 'main', 18, 20, 5),
        timed('early', 'main', 18, 10, 5),
        timed('x', 'user:g', 19, 0),
        timed('y', 'user:g', 19, 0)
      ),
      live(NOW)
    )
    expect([starts('early'), starts('late')]).toEqual([[at(18, 30)], [at(18, 35)]])
    expect([starts('x'), starts('y')]).toEqual([[at(19)], [at(19, 30)]])
  })

  it('整条先等着：后面几项要用的桌面有人占，第一项也不开；先到的没开，后面的不能插队', () => {
    const mixed = queue('m', [item('m1', 'bg:1', 10), item('m2', 'main', 10)], {
      slots: [slot(18, 5)],
    })
    const { starts } = project(
      plan(timed('a', 'user:g', 18, 0), timed('b', 'main', 18, 0, 60), mixed, {
        ...timed('c', 'main', 18, 10, 5),
      }),
      live(NOW)
    )
    expect([starts('m1'), starts('m2'), starts('c')]).toEqual([
      [at(19)],
      [at(19, 10)],
      [at(19, 20)],
    ])
  })

  // _task_lanes：从正跑着的那一项往后看，轮到下一项前一项才让出来
  it('前一条轮到别的行了，这一行就让出来；这天不跑的不占', () => {
    const chain = queue('q', [item('a', 'main', 20), item('b', 'bg:1', 40)], { slots: [slot(18)] })
    expect(project(plan(chain, timed('c', 'main', 18, 5)), live(NOW)).starts('c')).toEqual([
      at(18, 20),
    ])
    const off = queue('q', [item('a', 'bg:1', 20), item('b', 'main', 40, { days: except(2) })], {
      slots: [slot(18)],
    })
    expect(project(plan(off, timed('c', 'main', 18, 5)), live(NOW)).starts('c')).toEqual([
      at(18, 5),
    ])
  })

  it('运行后脚本跑着的时候，最后那一行还占着', () => {
    const one = queue('q', [item('a', 'main', 20), file('q', 'after')], { slots: [slot(18)] })
    const other = timed('b', 'main', 18, 5)
    expect(project(plan(one, other), live(NOW)).starts('b')).toEqual([at(18, 25)])
    // 打开页面时托管已经跑完，也一样
    const done = liveItem('a', 'main', 20, { state: 'done', start: at(18), end: at(18, 20) })
    const after = {
      itemId: 'q/after',
      scriptId: null,
      file: 'after.bat',
      state: 'running' as const,
    }
    const now = live(at(18, 21), {
      tasks: [task('q', at(18), [done, liveItem('', 'bg:1', 5, { ...after, start: at(18, 20) })])],
      waiting: [queued('b', at(18, 5))],
    })
    expect(project(plan(one, other), now).starts('b')[0]).toBe(at(18, 25))
  })

  it('手动点的照样一起跑，但占着地方；单独跑的托管也算', () => {
    const tasks = [
      task('q', at(16, 50), [running('a', 'main', 30, at(16, 50))], { trigger: 'manual' }),
      task(null, at(16, 55), [running('z', 'main', 40, at(16, 55))]),
    ]
    const { of } = project(plan(timed('b', 'main', 17, 5)), live(NOW, { tasks }))
    expect(of('a')[0].start).toBe(at(16, 50))
    expect(of('b')[0]).toMatchObject({ start: at(17, 35), blockedBy: { scriptId: 'z' } })
  })

  it('循环在这几行上不会攒：等到了才算受理，从那一刻往后数', () => {
    const one = queue('q', [item('a', 'main', 30)], { loop: loop(20) })
    const { of } = project(plan(one), live(NOW), at(18, 30))
    expect(of('a').map(({ due, start }) => [due, start])).toEqual([
      [at(17, 20), at(17, 20)],
      [at(17, 40), at(17, 50)],
      [at(18, 10), at(18, 20)],
    ])
  })

  // _RunWait._merge
  it('排着的时候又到点，并成一次；循环从那一刻重新数', () => {
    const twice = queue('b', [item('b', 'main', 5)], {
      slots: [slot(18, 10), slot(18, 20)],
      loop: loop(100, at(18, 40)),
    })
    const { of } = project(plan(timed('a', 'main', 18, 0, 60), twice), live(NOW), at(20, 30))
    expect(of('b').map(({ due, start }) => [due, start])).toEqual([
      [at(18, 10), at(19)],
      [at(20, 20), at(20, 20)],
    ])
  })
  it('前一条要关机的，等排着的也跑完再关', () => {
    const { of } = project(
      plan(timed('a', 'main', 18, 0, 30, { power: 'Shutdown' }), timed('b', 'main', 18, 10)),
      live(NOW)
    )
    expect(of('b')[0].start).toBe(at(18, 30))
    expect(of('Shutdown')[0]).toMatchObject({ due: at(18, 30), start: at(19) })
  })
})

describe('现在就在排着的', () => {
  const busy = task('a', at(16, 40), [running('a', 'main', 40, at(16, 40))])
  const waiting = [queued('b', at(16, 50))]

  it('写成在等，后面几项还是计划；认得出是哪个定时', () => {
    const b = queue('b', [item('b', 'main', 5), item('c', 'main', 5)], { slots: [slot(16, 50)] })
    const { of } = project(plan(b), live(NOW, { tasks: [busy], waiting }))
    expect(of('b')[0]).toMatchObject({
      state: 'waiting',
      taskId: null,
      waitingId: 'w-b',
      trigger: 'timed',
      slotId: 's16:50',
      due: at(16, 50),
      start: at(17, 20),
      blockedBy: { scriptId: 'a', lane: 'main' },
    })
    expect(of('c')[0]).toMatchObject({ state: 'plan', start: at(17, 25) })
  })

  it('同一钟点排了几个日子的，认的是今天那个', () => {
    // 今天是第 2 天，周三
    const on = (id: string, weekday: number) => ({
      ...slot(16, 50),
      id,
      days: Array.from({ length: 7 }, (_, day) => day === weekday),
    })
    const once = (id: string, day: number) => ({ ...slot(16, 50), id, once: day })
    const idOf = (...slots: ReturnType<typeof on>[]) => {
      const b = queue('b', [item('b', 'main', 5)], { slots })
      return project(plan(b), live(NOW, { tasks: [busy], waiting })).of('b')[0].slotId
    }
    expect(idOf(on('周四', 3), on('周三', 2))).toBe('周三')
    expect(idOf(once('明天', 1), once('今天', 0))).toBe('今天')
  })

  it('循环的不会又到点一次；推到头还没开的也看得见在等谁', () => {
    const b = queue('b', [item('b', 'main', 5)], { loop: loop(30, at(17, 5)) })
    const cycle = [queued('b', at(16, 50), { kind: 'cycle' })]
    const state = live(NOW, { tasks: [busy], waiting: cycle })
    expect(
      project(plan(b), state, at(18))
        .of('b')
        .map(run => run.start)
    ).toEqual([at(17, 20), at(17, 50)])
    expect(project(plan(b), state, at(17, 10)).of('b')).toMatchObject([
      { state: 'waiting', start: null, blockedBy: { scriptId: 'a' } },
    ])
  })
})

describe('手动点了开始，先排着的', () => {
  const busy = task('a', at(16, 40), [running('a', 'main', 40, at(16, 40))])
  const manual = { kind: 'manual' as const, id: 'w' }

  it('直接跑托管的，画在它那一行，写明等谁', () => {
    const items = [liveItem('z', 'main', 10, { itemId: null })]
    const one = queued(null, at(16, 59), { ...manual, items })
    const { runs } = project(plan(), live(NOW, { tasks: [busy], waiting: [one] }))
    expect(runs[1]).toMatchObject({
      state: 'waiting',
      waitingId: 'w',
      queueId: null,
      scriptId: 'z',
      trigger: 'manual',
      due: at(16, 59),
      start: at(17, 20),
      blockedBy: { scriptId: 'a' },
    })
  })

  // request 每次另起一个编号：队列自己到点的不和它并
  it('从队列里挑了几项的只排那几项；同一条队列到点的另外排', () => {
    const b = queue('b', [item('b', 'main', 5), item('c', 'main', 5)], { slots: [slot(17, 10)] })
    const one = queued('b', at(16, 50), { ...manual, items: [liveItem('c', 'main', 5)] })
    const { of } = project(plan(b), live(NOW, { tasks: [busy], waiting: [one] }))
    expect(of('c').map(({ trigger, start }) => [trigger, start])).toEqual([
      ['manual', at(17, 20)],
      ['timed', at(17, 30)],
    ])
    expect(of('b').map(({ start }) => start)).toEqual([at(17, 25)])
  })
})

// app/core/game_manager.py 的 subscribe：没开并行的共用一个闸门
describe('没开「允许并行托管」的', () => {
  const takesTurns = (id: string) => id !== 'c'

  it('不管在哪一行都一个个来，写明等谁；开了的照样一起跑', () => {
    const { of } = project(
      plan(
        timed('a', 'main', 18, 0),
        timed('b', 'emu:1', 18, 10),
        timed('c', 'emu:2', 18, 10),
        timed('d', 'bg:1', 18, 20, 5)
      ),
      live(NOW),
      at(24),
      { takesTurns }
    )
    expect(of('b')[0]).toMatchObject({
      due: at(18, 10),
      start: at(18, 30),
      blockedBy: { scriptId: 'a', lane: 'main' },
    })
    expect(of('c')[0].start).toBe(at(18, 10))
    expect(of('d')[0]).toMatchObject({ start: at(19), blockedBy: { scriptId: 'b' } })
  })
})
