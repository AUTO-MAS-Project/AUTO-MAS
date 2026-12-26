import { describe, expect, it } from 'vite-plus/test'
import type { StoredPart, TimelineItem } from '../model/types'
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
  waiting,
} from './testKit'

const NOW = at(17)
const part = (id: string): StoredPart => ({ id, name: id })
/** 夹在中间的脚本文件：自己那条是 id，后面一段是 id+ */
const middle = (id: string, last = false): TimelineItem => ({
  ...file(id, 'before'),
  split: { own: part(id), next: last ? null : part(`${id}+`) },
})
/** a → 脚本 5 分钟 → b */
const chain = (lane = 'main', more = {}) =>
  queue('q', [item('a', lane, 20), middle('f'), item('b', lane, 10)], {
    slots: [slot(18)],
    ...more,
  })
const other = (hour: number, minute: number, lane = 'main') =>
  queue('p', [item('c', lane, 10)], { slots: [slot(hour, minute)] })

// app/core/timeline/run_wait.py：紧接着的（隔 0 分钟）算同一串
describe('中间夹着脚本文件的', () => {
  it('一段接一段，中间不隔时间；画面上是一轮，动作在最后', () => {
    const { runs } = project(plan(chain('emu:1', { power: 'Sleep' })), live(NOW))
    expect(runs.map(run => [run.itemId ?? run.power, run.start])).toEqual([
      ['a', at(18)],
      ['f/before', at(18, 20)],
      ['b', at(18, 25)],
      ['Sleep', at(18, 35)],
    ])
    expect(runs.map(run => run.index)).toEqual([0, 1, 2, 3])
    expect(new Set(runs.map(run => run.round)).size).toBe(1)
    for (const run of runs) {
      expect(run).toMatchObject({ queueId: 'q', trigger: 'timed', slotId: 's18:0', count: 3 })
    }
  })

  it('中途到点的别的队列插不进中间；手动停掉前一段，后面的不跑，等着的马上开', () => {
    const both = plan(chain(), other(18, 5))
    expect(project(both, live(NOW)).of('c')[0]).toMatchObject({
      start: at(18, 35),
      blockedBy: { scriptId: 'b', lane: 'main' },
    })
    const stopped = liveItem('a', 'main', 20, { state: 'stopped', start: at(18), end: at(18, 6) })
    const now = live(at(18, 6), {
      tasks: [task('q', at(18), [stopped])],
      waiting: [waiting('p', at(18, 5))],
    })
    const { starts, of } = project(both, now, at(20))
    expect([starts('c'), of('b')]).toEqual([[at(18, 6)], []])
  })

  // _queue_lanes 只看自己那一段：开头那段不用桌面，就不等
  it('第一段只是脚本文件的，到点先跑脚本，后面的再等桌面', () => {
    const one = queue('q', [file('q', 'before'), middle('f'), item('b', 'main', 10)], {
      slots: [slot(18)],
    })
    const busy = queue('p', [item('c', 'main', 30)], { slots: [slot(17, 50)] })
    const { starts, of } = project(plan(busy, one), live(NOW))
    expect([starts('q/before'), starts('f/before')]).toEqual([[at(18)], [at(18, 5)]])
    expect(of('b')[0]).toMatchObject({ due: at(18, 10), start: at(18, 20) })
  })

  it('整条循环的，下一轮从第一段受理算起；画两轮之间的线看整串几点跑完', () => {
    const one = chain('emu:1', { slots: [], loop: loop(60) })
    const { of } = project(plan(one), live(NOW), at(19, 30))
    expect(of('a').map(({ start, loopFrom }) => [start, loopFrom])).toEqual([
      [at(18), null],
      [at(19), at(18, 35)],
    ])
    expect(of('b')[0]).toMatchObject({ trigger: 'cycle', loopFrom: null })
  })

  it('从跑完算起的循环，等整串跑完再数', () => {
    const one = chain('emu:1', { slots: [], loop: loop(30, at(18), 'finish') })
    expect(project(plan(one), live(NOW), at(19, 30)).starts('a')).toEqual([at(18), at(19, 5)])
  })

  it('隔几分钟接在后面的，等整串跑完再数', () => {
    const behind = queue('r', [item('r', 'emu:1', 5)], { follow: { queueId: 'q', minutes: 10 } })
    expect(project(plan(chain('emu:1'), behind), live(NOW)).starts('r')).toEqual([at(18, 45)])
  })

  it('这天托管都不跑的，中间的脚本照样跑', () => {
    const one = chain()
    const off = {
      ...one,
      items: one.items.map(old => (old.file ? old : { ...old, days: except(2) })),
    }
    expect(project(plan(off), live(NOW)).starts('f/before')).toEqual([at(18)])
  })

  it('正跑着哪一段，后面的都接着推，和它算同一轮', () => {
    const round = {
      key: 'q@1080/timed',
      trigger: 'timed',
      slotId: null,
      occurrence: at(18),
    } as const
    const second = task('q', at(18, 20), [running('b', 'main', 10, at(18, 26))], {
      partId: 'f+',
      round,
      offset: 2,
      count: 3,
    })
    const { runs } = project(plan(chain()), live(at(18, 27), { tasks: [second] }), at(19))
    expect(runs).toMatchObject([{ key: 'q@1080/timed/b', index: 2, queueId: 'q', end: at(18, 36) }])

    const first = task('q', at(18), [running('a', 'main', 20, at(18))])
    const rest = project(plan(chain()), live(at(18, 5), { tasks: [first] }), at(19)).runs
    const planned = project(plan(chain()), live(NOW), at(19)).runs
    // key 从计划到跑完不变
    expect(rest.map(run => run.key)).toEqual(planned.map(run => run.key))
  })

  it('后面一段在排队的，也接在那一轮上，能取消', () => {
    const round = {
      key: 'q@1080/timed',
      trigger: 'timed',
      slotId: null,
      occurrence: at(18),
    } as const
    const busy = task(null, at(18, 10), [running('z', 'main', 30, at(18, 10))])
    const one = waiting('f+', at(18, 25), { kind: 'follow', after: { round, offset: 2 } })
    const { of } = project(
      plan(chain()),
      live(at(18, 26), { tasks: [busy], waiting: [one] }),
      at(19)
    )
    expect(of('b')).toMatchObject([
      { key: 'q@1080/timed/b', state: 'waiting', waitingId: 'w-f+', start: at(18, 40), index: 2 },
    ])
  })

  it('别处建的、并不成一条的，照样紧接着跑，只是各画各的', () => {
    const one = queue('q', [item('a', 'main', 20)], { slots: [slot(18)] })
    const two = queue('p', [item('b', 'main', 10)], { follow: { queueId: 'q', minutes: 0 } })
    const { of } = project(plan(one, two), live(NOW))
    expect(of('b')[0]).toMatchObject({ start: at(18, 20), queueId: 'p', index: 0 })
  })

  it('紧接着绕成一圈的也不会没完没了', () => {
    const [a, b] = ['a', 'b'].map((id, i, all) =>
      queue(id, [item(id, 'bg:1', 0)], { follow: { queueId: all[1 - i], minutes: 0 } })
    )
    const now = live(NOW, { tasks: [task('a', NOW, [running('a', 'bg:1', 0, NOW)])] })
    expect(project(plan(a, b), now).runs.length).toBeLessThan(10)
  })
})
