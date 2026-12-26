import { describe, expect, it } from 'vite-plus/test'
import { MAX_ROUNDS } from './rounds'
import {
  at,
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
} from './testKit'

const NOW = at(17)

// app/core/timeline/run_follow.py
describe('隔几分钟', () => {
  const front = (more = {}) => queue('q', [item('a', 'emu:1', 20)], { slots: [slot(18)], ...more })
  const behind = (minutes = 10, more = {}) =>
    queue('p', [item('b', 'emu:1', 5)], { follow: { queueId: 'q', minutes }, ...more })

  it('前一条整条跑完，过几分钟才开；一次跑完开一次', () => {
    const { of, starts } = project(
      plan(behind(), front({ slots: [slot(18), slot(20)] })),
      live(NOW)
    )
    expect(starts('b')).toEqual([at(18, 30), at(20, 30)])
    expect(of('b')[0]).toMatchObject({ trigger: 'cycle', followFrom: at(18, 20), loopFrom: null })
  })

  it('一条接一条', () => {
    const third = queue('r', [item('c', 'main', 5)], { follow: { queueId: 'p', minutes: 1 } })
    expect(project(plan(front(), behind(), third), live(NOW)).starts('c')).toEqual([at(18, 36)])
  })

  it('不管前一条是怎么跑起来的；正跑着的按它跑完算', () => {
    const now = live(at(18, 5), {
      tasks: [task('q', at(18), [running('a', 'emu:1', 20, at(18))], { trigger: 'manual' })],
    })
    // 前一条停用着也一样
    const quiet = front({ paused: true })
    expect(project(plan(quiet, behind()), now).starts('b')).toEqual([at(18, 30)])
  })

  it('手动停掉的不算跑完', () => {
    const items = [liveItem('a', 'emu:1', 20, { state: 'stopped', start: at(16), end: at(16, 30) })]
    const stopped = live(NOW, { tasks: [task('q', at(16), items)] })
    expect(project(plan(front({ slots: [] }), behind()), stopped).starts('b')).toEqual([])
  })

  it('已经跑完、排好了几点开的，按排好的来；自己停用了就不开', () => {
    const due = live(NOW, { followDue: { p: at(17, 8) } })
    const { of } = project(plan(front(), behind()), due)
    expect(of('b')[0]).toMatchObject({ start: at(17, 8), followFrom: at(16, 58) })
    expect(project(plan(front(), behind(10, { paused: true })), due).of('b')).toEqual([])
  })

  it('还没开，前一条又跑完一次，重新数', () => {
    const twice = front({ slots: [slot(18), slot(18, 25)] })
    expect(project(plan(twice, behind(30)), live(NOW)).starts('b')).toEqual([at(19, 15)])
  })

  // run_wait.postpone_power
  it('前一条要关机的，隔着的那几分钟里不关，等后面的也跑完', () => {
    const { of, gaps } = project(plan(front({ power: 'Shutdown' }), behind()), live(NOW))
    expect(of('b')[0].start).toBe(at(18, 30))
    expect(of('Shutdown')[0].start).toBe(at(18, 35))
    expect(gaps).toEqual([{ from: at(18, 36), until: null }])
  })

  it('接成一圈的也不会没完没了', () => {
    const [a, b] = ['a', 'b'].map((id, i, all) =>
      queue(id, [item(id, 'bg:1', 1)], { follow: { queueId: all[1 - i], minutes: 1 } })
    )
    const { of } = project(plan(a, b), live(0, { followDue: { a: 5 } }), at(24, 0, 13))
    expect(of('a')).toHaveLength(MAX_ROUNDS)
  })
})

describe('从跑完算起的循环', () => {
  const finish = (every: number, next: number | null = null, estimate = 30, more = {}) =>
    queue('q', [item('a', 'emu:1', estimate)], { loop: loop(every, next, 'finish'), ...more })

  it('间隔比一轮短也不会攒，跑完满 N 分钟再来', () => {
    const { of } = project(plan(finish(10, at(18))), live(NOW), at(19, 30))
    expect(of('a').map(({ due, start, loopFrom }) => [due, start, loopFrom])).toEqual([
      [at(18), at(18), null],
      [at(18, 40), at(18, 40), at(18, 30)],
      [at(19, 20), at(19, 20), at(19, 10)],
    ])
  })

  it('定时跑的那次也算，跑完重新数', () => {
    const one = finish(60, at(18, 10), 30, { slots: [slot(18)] })
    expect(project(plan(one), live(NOW), at(20)).starts('a')).toEqual([at(18), at(19, 30)])
  })

  // _hold 跑着的时候一直把下次推在十分钟以内；离得更远的是用户自己挪的，跑完不盖掉
  it('正跑着，用户又挪了下次的，跑完还是那一刻', () => {
    const now = (more = {}) =>
      live(at(17, 5), {
        tasks: [task('q', NOW, [running('a', 'emu:1', 30, NOW)], { trigger: 'cycle', ...more })],
        lastCycle: { q: NOW },
      })
    const starts = (next: number) =>
      project(plan(finish(60, next)), now(), at(20, 10))
        .starts('a')
        .slice(1)
    expect(starts(at(17, 14))).toEqual([at(18, 30), at(20)])
    expect(starts(at(19))).toEqual([at(19)])
  })
})
