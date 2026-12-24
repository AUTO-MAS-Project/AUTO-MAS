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

const NOW = at(17)
const TOMORROW = at(24, 0, 1)
const ends = (power: string | null, more = {}) =>
  queue('q', [item('a', 'main', 35)], { slots: [slot(20, 45)], power, ...more })

describe('完成后的动作', () => {
  it('整条跑完才倒计时，倒计时多长看设置', () => {
    const { of } = project(plan(ends('Sleep', { powerDelay: 3 })), live(NOW))
    expect(of('Sleep')).toHaveLength(1)
    expect(of('Sleep')[0]).toMatchObject({
      lane: 'main',
      itemId: null,
      start: at(21, 20),
      end: at(21, 23),
      blockedBy: null,
    })
  })

  it('别的还在跑就等，写明等的是谁', () => {
    const other = queue('p', [item('b', 'emu:1', 30)], { slots: [slot(21)] })
    const { of } = project(plan(ends('Reboot'), other), live(NOW))
    expect(of('Reboot')[0]).toMatchObject({
      due: at(21, 20),
      start: at(21, 30),
      blockedBy: { scriptId: 'b', lane: 'emu:1' },
    })
  })

  it('几条都设了，先完成的算数，后一条这次不做', () => {
    const other = queue('p', [item('b', 'emu:1', 40)], { slots: [slot(20, 50)], power: 'Shutdown' })
    const { of } = project(plan(ends('Reboot'), other), live(NOW))
    expect(of('Reboot')[0].start).toBe(at(21, 30))
    expect(of('Shutdown')[0]).toMatchObject({
      state: 'skipped',
      blockedBy: { scriptId: 'a', lane: 'main' },
    })
  })

  // script_expander.final_task：只有手动停的、出错的不登记动作
  it('这天一块都不跑的照样做；本来就没有块的是定时关机', () => {
    const off = queue('q', [item('a', 'main', 5, { days: except(2) })], {
      slots: [slot(18)],
      power: 'Shutdown',
    })
    expect(project(plan(off), live(NOW)).of('Shutdown')[0].start).toBe(at(18))
    const timed = queue('q', [], { slots: [slot(20)], power: 'Shutdown' })
    expect(project(plan(timed), live(NOW)).of('Shutdown')[0].start).toBe(at(20))
  })

  // task_manager._check_accepting：倒计时里不接新任务；循环没受理成就一直到点着
  it('倒计时里到点的定时错过，循环等回来马上补上', () => {
    const other = queue('p', [item('b', 'emu:1', 5)], { slots: [slot(21, 22), slot(22)] })
    const looped = queue('l', [item('l', 'emu:2', 5)], { loop: loop(60, at(21, 21)) })
    const { starts } = project(
      plan(ends('RestartSelf', { powerDelay: 5 }), other, looped),
      live(NOW),
      at(22, 10)
    )
    expect(starts('b')).toEqual([at(22)])
    expect(starts('l')).toEqual([at(21, 25)])
  })
})

describe('睡着和醒来', () => {
  const early = queue('e', [item('e', 'emu:1', 10)], { slots: [slot(5)] })
  const ba = queue('l', [item('l', 'emu:3', 10)], { loop: loop(120) })
  const cycle = { lastCycle: { l: at(16) } }

  it('睡到下一个定时前 5 分钟，循环叫不醒，醒来马上补一轮再往后数', () => {
    const { gaps, starts } = project(plan(ends('Sleep'), early, ba), live(NOW, cycle), at(9, 0, 1))
    expect(gaps).toEqual([{ from: at(21, 21), until: at(4, 55, 1) }])
    expect(starts('l')).toEqual([at(18), at(20), at(4, 55, 1), at(6, 55, 1), at(8, 55, 1)])
    expect(starts('e')).toEqual([at(5, 0, 1)])
  })

  it('没打开定时唤醒、没有别的定时，都等人开机', () => {
    for (const signal of ['Sleep', 'Hibernate', 'KillSelf']) {
      const { gaps } = project(plan(ends(signal), early), live(NOW), TOMORROW, {
        wakeEnabled: false,
      })
      expect(gaps).toEqual([{ from: at(21, 21), until: null }])
    }
    const loops = queue('q', [item('a', 'main', 5)], { loop: loop(60), power: 'Sleep' })
    expect(project(plan(loops), live(NOW)).gaps[0].until).toBeNull()
  })

  it('只跑一次的，7 天以内的才叫得醒', () => {
    const sleeps = queue('q', [item('a', 'main', 35)], {
      slots: [slot(20, 45, { once: 0 })],
      power: 'Sleep',
    })
    const wakes = (once: number) => {
      const next = queue('n', [item('b', 'main', 5)], { slots: [slot(9, 0, { once })] })
      return project(plan(sleeps, next), live(NOW), at(22)).gaps[0].until
    }
    expect(wakes(6)).toBe(at(8, 55, 6))
    expect(wakes(7)).toBeNull()
  })

  it('醒来的时刻在推算范围以外也算得出', () => {
    expect(project(plan(ends('Sleep')), live(NOW), at(22)).gaps[0].until).toBe(at(20, 40, 1))
  })

  it('关机、强制关机、注销以后什么都不跑', () => {
    for (const signal of ['Shutdown', 'ShutdownForce', 'Logoff']) {
      const { gaps, runs } = project(plan(ends(signal), early, ba), live(NOW, cycle), TOMORROW)
      expect(gaps).toEqual([{ from: at(21, 21), until: null }])
      expect(runs.some(run => (run.start ?? 0) > at(21, 21))).toBe(false)
    }
  })
})

describe('重启以后', () => {
  const boot = (startup: 'Always' | 'DailyFirst') =>
    queue('s', [item('s', 'emu:1', 5)], { startup, loop: loop(60) })

  it('启动时跑的再交一次，循环照自己的数', () => {
    const { of, gaps } = project(
      plan(ends('Reboot'), boot('Always')),
      live(NOW, { lastCycle: { s: NOW } }),
      at(23)
    )
    expect(of('s').map(({ occurrence, trigger }) => [occurrence, trigger])).toEqual([
      [at(18), 'cycle'],
      [at(19), 'cycle'],
      [at(20), 'cycle'],
      [at(21), 'cycle'],
      [at(21, 21), 'startup'],
      [at(22), 'cycle'],
      [at(23), 'cycle'],
    ])
    expect(gaps).toEqual([])
  })

  it('每日首次一天只算一回，今天启动时跑过的也算', () => {
    const startups = (last: number | null) => {
      const from = live(NOW, { lastStartup: { s: last } })
      const { of } = project(plan(ends('RestartSelf'), boot('DailyFirst')), from, TOMORROW)
      return of('s').flatMap(run => (run.trigger === 'startup' ? run.start : []))
    }
    expect(startups(null)).toEqual([at(21, 21), at(21, 21, 1)])
    expect(startups(at(8, 0, -1))).toEqual([at(21, 21), at(21, 21, 1)])
    expect(startups(at(8))).toEqual([at(21, 21, 1)])
  })
})

describe('已经登记的动作', () => {
  const next = queue('p', [item('b', 'emu:1', 5)], { slots: [slot(17, 2), slot(18)] })

  it('正在倒计时：到点执行，之前不受理', () => {
    const { of, gaps, starts } = project(
      plan(next),
      live(NOW, { power: { signal: 'Sleep', fireAt: at(17, 3) } })
    )
    expect(of('Sleep')[0]).toMatchObject({ state: 'running', end: at(17, 3) })
    expect(gaps).toEqual([{ from: at(17, 3), until: at(17, 55) }])
    expect(starts('b')).toEqual([at(18)])
  })

  // Power._on_task_ended：有任务跑完时才看要不要倒计时
  it('现在没有在跑的，等到下一次有任务跑完', () => {
    const power = { signal: 'Sleep', fireAt: null }
    expect(project(plan(next), live(NOW, { power })).of('Sleep')[0].start).toBe(at(17, 7))
    const idle = project(plan(), live(NOW, { power })).of('Sleep')
    expect(idle).toMatchObject([{ state: 'waiting', start: null }])
  })

  it('在等别的跑完：都跑完再倒计时，后完成的不顶掉它', () => {
    const { of } = project(
      plan(),
      live(NOW, {
        power: { signal: 'Sleep', fireAt: null },
        tasks: [task('q', at(16, 50), [running('a', 'main', 20, at(16, 50))], { power: 'Reboot' })],
      })
    )
    expect(of('Sleep')[0]).toMatchObject({ state: 'waiting', start: at(17, 10), end: at(17, 11) })
    expect(of('Reboot')[0].state).toBe('skipped')
  })

  it('手动停掉的那一轮，动作不做', () => {
    const items = [liveItem('a', 'main', 5, { state: 'stopped', start: at(16), end: at(16, 30) })]
    const { of } = project(
      plan(),
      live(NOW, { tasks: [task('q', at(16), items, { power: 'Reboot' })] })
    )
    expect(of('Reboot')).toEqual([])
  })
})
