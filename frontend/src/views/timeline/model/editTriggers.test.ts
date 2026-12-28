import { describe, expect, it } from 'vite-plus/test'
import {
  addLane,
  addSlot,
  insertPower,
  moveItems,
  movePower,
  moveSlot,
  parseMinute,
  parseMinutes,
  queueById,
  dropQueue,
  removeSlot,
  setLoop,
  setName,
  setPaused,
  setPower,
  setGap,
  setSlotDays,
  setSlotOnce,
  setSlots,
  setStartup,
  splitSlot,
  staysManual,
} from './edit'
import {
  NOW,
  TOMORROW,
  at,
  createContext,
  createPlan,
  item,
  loop,
  queue,
  show,
  slot,
} from './editFixtures'
import type { TimelinePlan } from './types'

const ctx = () => createContext()
const loopOf = (plan: TimelinePlan, id: string) => queueById(plan, id)?.loop

describe('定时', () => {
  it('认得出几种写法，乱填的是 null', () => {
    expect(['8', '8:30', '0830', '20：15'].map(parseMinute)).toEqual([480, 510, 510, 1215])
    expect(['99', '99:99', '24', 'x', ''].map(parseMinute)).toEqual([null, null, null, null, null])
    expect(parseMinutes('6 12，18:30、23 99 12')).toEqual([360, 720, 1110, 1380])
  })

  it('挪一个时间；挪过零点，哪几天跑跟着挪', () => {
    const plan = createPlan()
    expect(show(moveSlot(plan, 'gi', 's1140', at(20, 15)), 'main')).toContain('gi 20:15')
    expect(moveSlot(plan, 'gi', 'nope', at(8))).toBe(plan)
    const days = [true, false, false, false, false, false, false]
    const monday = setSlotDays(plan, 'gi', 's1140', days)
    const next = moveSlot(monday, 'gi', 's1140', TOMORROW + 5, at(23, 58))
    expect(queueById(next, 'gi')?.slots).toMatchObject([
      { minute: 5, days: [false, true, false, false, false, false, false] },
    ])
  })

  it('一次写几个：第一个改自己，其余挨着加，已有的不重复加', () => {
    const plan = createPlan()
    const times = parseMinutes('6 12 18:30 23')
    expect(show(setSlots(plan, 'gi', 's1140', times, ctx()), 'main')).toContain(
      'gi 06:00/12:00/18:30/23:00'
    )
    const daily = setSlots(plan, 'daily', 's300', [at(6), at(17), at(12)], ctx())
    expect(show(daily, 'emu:1')).toContain('a1+a2 06:00/12:00/17:00')
    expect(setSlots(plan, 'gi', 's1140', [], ctx())).toBe(plan)
  })

  it('加一个比最后一个晚 12 小时，撞上已有的往后让一小时', () => {
    const plan = createPlan()
    expect(show(addSlot(plan, 'gi', ctx()), 'main')).toContain('gi 19:00/07:00')
    expect(show(addSlot(plan, 'daily', ctx()), 'emu:1')).toContain('a1+a2 05:00/17:00/06:00')
  })

  it('一个时间都没有的，从它现在的时刻算；二十四个钟点都占了也加得上', () => {
    expect(show(addSlot(createPlan(), 'ba', ctx(), at(18, 2)), 'emu:1')).toContain('ba 06:00 ~120')
    const plan = createPlan()
    plan.queues = [
      queue('gi', [item('gi', 'main')], {
        slots: Array.from({ length: 24 }, (_, hour) => slot(at(hour))),
      }),
    ]
    expect(new Set(addSlot(plan, 'gi', ctx()).queues[0]?.slots.map(one => one.minute)).size).toBe(
      25
    )
  })

  it('去掉一个', () => {
    const plan = createPlan()
    expect(show(removeSlot(plan, 'daily', 's300'), 'emu:1')).toContain('a1+a2 17:00')
    expect(removeSlot(plan, 'daily', 'nope')).toBe(plan)
  })

  it('每个时间单独选哪几天，至少留一天', () => {
    const plan = createPlan()
    const workdays = [true, true, true, true, true, false, false]
    const next = setSlotDays(plan, 'daily', 's300', workdays)
    expect(queueById(next, 'daily')?.slots.map(one => one.days)).toEqual([
      workdays,
      Array(7).fill(true),
    ])
    expect(setSlotDays(plan, 'daily', 's300', Array(7).fill(false))).toBe(plan)
    expect(setSlotDays(next, 'daily', 's300', [...workdays])).toBe(next)
  })

  describe('只跑这一次', () => {
    const once = (minute: number, day: number | null, plan = createPlan()) =>
      setSlotOnce(plan, 'gi', plan.queues[3].slots[0].id, day, createContext(minute))
    const slotOf = (plan: TimelinePlan) => queueById(plan, 'gi')!.slots[0]

    it('那一刻过了就往后顺延；改回来是每天，不是只剩那一天', () => {
      expect(slotOf(once(NOW, 0)).once).toBe(0)
      expect(slotOf(once(at(19, 1), 0)).once).toBe(1)
      const on = once(NOW, 2)
      expect(setSlotOnce(on, 'gi', 's1140', 2, ctx())).toBe(on)
      expect(slotOf(once(NOW, null, on))).toMatchObject({ once: null, days: Array(7).fill(true) })
    })

    it('改时间、挪动，那天跟着变；选星期就不再是一次', () => {
      const on = once(NOW, 0)
      expect(slotOf(setSlots(on, 'gi', 's1140', [at(20)], ctx())).once).toBe(0)
      expect(slotOf(setSlots(on, 'gi', 's1140', [at(8)], ctx())).once).toBe(1)
      const target = { kind: 'at' as const, lane: 'main', minute: TOMORROW + at(6) }
      const moved = moveItems(on, ['gi'], target, { from: at(19) }, ctx()).plan
      expect(slotOf(moved)).toMatchObject({ once: 1, minute: at(6) })
      expect(slotOf(moveSlot(on, 'gi', 's1140', TOMORROW + 5, at(23))).once).toBe(1)
      const days = [true, ...Array(6).fill(false)]
      expect(slotOf(setSlotDays(on, 'gi', 's1140', days))).toMatchObject({ once: null, days })
    })
  })

  it('只跑一次的单独一块：时间轴上建的跑完就删，旧页面配好的留成手动', () => {
    const plan = createPlan()
    const kept = (uid: string, fromTimeline: boolean) =>
      staysManual(plan, {
        ...queueById(plan, 'gi')!,
        saved: { uid, Info: {}, Cycle: {}, fromTimeline },
      })
    expect(kept('gi', false)).toBe(true)
    expect(kept('gi', true)).toBe(false)
    // 新建还没存的；从别的队列拆出来的带着那条的原样
    expect(staysManual(plan, queueById(plan, 'gi')!)).toBe(false)
    expect(kept('daily', false)).toBe(false)
  })

  it('接在别人后面的，自己加了时间、启动时跑、循环，就不接了', () => {
    const chain = setGap(createPlan(), 'a2', 5, ctx())
    const { id } = chain.queues.at(-1)!
    expect(queueById(chain, id)?.follow).toEqual({ queueId: 'daily', minutes: 5 })
    for (const next of [
      addSlot(chain, id, ctx()),
      setStartup(chain, id, 'Always'),
      setLoop(chain, id, {}, ctx()),
    ]) {
      expect(queueById(next, id)?.follow).toBeNull()
    }
    expect(setLoop(chain, id, null, ctx())).toBe(chain)
  })

  it('启动时', () => {
    const plan = setStartup(createPlan(), 'gi', 'DailyFirst')
    expect(show(plan, 'main')).toContain('gi 19:00 DailyFirst')
    expect(setStartup(plan, 'gi', 'DailyFirst')).toBe(plan)
    // 旧页面给接在后面的开的，换一种不影响它接着谁
    const both = createPlan()
    Object.assign(both.queues[3], { startup: 'Always', follow: { queueId: 'daily', minutes: 5 } })
    expect(setStartup(both, 'gi', 'DailyFirst').queues[3].follow).not.toBeNull()
  })

  it('单独拆出一个时间，账号和动作都带上，只有一个时间的不用拆', () => {
    const plan = setPower(createPlan(), 'daily', 'Sleep', 5)
    const { plan: next, itemIds } = splitSlot(plan, 'daily', 's1020', ctx())
    expect(show(next, 'emu:1')).toEqual(['a1+a2 05:00 →Sleep', 'ba ~120', 'a1+a2 17:00 →Sleep'])
    expect(itemIds).toHaveLength(2)
    expect(next.queues.at(-1)).toMatchObject({ name: '方舟主号', powerDelay: 5 })
    expect(splitSlot(plan, 'gi', 's1140', ctx()).plan).toBe(plan)
  })
})

describe('循环', () => {
  it('有没有定时都一样，打开后从现在等一个间隔；定时留着，各跑各的', () => {
    const plan = setLoop(createPlan(), 'gi', {}, ctx())
    expect(loopOf(plan, 'gi')).toEqual(loop(120))
    expect(show(plan, 'main')).toContain('gi 19:00 ~120')
  })

  it('改间隔、挪定时，手动指定的下次都不动', () => {
    const own = setLoop(createPlan(), 'gi', { next: at(23) }, ctx())
    const target = { kind: 'at' as const, lane: 'main', minute: at(20) }
    const moved = moveItems(own, ['gi'], target, { slotId: 's1140' }, ctx()).plan
    expect(loopOf(setLoop(moved, 'gi', { every: 60 }, ctx()), 'gi')).toEqual(
      loop(60, { next: at(23) })
    )
  })

  describe('从跑完算起', () => {
    // 后端每次跑完都把下次写进来
    const next = NOW + 60
    const own = setLoop(createPlan(), 'ba', { anchor: 'finish', next }, ctx())
    const nextOf = (change: Parameters<typeof setLoop>[2], plan = own) =>
      loopOf(setLoop(plan, 'ba', change, ctx()), 'ba')?.next

    it('改间隔，下次跟着挪，不会挪到过去；正跑着的那个不动', () => {
      expect(loopOf(own, 'ba')).toEqual(loop(120, { anchor: 'finish', next }))
      expect(nextOf({ every: 150 })).toBe(next + 30)
      expect(nextOf({ every: 10 })).toBe(NOW + 1)
      // 跑着的时候后端一直把它推在十分钟以内，改了就当成用户指定的
      const held = setLoop(own, 'ba', { next: NOW + 9 }, ctx())
      expect(nextOf({ every: 150 }, held)).toBe(NOW + 9)
    })

    it('换回从开始算起，清掉后端写的下次', () => {
      expect(nextOf({ anchor: 'start' })).toBeNull()
      expect(nextOf({ anchor: 'start', next: NOW + 30 })).toBe(NOW + 30)
    })
  })

  it('挪下次，间隔不变；间隔收在一分钟到一周', () => {
    const plan = createPlan()
    expect(loopOf(setLoop(plan, 'ba', { next: at(18, 30) }, ctx()), 'ba')).toEqual(
      loop(120, { next: at(18, 30) })
    )
    expect(loopOf(setLoop(plan, 'ba', { every: 99999 }, ctx()), 'ba')?.every).toBe(10080)
    expect(loopOf(setLoop(plan, 'ba', { every: 0 }, ctx()), 'ba')?.every).toBe(1)
    expect(setLoop(plan, 'ba', { every: 120 }, ctx())).toBe(plan)
  })

  it('关掉：有定时的留着定时，没有的留下原来的下次', () => {
    const on = setLoop(createPlan(), 'gi', {}, ctx())
    expect(setLoop(on, 'gi', null, ctx())).toEqual(createPlan())
    expect(show(setLoop(createPlan(), 'ba', null, ctx(), at(18) + 0.4), 'emu:1')).toContain(
      'ba 18:00'
    )
    // 说不出下次的，放在半小时后
    expect(show(setLoop(createPlan(), 'ba', null, ctx()), 'emu:1')).toContain('ba 17:55')
  })
})

describe('整条队列', () => {
  it('停用再启用', () => {
    const plan = createPlan()
    const off = setPaused(plan, 'ef', true)
    expect(show(off, 'main')).toContain('ef 20:45 →Reboot 停用')
    expect(setPaused(off, 'ef', false)).toEqual(plan)
    expect(setPaused(plan, 'ef', false)).toBe(plan)
  })

  it('改名；清空就用第一块的名字', () => {
    const plan = setName(createPlan(), 'daily', ' 日常 ', ctx())
    expect(queueById(plan, 'daily')?.name).toBe('日常')
    expect(queueById(setName(plan, 'daily', '  ', ctx()), 'daily')?.name).toBe('方舟主号')
  })

  it('完成后的动作：换、去掉、改延时', () => {
    const plan = createPlan()
    const sleep = setPower(plan, 'ef', 'Sleep', 3)
    expect(queueById(sleep, 'ef')).toMatchObject({ power: 'Sleep', powerDelay: 3 })
    expect(queueById(setPower(sleep, 'ef', 'Shutdown'), 'ef')?.powerDelay).toBe(3)
    expect(queueById(setPower(plan, 'ef', 'Reboot', 0), 'ef')?.powerDelay).toBe(1)
    expect(show(setPower(plan, 'ef', null), 'main')).toContain('ef 20:45')
    expect(setPower(plan, 'ef', 'Reboot')).toBe(plan)
  })

  it('动作放在空处是一条定时的，去掉动作就整条没了', () => {
    const plan = insertPower(createPlan(), { signal: 'Shutdown', name: '关机' }, at(20, 30), ctx())
    const timer = plan.queues.at(-1)
    expect(timer).toMatchObject({ name: '关机', items: [], power: 'Shutdown', powerDelay: 1 })
    expect(show(plan)).toContain('20:30 →Shutdown')
    expect(setPower(plan, timer?.id ?? '', null)).toEqual(createPlan())
    expect(dropQueue(plan, timer?.id ?? '')).toEqual(createPlan())
  })

  it('动作挪到别的队列最后，延时跟着走，原来有的换掉', () => {
    const name = '重启'
    const plan = setPower(setPower(createPlan(), 'ef', 'Reboot', 3), 'bk', 'Sleep')
    const next = movePower(plan, 'ef', { kind: 'queue', queueId: 'bk' }, { name }, ctx())
    expect(queueById(next, 'ef')?.power).toBeNull()
    expect(queueById(next, 'bk')).toMatchObject({ power: 'Reboot', powerDelay: 3 })
  })

  it('动作挪到空处成一条定时的，再挪只改时间，再贴回去就没有那条了', () => {
    const name = '重启'
    const own = movePower(createPlan(), 'ef', { kind: 'at', minute: at(22) }, { name }, ctx())
    expect(show(own)).toEqual(expect.arrayContaining(['ef 20:45', '22:00 →Reboot']))
    const id = own.queues.at(-1)?.id ?? ''
    const later = movePower(own, id, { kind: 'at', minute: at(23) }, { name }, ctx())
    expect(later.queues).toHaveLength(own.queues.length)
    expect(show(later)).toContain('23:00 →Reboot')
    const back = movePower(later, id, { kind: 'queue', queueId: 'ef' }, { name }, ctx())
    expect(back).toEqual(createPlan())
  })

  it('只在某几天的动作挪到另一天，星期跟着挪', () => {
    const plan = createPlan()
    const weekdays = [true, true, true, true, true, false, false]
    const slots = [slot(at(22), { days: weekdays })]
    plan.queues = [queue('off', [], { power: 'Sleep', slots })]
    const target = { kind: 'at', minute: TOMORROW + at(1) } as const
    const next = movePower(plan, 'off', target, { name: '睡眠', from: at(22) }, ctx())
    const days = [false, true, true, true, true, true, false]
    expect(next.queues[0]?.slots).toMatchObject([{ minute: at(1), days }])
  })

  it('加一行，已经有的不重复加', () => {
    const plan = createPlan()
    const lane = { id: 'emu:3', kind: 'emulator' as const, name: '模拟器 3' }
    expect(addLane(plan, lane).lanes.at(-1)).toEqual(lane)
    expect(addLane(plan, { ...lane, id: 'main' })).toBe(plan)
  })
})
