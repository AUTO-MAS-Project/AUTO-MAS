import { afterEach, beforeEach, describe, expect, it } from 'vite-plus/test'
import { setHostUtcOffset } from '@/utils/hostTime'
import { createClock } from './clock'
import { isoFromMinute, minuteFromIso } from './configTime'
import type { QueuePayload, StoredQueue } from './queueFields'
import { followDues, lastCycles, planFromQueues } from './queues'
import type { Lane, TimelineScript } from './types'

// 2026-12-23 是周三
const clock = createClock(new Date(2026, 11, 23))
const ALL = Array<boolean>(7).fill(true)

const script = (id: string, lane: string | null, lanes = lane ? [lane] : []): TimelineScript => ({
  id,
  name: id,
  type: 'General',
  users: [],
  lane,
  lanes,
  takesTurns: false,
  estimate: null,
})
const scripts = [
  script('maa', 'emu:e1'),
  script('hsr', 'main', ['main', 'desktop', 'user:7']),
  script('zzz', 'desktop', ['main', 'desktop', 'user:7']),
  script('nodevice', null),
]
const lanes: Lane[] = [
  { id: 'main', kind: 'desktop', name: 'Windows 前台' },
  { id: 'emu:e1', kind: 'emulator', name: '一号机' },
]

type Items = NonNullable<QueuePayload['QueueItem']>
const list = <T>(entries: T[], prefix: string) => ({
  order: entries.map((_, index) => ({ uid: `${prefix}${index + 1}` })),
  data: Object.fromEntries(entries.map((entry, index) => [`${prefix}${index + 1}`, entry])),
})
const item = (Info: Items[number]['Info'], lane: string | null = 'emu:e1') => ({ Info, lane })
const queue = (
  Info: StoredQueue['Info'],
  items = [item({ ScriptId: 'maa' })],
  rest: Partial<StoredQueue> = {}
): StoredQueue => ({ Info, QueueItem: list(items, 'i'), ...rest })
const read = (stored: StoredQueue) => {
  const { plan, hidden } = planFromQueues({
    index: [{ uid: 'q' }],
    data: { q: stored },
    scripts,
    lanes,
    clock,
  })
  return { plan, hidden, queue: plan.queues[0] }
}

beforeEach(() => setHostUtcOffset(8 * 60))
afterEach(() => setHostUtcOffset(null))

describe('队列配置读成时间轴', () => {
  it('没有任何触发的队列留在旧页面，停用的照样在时间轴上', () => {
    const { plan, hidden } = read(queue({ Name: '手动', TimeEnabled: false }))
    expect(plan.queues).toEqual([])
    expect(hidden).toEqual([{ queueId: 'q', name: '手动', reason: 'manual' }])

    const paused = read(queue({ Name: '停', PausedTriggers: ['DailyFirst', 'Cycle'] }))
    expect(paused.queue).toMatchObject({
      paused: true,
      startup: 'DailyFirst',
      loop: { every: 480 },
    })
    // 旧页面直接打开了一种：在用，记着的那几个不算
    const opened = read(queue({ TimeEnabled: true, PausedTriggers: ['Cycle'] }))
    expect(opened.queue).toMatchObject({ paused: false, loop: null })
  })

  it('有一种触发就进时间轴', () => {
    for (const info of [
      { TimeEnabled: true },
      { CycleEnabled: true },
      { StartUpMode: 'Always' as const },
    ])
      expect(read(queue(info)).plan.queues).toHaveLength(1)
  })

  it('定时按主机钟点和星期读，远程网页在别的时区也一样', () => {
    const TimeSet = list(
      [
        { Info: { Time: '1999-12-31T20:30:00Z', Days: ['Saturday' as const, 'Monday' as const] } },
        { Info: { Time: '2000-01-01T19:00:00+08:00', Enabled: false } },
      ],
      's'
    )
    const { slots } = read(queue({ TimeEnabled: true }, undefined, { TimeSet })).queue
    expect(slots).toMatchObject([
      { id: 's1', minute: 270, days: [true, false, false, false, false, true, false] },
      { id: 's2', minute: 1140, days: ALL, enabled: false },
    ])
  })

  it('总开关关着时留下的定时都算没启用', () => {
    const TimeSet = list(
      [
        { Info: { Time: '2000-01-01T08:00:00+08:00', Enabled: false } },
        { Info: { Time: '2000-01-01T09:00:00+08:00', Enabled: true } },
      ],
      's'
    )
    const on = read(queue({ TimeEnabled: true }, undefined, { TimeSet })).queue
    expect(on.slots.map(slot => slot.enabled)).toEqual([false, true])
    const off = read(queue({ CycleEnabled: true }, undefined, { TimeSet })).queue
    expect(off.slots.map(slot => slot.enabled)).toEqual([false, false])
    const paused = read(queue({ PausedTriggers: ['Time'] }, undefined, { TimeSet })).queue
    expect(paused.slots.map(slot => slot.enabled)).toEqual([false, true])
  })

  it('循环的间隔、手动指定的下次、上次受理的时刻', () => {
    const Cycle = {
      IntervalMinutes: 120,
      NextRunAtOverride: '2026-12-23T18:30:00Z',
      LastRunAt: '2026-12-22T23:00:00+08:00',
    }
    const stored = queue({ CycleEnabled: true }, undefined, { Cycle })
    expect(read(stored).queue.loop).toEqual({ every: 120, anchor: 'start', next: 1440 + 150 })
    // 关着的循环再打开是从那一刻数起，以前的记录不算
    const off = queue({ CycleEnabled: false }, undefined, { Cycle })
    expect(lastCycles({ data: { q: stored, off } }, clock)).toEqual({ q: -60, off: null })
  })

  it('只跑这一次的按主机上的日期读，从跑完算起的也认得出', () => {
    const Info = { Time: '2000-01-01T19:00:00+08:00', OnceDate: '2026-12-25' }
    const stored = queue({ TimeEnabled: true, CycleEnabled: true }, undefined, {
      TimeSet: list([{ Info }], 's'),
      Cycle: { IntervalMinutes: 60, IntervalAnchor: 'finish' },
    })
    expect(read(stored).queue).toMatchObject({
      slots: [{ once: 2, minute: 1140 }],
      loop: { every: 60, anchor: 'finish', next: null },
    })
  })

  it('时刻写出去再读回来不变，桌面端和远程网页都一样', () => {
    for (const offset of [null, 8 * 60, -5 * 60]) {
      setHostUtcOffset(offset)
      for (const minute of [-90, 0, 615, 1440 * 3 + 5]) {
        expect(minuteFromIso(isoFromMinute(minute, clock), clock)).toBe(minute)
      }
    }
  })

  it('后端说没有地方跑的项不画，但还记着', () => {
    const items = [
      item({ ScriptId: 'gone' }, null),
      item({ ScriptId: 'maa' }),
      item({ ScriptId: 'nodevice' }, null),
      item({ ScriptId: '-' }, null),
    ]
    const { queue: result } = read(queue({ TimeEnabled: true }, items))
    expect(result.items.map(entry => entry.id)).toEqual(['i2'])
    expect(result.undrawn!.map(entry => entry.id)).toEqual(['i1', 'i3', 'i4'])
    expect(read(queue({ TimeEnabled: true }, [items[0]])).hidden[0].reason).toBe('undrawn')
  })

  it('没有项的队列：带完成后的动作就是定时关机，什么都没有的不画', () => {
    const power = read(queue({ TimeEnabled: true, AfterAccomplish: 'Shutdown' }, []))
    expect(power.queue).toMatchObject({ items: [], power: 'Shutdown', powerDelay: 1 })
    expect(read(queue({ TimeEnabled: true }, [])).hidden[0].reason).toBe('empty')
  })

  it('运行前、运行后脚本各是一块，在最前和最后；没开、没填路径的不算', () => {
    const pre = { IfScriptBeforeTask: true, ScriptBeforeTask: 'D:\\pre.bat' }
    const post = { IfScriptAfterTask: true, ScriptAfterTask: 'D:\\post.bat' }
    const ids = (info: StoredQueue['Info'], items = [item({ ScriptId: 'maa' })]) =>
      read(queue({ TimeEnabled: true, ...info }, items)).queue.items.map(entry => entry.id)
    expect(ids({ ...pre, ...post })).toEqual(['q/before', 'i1', 'q/after'])
    expect(ids(pre, [])).toEqual(['q/before'])
    expect(ids({ ...pre, IfScriptAfterTask: true })).toEqual(['q/before', 'i1'])
    expect(ids({ ...post, IfScriptAfterTask: false })).toEqual(['i1'])
    const { queue: result } = read(queue({ TimeEnabled: true, ...pre }, []))
    expect(result.items).toMatchObject([
      { file: 'D:\\pre.bat', role: 'before', scriptId: null, lane: 'bg:1' },
    ])
  })
})

describe('接在另一条后面', () => {
  const FollowQueueId = 'q1'
  const both = (front: StoredQueue, info: StoredQueue['Info'] = {}, cycle = {}) => {
    const data = {
      q1: front,
      q2: queue({ FollowQueueId, FollowMinutes: 15, ...info }, undefined, { Cycle: cycle }),
    }
    const index = Object.keys(data).map(uid => ({ uid }))
    return { data, ...planFromQueues({ index, data, scripts, lanes, clock }) }
  }
  const armed = { NextRunAtOverride: '2026-12-23T12:20:30+08:00' }

  it('自己没有触发也在时间轴上；后端临时打开的循环只说这次几点开', () => {
    const { plan, data } = both(queue({ TimeEnabled: true }), { CycleEnabled: true }, armed)
    expect(plan.queues[1]).toMatchObject({
      follow: { queueId: 'q1', minutes: 15 },
      loop: null,
      paused: false,
    })
    expect(followDues({ data }, clock)).toEqual({ q1: null, q2: 12 * 60 + 20.5 })
    expect(lastCycles({ data }, clock)).toEqual({ q1: null, q2: null })
  })

  it('记着空的就是停用', () => {
    const { plan } = both(queue({ TimeEnabled: true }), { PausedTriggers: [] })
    expect(plan.queues[1].paused).toBe(true)
    // 没接在谁后面的，空的不算
    expect(read(queue({ TimeEnabled: true, PausedTriggers: [] })).queue.paused).toBe(false)
  })

  it('那条不在了、那条自己也没有时间、互相接着的，都当成没排时间', () => {
    const reasons = (result: { hidden: { reason: string }[] }) =>
      result.hidden.map(({ reason }) => reason)
    expect(reasons(read(queue({ FollowQueueId: 'gone', CycleEnabled: true })))).toEqual(['manual'])
    expect(reasons(both(queue({})))).toEqual(['manual', 'manual'])
    expect(reasons(both(queue({ FollowQueueId: 'q2' })))).toEqual(['manual', 'manual'])
    const stuck = queue({ TimeEnabled: true }, [item({ ScriptId: 'maa' }, null)])
    expect(reasons(both(stuck))).toEqual(['undrawn', 'undrawn'])
  })
})
