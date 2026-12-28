import { describe, expect, it } from 'vite-plus/test'
import {
  at,
  except,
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

const NOW = at(17, 24)

describe('正在跑的', () => {
  const daily = queue('q', [item('a', 'emu:1', 28), item('b', 'emu:1', 41)], {
    slots: [slot(17)],
  })

  it('按预计收尾，没轮到的几项接着推', () => {
    const { runs } = project(
      plan(daily),
      live(NOW, {
        tasks: [task('q', at(17), [running('a', 'emu:1', 28, at(17)), liveItem('b', 'emu:1', 41)])],
      })
    )
    expect(runs.map(({ state, start, end }) => [state, start, end])).toEqual([
      ['running', at(17), at(17, 28)],
      ['next', at(17, 28), at(18, 9)],
    ])
    expect(runs[1]).toMatchObject({ taskId: 't-q', occurrence: at(17), index: 1, count: 2 })
  })

  it('排过队的，还在跑的和没轮到的都写着原定几点', () => {
    const late = task('q', at(17), [running('a', 'emu:1', 28, at(17)), liveItem('b', 'emu:1', 41)])
    late.round.planned = at(16, 50)
    const { runs } = project(plan(daily), live(NOW, { tasks: [late] }))
    expect(runs.map(({ planned, occurrence }) => [planned, occurrence])).toEqual(
      Array(2).fill([at(16, 50), at(17)])
    )
  })

  it('超过预计的按再 1 分钟就完推', () => {
    const { of } = project(
      plan(),
      live(NOW, { tasks: [task('q', at(16), [running('a', 'emu:1', 28, at(16))])] })
    )
    expect(of('a')[0].end).toBe(NOW + 1)
  })

  it('这一轮照受理时的清单跑，不看后来怎么改', () => {
    const changed = queue('q', [item('a', 'emu:1', 28)], { slots: [slot(17)], power: 'Shutdown' })
    const { of, gaps } = project(
      plan(changed),
      live(NOW, {
        tasks: [
          task('q', at(17), [
            running('a', 'emu:1', 28, at(17)),
            liveItem('b', 'emu:1', 41, { users: ['x'] }),
          ]),
        ],
      })
    )
    expect(of('b')).toHaveLength(1)
    expect(of('b')[0].users).toEqual(['x'])
    expect(gaps).toEqual([])
  })

  it('跑完的归记录画，这里不再交回；这天不跑的那项跳过', () => {
    const { runs } = project(
      plan(),
      live(NOW, {
        tasks: [
          task('q', at(17), [
            liveItem('a', 'emu:1', 5, {
              state: 'failed',
              due: at(17),
              start: at(17, 1),
              end: at(17, 9),
            }),
            running('b', 'emu:1', 20, at(17, 9)),
            liveItem('c', 'emu:1', 5, { days: except(2) }),
          ]),
        ],
      })
    )
    expect(runs.map(({ itemId, state, start, end }) => [itemId, state, start, end])).toEqual([
      ['b', 'running', at(17, 9), at(17, 29)],
      ['c', 'skipped', at(17, 29), at(17, 29)],
    ])
  })

  it('在等同一台模拟器的按先来后到接上，写明在等谁', () => {
    const waiting = (id: string, due: number) =>
      task(id, due, [liveItem(id, 'emu:1', 10, { state: 'waiting', due })])
    const { runs } = project(
      plan(),
      live(NOW, {
        tasks: [
          waiting('late', at(17, 20)),
          waiting('early', at(17, 10)),
          task('q', at(17), [running('a', 'emu:1', 30, at(17))]),
        ],
      })
    )
    expect(runs.map(run => run.itemId)).toEqual(['a', 'early', 'late'])
    expect(runs[1]).toMatchObject({
      state: 'waiting',
      due: at(17, 10),
      start: at(17, 30),
      blockedBy: { scriptId: 'a', lane: 'emu:1' },
    })
  })

  it('轮到了还没开跑、也没有谁占着：还在准备，马上就跑', () => {
    const item = liveItem('b', 'main', 5, { state: 'waiting', due: at(17, 23) })
    const { of } = project(plan(), live(NOW, { tasks: [task('q', at(17), [item])] }))
    expect(of('b')[0]).toMatchObject({ state: 'waiting', start: NOW, blockedBy: null })
  })

  it('前台几个任务一起跑，各跑各的', () => {
    const tasks = ['a', 'b'].map(id => task(id, at(17), [running(id, 'main', 60, at(17))]))
    const { runs } = project(plan(), live(NOW, { tasks }))
    expect(runs.map(run => [run.start, run.end])).toEqual([
      [at(17), at(18)],
      [at(17), at(18)],
    ])
  })

  it('只推几分钟，没轮到的也都在', () => {
    const items = [
      running('a', 'main', 60, at(17)),
      liveItem('b', 'main', 5),
      liveItem('c', 'main', 5),
    ]
    const { runs } = project(plan(), live(NOW, { tasks: [task('q', at(17), items)] }), NOW + 1)
    expect(runs.map(({ itemId, start }) => [itemId, start])).toEqual([
      ['a', at(17)],
      ['b', null],
      ['c', null],
    ])
  })
})

describe('key', () => {
  it('从计划到开跑到跑完不变，晚几秒受理也一样', () => {
    const one = plan(
      queue('q', [item('a', 'main', 10), item('b', 'main', 10)], {
        slots: [slot(19)],
        power: 'Sleep',
      })
    )
    const late = at(19) + 0.05
    const accepted = (...items: ReturnType<typeof liveItem>[]) =>
      live(at(19, 12), { tasks: [task('q', late, items, { power: 'Sleep' })] })
    const planned = project(one, live(at(18)))
    const done = { state: 'done', start: late, end: at(19, 11) } as const
    const now = project(
      one,
      accepted(liveItem('a', 'main', 10, done), running('b', 'main', 10, at(19, 11)))
    )
    // 跑完的那块由记录画，key 在 records.test 里比
    expect(planned.runs.slice(1).map(run => run.key)).toEqual(now.runs.map(run => run.key))
    expect(now.runs.map(run => run.power)).toEqual([null, 'Sleep'])
  })

  it('手动跑的用任务号；同一分钟受理两次的不重', () => {
    const { runs } = project(
      plan(),
      live(NOW, {
        tasks: [
          task(null, at(17), [running('a', 'main', 60, at(17))], { taskId: 'm1' }),
          task('q', at(17), [liveItem('b', 'main', 5)], { taskId: 't1', trigger: 'startup' }),
          task('q', at(17), [liveItem('b', 'main', 5)], { taskId: 't2' }),
        ],
      })
    )
    expect(runs[0].key).toBe('m1/a')
    expect(new Set(runs.map(run => run.key)).size).toBe(3)
  })
})

describe('循环接着正在跑的往后数', () => {
  const looped = (every: number) =>
    plan(queue('q', [item('a', 'emu:1', 18)], { loop: loop(every) }))

  it('晚开跑、还没跑完，都不影响下一轮几点到点', () => {
    const state = live(NOW, {
      tasks: [task('q', at(17, 10), [running('a', 'emu:1', 18, at(17, 20))], { trigger: 'cycle' })],
      lastCycle: { q: at(17, 10) },
    })
    const { of } = project(looped(20), state, at(18, 10))
    expect(of('a').map(({ due, start }) => [due, start])).toEqual([
      [at(17, 20), at(17, 20)],
      [at(17, 30), at(17, 38)],
      [at(17, 50), at(17, 56)],
      [at(18, 10), null],
    ])
  })

  it('从跑完算起的，后端推着的下次不算用户挪的；推算的「现在」慢十几秒也一样', () => {
    const start = at(17, 10)
    const state = (now: number) =>
      live(now, {
        tasks: [task('q', start, [running('a', 'emu:1', 18, start)], { trigger: 'cycle' })],
        lastCycle: { q: start },
      })
    const next = (planned: number, now: number) =>
      project(
        plan(queue('q', [item('a', 'emu:1', 18)], { loop: loop(8, planned, 'finish') })),
        state(now)
      ).starts('a')[1]
    // 后端每五分钟写一次「真的现在 + 10 分钟」
    const real = at(17, 15)
    expect(next(real + 10, real - 0.25)).toBe(at(17, 36))
    expect(next(at(18), real)).toBe(at(18))
  })

  it('定时、手动那一轮正在跑，循环照自己的数', () => {
    const state = live(NOW, {
      tasks: [task('q', at(17, 20), [running('a', 'emu:1', 18, at(17, 20))])],
      lastCycle: { q: at(16) },
    })
    expect(project(looped(120), state, at(20)).starts('a')).toEqual([at(17, 20), at(18), at(20)])
  })
})
