import { describe, expect, it } from 'vite-plus/test'
import { reactive } from 'vue'
import { projectTimeline } from './project'
import { MAX_LOOPS, MAX_ROUNDS } from './rounds'
import { at, except, file, item, live, loop, plan, project, queue, slot } from './testKit'

const WEEK = at(24, 0, 6)

describe('定时', () => {
  it('到点受理，一项接一项，中间不隔时间', () => {
    const { runs } = project(
      plan(
        queue('q', [item('a', 'emu:1', 20), item('b', 'emu:1', 10)], {
          slots: [slot(19)],
        })
      ),
      live(at(17))
    )
    expect(runs.map(({ start, end }) => [start, end])).toEqual([
      [at(19), at(19, 20)],
      [at(19, 20), at(19, 30)],
    ])
    expect(runs[1]).toMatchObject({
      state: 'plan',
      taskId: null,
      trigger: 'timed',
      slotId: 's19:0',
      occurrence: at(19),
      index: 1,
      count: 2,
      due: at(19, 20),
      blockedBy: null,
    })
  })

  it('只在选了的那几天；关掉的、已经过去的不跑', () => {
    const one = queue('q', [item('a', 'main', 5)], {
      slots: [slot(5, 0, { days: except(5, 6) }), slot(17), slot(21, 0, { enabled: false })],
    })
    const days = project(plan(one), live(at(17)), WEEK).starts('a')
    expect(days).not.toContain(at(17))
    expect(days).toContain(at(5, 0, 2))
    // 周六只剩 17:00
    expect(days.filter(t => t! >= at(0, 0, 3) && t! < at(0, 0, 4))).toEqual([at(17, 0, 3)])
    expect(days.some(t => t! % 1440 === at(21))).toBe(false)
  })

  // timer.py：一次检查里到点的几个定时合成一个 due，只受理一次
  it('同一条队列有两个写成一样的时间，只跑一次', () => {
    const one = queue('q', [item('a', 'main', 5)], { slots: [slot(18), slot(18, 0, { id: 'x' })] })
    expect(project(plan(one), live(at(17))).starts('a')).toEqual([at(18)])
  })

  it('上一轮没跑完又到点，照样受理，等托管空出来再跑一遍', () => {
    const { of } = project(
      plan(queue('q', [item('a', 'main', 30)], { slots: [slot(18), slot(18, 10)] })),
      live(at(17))
    )
    expect(of('a').map(({ due, start }) => [due, start])).toEqual([
      [at(18), at(18)],
      [at(18, 10), at(18, 30)],
    ])
  })

  // TaskItem.scheduled_this_run 用受理时的星期
  it('星期按受理那一刻算；这天不跑的跳过，不占时间', () => {
    const { of } = project(
      plan(
        queue(
          'q',
          [
            item('a', 'main', 30),
            item('b', 'main', 20, { days: except(2) }),
            item('c', 'main', 5, { days: except(3) }),
          ],
          { slots: [slot(23, 45)] }
        )
      ),
      live(at(17)),
      at(3, 0, 1)
    )
    expect(of('b')[0]).toMatchObject({ state: 'skipped', start: at(24, 15), end: at(24, 15) })
    // 开跑时已经是周四，仍按周三受理的算
    expect(of('c')[0]).toMatchObject({ state: 'plan', start: at(24, 15) })
  })
})

describe('循环', () => {
  const ba = (every: number, next: number | null = null, estimate = 18) =>
    plan(queue('q', [item('a', 'emu:1', estimate)], { loop: loop(every, next) }))
  const from = (now: number, last: number | null) => live(now, { lastCycle: { q: last } })

  // QueueConfig.next_cycle_run：LastRunAt + 间隔，去掉秒
  it('从上次循环受理算起，落在整分钟，不看跑了多久', () => {
    const { of, starts } = project(ba(120), from(at(17, 24) + 0.13, at(16) + 0.4), at(23))
    expect(starts('a')).toEqual([at(18), at(20), at(22)])
    expect(of('a')[1]).toMatchObject({ trigger: 'cycle', loopFrom: at(18, 18) })
  })

  it('指定了下次就从那次重新数，用过的不再用', () => {
    expect(project(ba(120, at(18, 30)), from(at(17), at(16)), at(23)).starts('a')).toEqual([
      at(18, 30),
      at(20, 30),
      at(22, 30),
    ])
    expect(project(ba(120, at(16)), from(at(17), at(16)), at(19)).starts('a')).toEqual([at(18)])
  })

  it('间隔比一轮短，照样一轮轮受理，越攒越多，排着的都画出来', () => {
    const { of } = project(ba(10, null, 30), from(at(17), at(17)), at(18))
    expect(of('a').map(({ due, start }) => [due, start])).toEqual([
      [at(17, 10), at(17, 10)],
      [at(17, 30), null],
      [at(17, 20), at(17, 40)],
      [at(17, 40), null],
      [at(17, 50), null],
      [at(18), null],
    ])
    expect(of('a')[2]).toMatchObject({
      blockedBy: { scriptId: 'a', lane: 'emu:1' },
      // 上一轮还没跑完，两轮之间没有空
      loopFrom: null,
    })
  })

  it('刚打开的等一个完整间隔；过了点还没受理的马上补一轮，再从那一刻往后数', () => {
    expect(project(ba(120), from(at(17), null)).starts('a')[0]).toBe(at(19))
    expect(
      project(ba(120), from(at(17), at(3)))
        .starts('a')
        .slice(0, 2)
    ).toEqual([at(17), at(19)])
  })

  // run_wait.py 的 _claim：定时和循环一起到点只跑一次，循环从那一刻重新数
  it('定时不影响循环的下次；同一刻都到只跑一次', () => {
    const one = queue('q', [item('a', 'main', 10)], { slots: [slot(19)], loop: loop(120) })
    const { of, runs } = project(plan(one), live(at(16), { lastCycle: { q: at(15) } }), at(22))
    expect(of('a').map(({ occurrence, trigger, start }) => [occurrence, trigger, start])).toEqual([
      [at(17), 'cycle', at(17)],
      [at(19), 'timed', at(19)],
      [at(21), 'cycle', at(21)],
    ])
    expect(new Set(runs.map(run => run.key)).size).toBe(3)
  })

  it('整条队列一起循环', () => {
    const one = queue('q', [item('a', 'emu:3', 22), item('b', 'emu:3', 13)], { loop: loop(120) })
    const { starts } = project(plan(one), live(at(18, 30)), at(23))
    expect(starts('a')).toEqual([at(20, 30), at(22, 30)])
    expect(starts('b')).toEqual([at(20, 52), at(22, 52)])
  })
})

describe('撞在一起', () => {
  const pair = (lane: string, more = {}) =>
    project(
      plan(
        queue('q', [item('a', lane, 30)], { slots: [slot(18)] }),
        queue('p', [item('b', lane, 30, more)], { slots: [slot(18, 10)] })
      ),
      live(at(17))
    )

  it('后台没有锁，两条队列同时跑', () => {
    expect(pair('bg:1').of('b')[0]).toMatchObject({ start: at(18, 10), blockedBy: null })
  })

  // GameManager.subscribe_device：同一台只给一个用，先申请的先得
  it('同一台模拟器只给一个用，别的队列能插进两项中间', () => {
    expect(pair('emu:1').of('b')[0]).toMatchObject({
      due: at(18, 10),
      start: at(18, 30),
      blockedBy: { scriptId: 'a', lane: 'emu:1' },
    })
    const { runs, of } = project(
      plan(
        queue('q', [item('a', 'emu:1', 30), item('b', 'emu:1', 30)], { slots: [slot(18)] }),
        queue('p', [item('c', 'emu:1', 10)], { slots: [slot(18, 5)] })
      ),
      live(at(17))
    )
    expect(runs.map(run => run.itemId)).toEqual(['a', 'c', 'b'])
    expect(of('b')[0]).toMatchObject({ due: at(18, 30), start: at(18, 40) })
  })

  // script_expander._run_script：先拿托管的锁
  it('同一个托管在哪一行都只能跑一份，后来的等它', () => {
    expect(pair('bg:1', { scriptId: 'a' }).of('b')[0]).toMatchObject({
      start: at(18, 30),
      blockedBy: { scriptId: 'a', lane: 'bg:1' },
    })
  })

  // 模拟器是拿到托管的锁以后才申请的
  it('等着托管的不占模拟器，后来的可以先用；等着模拟器的占着托管', () => {
    const { of } = project(
      plan(
        queue('q', [item('a', 'main', 45)], { slots: [slot(19)] }),
        queue('p', [item('a2', 'emu:1', 45, { scriptId: 'a' })], { slots: [slot(19, 10)] }),
        queue('r', [item('c', 'emu:1', 60)], { slots: [slot(19, 20)] }),
        queue('s', [item('a3', 'main', 5, { scriptId: 'a' })], { slots: [slot(19, 50)] })
      ),
      live(at(17))
    )
    expect(of('c')[0].start).toBe(at(19, 20))
    expect(of('a2')[0]).toMatchObject({ start: at(20, 20), blockedBy: { scriptId: 'c' } })
    expect(of('a3')[0]).toMatchObject({ start: at(21, 5), blockedBy: { lane: 'emu:1' } })
  })

  it('脚本文件不占托管也不占模拟器，自己的上一轮没跑完也照样开跑', () => {
    const { of } = project(
      plan(queue('q', [file('q', 'before', 15)], { loop: loop(10) })),
      live(at(17), { lastCycle: { q: at(17) } }),
      at(17, 30)
    )
    expect(of('q/before').map(({ start, blockedBy }) => [start, blockedBy])).toEqual([
      [at(17, 10), null],
      [at(17, 20), null],
      [at(17, 30), null],
    ])
  })

  it('跨行接着的，那边一跑完这边就开始', () => {
    const { starts } = project(
      plan(queue('q', [item('a', 'main', 21), item('b', 'bg:1', 22)], { slots: [slot(19, 30)] })),
      live(at(17))
    )
    expect(starts('b')).toEqual([at(19, 51)])
  })
})

describe('运行前、运行后脚本', () => {
  // script_expander._run_task：前脚本 → 各项 → 后脚本，都在同一个任务里
  it('跑在整条的头尾，动作等它也跑完', () => {
    const one = queue('q', [file('q', 'before'), item('a', 'emu:1', 20), file('q', 'after')], {
      slots: [slot(18)],
      power: 'Sleep',
    })
    const { runs } = project(plan(one), live(at(17)))
    expect(runs.map(run => [run.itemId ?? run.power, run.start])).toEqual([
      ['q/before', at(18)],
      ['a', at(18, 5)],
      ['q/after', at(18, 25)],
      ['Sleep', at(18, 30)],
    ])
  })

  it('这天托管都不跑，两个脚本照样跑', () => {
    const items = [
      file('q', 'before'),
      item('a', 'main', 20, { days: except(2) }),
      file('q', 'after'),
    ]
    const { starts } = project(plan(queue('q', items, { slots: [slot(18)] })), live(at(17)))
    expect(starts('q/after')).toEqual([at(18, 5)])
  })
})

describe('只跑这一次', () => {
  it('只在那一天，不看星期', () => {
    const days = except(0, 1, 2, 3, 4, 5, 6)
    const one = queue('q', [item('a', 'main', 5)], { slots: [slot(18, 0, { once: 2, days })] })
    expect(project(plan(one), live(at(17)), WEEK).starts('a')).toEqual([at(18, 0, 2)])
    const over = queue('q', [item('a', 'main', 5)], { slots: [slot(16, 0, { once: 0 })] })
    expect(project(plan(over), live(at(17)), WEEK).starts('a')).toEqual([])
  })
})

describe('不推的', () => {
  it('停用的队列、没有的行', () => {
    const slots = [slot(18)]
    const { runs, gaps } = project(
      plan(
        queue('q', [item('a', 'main', 5)], { slots, paused: true, power: 'Reboot' }),
        queue('p', [item('b', 'emu:9', 5)], { slots, power: 'Shutdown' })
      ),
      live(at(17))
    )
    expect([runs, gaps]).toEqual([[], []])
  })

  it('推到头还没轮到的也交回，没有开始时间', () => {
    const { of } = project(
      plan(
        queue('q', [item('a', 'emu:1', 300)], { slots: [slot(18)] }),
        queue('p', [item('b', 'emu:1', 5)], { slots: [slot(19)] })
      ),
      live(at(17)),
      at(20)
    )
    expect(of('b')[0]).toMatchObject({
      due: at(19),
      start: null,
      end: null,
      blockedBy: { scriptId: 'a', lane: 'emu:1' },
    })
  })
})

describe('交回的样子', () => {
  it('没指定账号的问 usersOf', () => {
    const one = plan(queue('q', [item('a', 'main', 5, { users: null })], { slots: [slot(18)] }))
    const { of } = project(one, live(at(17)), at(24), { usersOf: () => ['x', 'y'] })
    expect(of('a')[0].users).toEqual(['x', 'y'])
  })

  it('吃得下响应式对象，也不改传进来的', () => {
    const source = plan(
      queue('q', [item('a', 'main', 5)], {
        slots: [slot(18)],
        loop: loop(30, at(17, 30)),
        power: 'Sleep',
      })
    )
    const state = live(at(17))
    const before = JSON.stringify([source, state])
    const { runs } = project(reactive(source), reactive(state))
    expect(runs.length).toBeGreaterThan(0)
    expect(JSON.stringify([source, state])).toBe(before)
  })
})

describe('量大的时候', () => {
  const lanes = plan().lanes
  const many = (count: number, estimate: number) =>
    plan(
      ...Array.from({ length: count }, (_, i) =>
        queue(`q${i}`, [item(`a${i}`, lanes[i % lanes.length].id, estimate)], {
          loop: loop(1),
          slots: [slot(i % 24, i % 60), slot((i + 7) % 24)],
        })
      )
    )
  const options = {
    estimateOf: (one: { estimate: number | null }) => one.estimate ?? 30,
    weekdayOf: (day: number) => (2 + day) % 7,
    wakeEnabled: true,
  }

  it(`一条循环最多推 ${MAX_ROUNDS} 轮，定时照旧`, () => {
    const { of } = project(many(1, 0.5), live(0), WEEK)
    expect(of('a0').filter(run => run.trigger === 'cycle')).toHaveLength(MAX_ROUNDS)
    expect(of('a0').filter(run => run.trigger === 'timed')).toHaveLength(14)
  })

  it('两百条队列、间隔 1 分钟、两周：全部循环合起来也有上限，key 不重', () => {
    // 一轮 1 分钟，和一轮比间隔长得多、越攒越多，两种都要有上限
    for (const estimate of [1, 45]) {
      const source = many(200, estimate)
      const { runs } = projectTimeline(source, live(0), 2 * WEEK, options)
      const loops = runs.filter(run => run.trigger === 'cycle').length
      expect(loops).toBeGreaterThanOrEqual(MAX_LOOPS)
      expect(loops).toBeLessThan(MAX_LOOPS + 200)
      expect(new Set(runs.map(run => run.key)).size).toBe(runs.length)
    }
  })
})
