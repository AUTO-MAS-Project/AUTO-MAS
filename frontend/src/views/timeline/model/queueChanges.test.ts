import { afterEach, beforeEach, describe, expect, it } from 'vite-plus/test'
import { setHostUtcOffset } from '@/utils/hostTime'
import {
  ALL,
  backend,
  diff,
  edit,
  find,
  item,
  newFile,
  newItem,
  newQueue,
  readPlan,
  seedBackend,
  time,
} from './queueFixtures'
import { dropQueue, insertItem, removeItem } from './edit'
import type { TimelineItem, TimelineQueue } from './types'

beforeEach(() => {
  setHostUtcOffset(8 * 60)
  seedBackend()
})
afterEach(() => setHostUtcOffset(null))

describe('第一次拖下去', () => {
  it('只写名字、定时、托管，别的都用后端默认值', () => {
    const plan = edit(it => it.queues.push(newQueue('maa', [newItem('maa', 'emu:e1')])))
    expect(diff(plan)).toEqual([
      {
        op: 'create',
        ref: 'maa',
        queue: {
          Info: { TimeEnabled: true, Name: 'maa' },
          TimeSet: [{ uid: null, Info: { Time: '2000-01-01T19:00:00+08:00' } }],
          QueueItem: [{ uid: null, Info: { ScriptId: 'maa' }, Schedule: {} }],
        },
      },
    ])
  })

  it('只拖一个账号、放到会话那一行', () => {
    const items = [newItem('hsr', 'user:7', { users: ['u2'] })]
    const [write] = diff(edit(it => it.queues.push(newQueue('q', items))))
    expect(write).toMatchObject({
      queue: {
        QueueItem: [
          { Info: { ScriptId: 'hsr', UserIds: ['u2'], ExecutionSession: 'local_user:7' } },
        ],
      },
    })
  })
})

describe('脚本文件是队列的运行前、运行后脚本', () => {
  const FILE = 'D:\\a.ps1'

  it('新建只写队列自己的字段，读回来还是那一块', () => {
    const plan = edit(it => it.queues.push(newQueue('new', [newFile('new', FILE)])))
    const [write] = diff(plan)
    expect(write).toEqual({
      op: 'create',
      ref: 'new',
      queue: {
        Info: { TimeEnabled: true, Name: 'new', IfScriptBeforeTask: true, ScriptBeforeTask: FILE },
        TimeSet: [{ uid: null, Info: { Time: '2000-01-01T19:00:00+08:00' } }],
      },
    })
    const { new: id } = backend.apply([write])
    expect(find(readPlan(), id).items).toMatchObject([
      { id: `${id}/before`, file: FILE, role: 'before', scriptId: null, lane: 'bg:1' },
    ])
  })

  it('换文件只发路径；粘在尾上的写成运行后', () => {
    const plan = edit(it => {
      find(it, '文件').items[0].file = FILE
      find(it, 'A').items.push(newFile('A', FILE, 'after'))
    })
    const after = { IfScriptAfterTask: true, ScriptAfterTask: FILE }
    expect(diff(plan)).toEqual([
      { op: 'update', queueId: 'A', queue: { Info: after } },
      { op: 'update', queueId: '文件', queue: { Info: { ScriptBeforeTask: FILE } } },
    ])
  })

  it('去掉只关开关，路径留着，旧页面里再打开还是它', () => {
    backend.apply(diff(edit(it => find(it, 'A').items.shift())))
    expect(backend.source.data.A.Info).toMatchObject({
      IfScriptBeforeTask: false,
      ScriptBeforeTask: 'D:\\pre.bat',
    })
  })
})

describe('脚本文件夹在两个托管中间', () => {
  const FILE = 'D:\\mid.ps1'
  const ctx = {
    now: 600,
    newId: () => crypto.randomUUID(),
    nameOf: (it: TimelineItem) => it.scriptId ?? '脚本',
  }
  /** A 是 pre.bat → maa → hsr，往中间插一个 */
  const insertMiddle = () => {
    const plan = readPlan()
    const { id: itemId } = find(plan, 'A').items[1]
    const file = { scriptId: null, file: FILE }
    return insertItem(plan, file, { kind: 'after', itemId }, ctx).plan
  }
  const stored = () => Object.entries(backend.source.data)

  it('从那里拆成三条，后两条紧接着前一条；动作、接在后面的都归最后一条', () => {
    backend.apply(
      diff(
        edit(it => {
          find(it, 'A').power = 'Sleep'
          it.queues.push({
            ...newQueue('C', [newItem('m9a', 'emu:e2')]),
            slots: [],
            follow: { queueId: 'A', minutes: 15 },
          })
        })
      )
    )
    const writes = diff(insertMiddle())
    expect(writes.map(({ op }) => op).sort()).toEqual(['create', 'create', 'update', 'update'])
    const created = Object.values(backend.apply(writes))
    const [own, next] = created
    const infoOf = (id: string) => backend.source.data[id].Info
    expect(infoOf(own)).toMatchObject({
      Name: '脚本',
      TimeEnabled: false,
      IfScriptBeforeTask: true,
      ScriptBeforeTask: FILE,
      FollowQueueId: 'A',
      FollowMinutes: 0,
      AfterAccomplish: 'NoAction',
    })
    expect(infoOf(next)).toMatchObject({
      Name: 'hsr',
      IfScriptBeforeTask: false,
      FollowQueueId: own,
      FollowMinutes: 0,
      AfterAccomplish: 'Sleep',
    })
    expect(infoOf('A')).toMatchObject({ TimeEnabled: true, AfterAccomplish: 'NoAction' })
    expect(stored().find(([, { Info }]) => Info?.Name === 'C')?.[1].Info?.FollowQueueId).toBe(next)

    // 读回来还是一条
    const plan = readPlan()
    expect(plan.queues.map(({ name }) => name)).toEqual(['早班', '循环', '备份', 'C'])
    expect(find(plan, 'A')).toMatchObject({ power: 'Sleep' })
    expect(find(plan, 'A').items.map(({ file, scriptId }) => file ?? scriptId)).toEqual([
      'D:\\pre.bat',
      'maa',
      FILE,
      'hsr',
    ])
    expect(plan.queues.at(-1)?.follow?.queueId).toBe('A')
    expect(diff(plan)).toEqual([])
  })

  it('拿走中间的，合回一条，多出来的两条删掉', () => {
    const before = backend.contents()
    backend.apply(diff(insertMiddle()))
    const plan = readPlan()
    const file = find(plan, 'A').items[2]
    backend.apply(diff(removeItem(plan, file.id, ctx)))
    expect(backend.contents()).toEqual(before)
  })

  it('停用只停第一条，后面几条没有自己的触发', () => {
    backend.apply(diff(insertMiddle()))
    const writes = diff(edit(it => (find(it, 'A').paused = true)))
    expect(writes).toMatchObject([
      { queueId: 'A', queue: { Info: { TimeEnabled: false, PausedTriggers: ['Time'] } } },
    ])
    backend.apply(writes)
    expect(find(readPlan(), 'A')).toMatchObject({ paused: true, items: { length: 4 } })
  })

  it('别处建的、不是这样拆开的，各画各的', () => {
    const follow = (queueId: string) => ({ slots: [], follow: { queueId, minutes: 0 } })
    const two = newQueue('C', [newItem('m9a', 'emu:e2')])
    const { C } = backend.apply(diff(edit(it => it.queues.push({ ...two, ...follow('A') }))))
    expect(find(readPlan(), C)).toMatchObject({ follow: { queueId: 'A', minutes: 0 } })
    expect(diff(readPlan())).toEqual([])
    // 互相接着的当成没接
    backend.source.data.A.Info!.FollowQueueId = C
    expect(readPlan().queues.every(queue => queue.follow === null)).toBe(true)
  })
})

describe('只跑这一次', () => {
  it('写日期，星期只留那一天；改回按星期就把日期去掉', () => {
    // 今天是周三，第 2 天是周五
    const [write] = diff(edit(it => (find(it, 'A').slots[1].once = 2)))
    expect(write).toMatchObject({
      queue: { TimeSet: [{ Info: {} }, { Info: { Days: ['Friday'], OnceDate: '2026-12-25' } }] },
    })
    backend.apply([write])
    const read = find(readPlan(), 'A').slots[1]
    expect(read).toMatchObject({ once: 2, minute: 19 * 60, enabled: true })
    const back = edit(it => Object.assign(find(it, 'A').slots[1], { once: null, days: [...ALL] }))
    backend.apply(diff(back))
    const id = find(readPlan(), 'A').slots[1].id
    const { Days, OnceDate } = backend.source.data.A.TimeSet!.data[id].Info!
    expect([Days, OnceDate]).toEqual([expect.objectContaining({ length: 7 }), null])
  })

  it('那天还在一周以后的，后端先把星期清空；改回每周同一天，星期要再说一遍', () => {
    const wednesday = ALL.map((_, i) => i === 2)
    const weekly = edit(it => (find(it, 'A').slots[1].days = wednesday))
    backend.apply(diff(weekly))
    const contents = backend.contents()
    backend.apply(diff(edit(it => (find(it, 'A').slots[1].once = 7))))
    const { id } = find(readPlan(), 'A').slots[1]
    expect(backend.source.data.A.TimeSet!.data[id].Info!.Days).toEqual([])
    backend.apply(diff(weekly))
    expect(backend.contents()).toEqual(contents)
  })
})

describe('隔几分钟', () => {
  const follow = (queueId: string, minutes = 15) => ({ slots: [], follow: { queueId, minutes } })
  const chained = (id: string, front: string) => ({
    ...newQueue(id, [newItem('m9a', 'emu:e2')]),
    ...follow(front),
  })

  it('接在已有的后面写它的 id，三种触发都关', () => {
    const [write] = diff(edit(it => it.queues.push(chained('C', 'A'))))
    expect(write).toMatchObject({
      op: 'create',
      queue: { Info: { FollowQueueId: 'A', FollowMinutes: 15 } },
    })
    const { C } = backend.apply([write])
    expect(backend.source.data[C].Info).toMatchObject({
      TimeEnabled: false,
      CycleEnabled: false,
      StartUpMode: 'Never',
    })
    expect(find(readPlan(), C)).toMatchObject({ follow: { queueId: 'A', minutes: 15 }, slots: [] })
  })

  it('接在同一批新建的后面写 followRef，新建的、原有的都行', () => {
    const plan = edit(it => {
      it.queues.unshift(chained('D', 'C'))
      it.queues.push(newQueue('C', [newItem('maa', 'emu:e1')]))
      Object.assign(find(it, 'B'), { follow: follow('C').follow, loop: null, startup: 'Never' })
    })
    const writes = diff(plan)
    expect(writes).toMatchObject([
      { op: 'create', ref: 'D', followRef: 'C' },
      { op: 'update', queueId: 'B', followRef: 'C' },
      { op: 'create', ref: 'C' },
    ])
    expect(JSON.stringify(writes)).not.toContain('FollowQueueId')
    const { C, D } = backend.apply(writes)
    expect([D, 'B'].map(id => find(readPlan(), id).follow?.queueId)).toEqual([C, C])
  })

  it('停用写空的，恢复写 null；定时的写成空的不算停用', () => {
    const { C } = backend.apply(diff(edit(it => it.queues.push(chained('C', 'A')))))
    backend.apply(diff(edit(it => (find(it, C).paused = true))))
    expect(backend.source.data[C].Info!.PausedTriggers).toEqual([])
    expect(find(readPlan(), C).paused).toBe(true)
    const [write] = diff(edit(it => (find(it, C).paused = false)))
    expect(write).toMatchObject({ queue: { Info: { PausedTriggers: null } } })
  })

  it('前一条跑完、后端临时打开了循环：不当成循环，改别的也不关掉；停用才关', () => {
    const { C } = backend.apply(diff(edit(it => it.queues.push(chained('C', 'A')))))
    const { Info, Cycle } = backend.source.data[C]
    Info!.CycleEnabled = true
    Cycle!.NextRunAtOverride = '2026-12-23T15:20:30+08:00'
    expect(find(readPlan(), C).loop).toBeNull()
    const [rename] = diff(edit(it => (find(it, C).name = '改名')))
    expect(rename).toEqual({ op: 'update', queueId: C, queue: { Info: { Name: '改名' } } })
    const [pause] = diff(edit(it => (find(it, C).paused = true)))
    expect(pause).toMatchObject({ queue: { Info: { CycleEnabled: false, PausedTriggers: [] } } })
  })

  describe('前一条跑完了，在等的这几分钟里', () => {
    /** C 接在 front 后面，后端给它排好了 10:05 */
    const waiting = (front: string) => {
      const { C } = backend.apply(diff(edit(it => it.queues.push(chained('C', front)))))
      backend.source.data[C].Info!.CycleEnabled = true
      backend.source.data[C].Cycle!.NextRunAtOverride = '2026-12-23T10:05:00+08:00'
      return C
    }
    const after = (id: string) => {
      const { Info, Cycle } = backend.source.data[id]
      return { on: Info!.CycleEnabled, next: Cycle!.NextRunAtOverride }
    }

    it.each([
      ['停用', (queue: TimelineQueue) => (queue.paused = true)],
      [
        '改成到点跑',
        (queue: TimelineQueue) =>
          Object.assign(queue, { follow: null, slots: newQueue('C', []).slots }),
      ],
      ['改接到别的后面', (queue: TimelineQueue) => (queue.follow!.queueId = '文件')],
    ])('%s再撤销：那一刻过了就等下一次，没过的接着等', (_, change) => {
      const C = waiting('A')
      const plan = readPlan()
      const start = structuredClone(backend.source)
      const undoAt = (now: number) => {
        backend.source = structuredClone(start)
        backend.apply(diff(edit(it => change(find(it, C)))))
        expect(after(C).on).toBe(false)
        backend.apply(diff(plan, readPlan(), now))
        expect(find(readPlan(), C)).toMatchObject({ paused: false, follow: { queueId: 'A' } })
        return after(C)
      }
      expect(undoAt(10 * 60 + 10).on).toBe(false)
      expect(undoAt(10 * 60 + 4)).toEqual({ on: true, next: '2026-12-23T10:05:00+08:00' })
    })

    it('刚到点、定时器还没受理时改别的，不把这一次关掉', () => {
      const C = waiting('A')
      const write = diff(
        edit(it => (find(it, C).name = '改名')),
        readPlan(),
        10 * 60 + 5.2
      )
      expect(write).toEqual([{ op: 'update', queueId: C, queue: { Info: { Name: '改名' } } }])
    })

    it('移除前一条，继承来的循环开着，下次按前一条的来，关着的定时不跟过来', () => {
      const C = waiting('B')
      backend.apply(diff(dropQueue(readPlan(), 'B')))
      expect(find(readPlan(), C)).toMatchObject({ follow: null, loop: { every: 120 }, slots: [] })
      expect(after(C)).toEqual({ on: true, next: '2026-12-23T15:20:30+08:00' })
    })

    it('移除一串中间那条又撤销，最后一条正等着的那一次照样跑', () => {
      const { M } = backend.apply(diff(edit(it => it.queues.push(chained('M', 'A')))))
      const C = waiting(M)
      const plan = readPlan()
      backend.apply(diff(dropQueue(plan, M)))
      expect(find(readPlan(), C)).toMatchObject({ follow: { queueId: 'A' } })
      const created = backend.apply(diff(plan, readPlan(), 10 * 60 + 4))
      expect(find(readPlan(), C)).toMatchObject({ follow: { queueId: created[M] } })
      expect(after(C)).toEqual({ on: true, next: '2026-12-23T10:05:00+08:00' })
    })

    it('改接到别的后面，不再等原来那一次', () => {
      const C = waiting('A')
      backend.apply(diff(edit(it => (find(it, C).follow!.queueId = '文件'))))
      expect(after(C).on).toBe(false)
    })
  })

  it('旧页面里关了定时、留着几点的，移除前一条时打开总开关，留着的还是不跑', () => {
    const { C } = backend.apply(diff(edit(it => it.queues.push(chained('C', 'A')))))
    const { TimeSet } = backend.source.data[C]
    TimeSet!.order.push({ uid: 'x' })
    TimeSet!.data.x = time('03:00')
    backend.apply(diff(dropQueue(readPlan(), 'A')))
    expect(backend.source.data[C].Info).toMatchObject({ TimeEnabled: true, FollowQueueId: null })
    const slots = find(readPlan(), C).slots.map(({ minute, enabled }) => [minute, enabled])
    expect(slots).toEqual([
      [180, false],
      [450, true],
      [1140, true],
    ])
  })

  it('那一条哪边都没有了，写成没接', () => {
    const [write] = diff(edit(it => it.queues.push(chained('C', '没有'))))
    expect(write).toMatchObject({ queue: { Info: { FollowQueueId: null } } })
    expect(write).not.toHaveProperty('followRef')
  })
})

describe('只发变了的', () => {
  it('没改就什么都不发', () => {
    expect(diff(readPlan())).toEqual([])
    expect(diff(structuredClone(readPlan()))).toEqual([])
  })

  it('改时间只换钟点，日期和秒留着，别的定时和项不带字段', () => {
    const plan = edit(it => (find(it, 'A').slots[0].minute = 8 * 60))
    const [first, second] = find(plan, 'A').slots
    expect(diff(plan)).toEqual([
      {
        op: 'update',
        queueId: 'A',
        queue: {
          TimeSet: [
            { uid: first.id, Info: { Time: '2000-01-01T08:00:20+08:00' } },
            { uid: second.id, Info: {} },
          ],
        },
      },
    ])
  })

  it('换行、预计时长写到对应字段', () => {
    const plan = edit(it =>
      Object.assign(find(it, 'A').items[2], { lane: 'desktop', estimate: 25 })
    )
    const [write] = diff(plan)
    expect(write).toMatchObject({ op: 'update', queueId: 'A' })
    const items = write.op === 'update' ? write.queue.QueueItem! : []
    expect(items.map(entry => entry.Info)).toEqual([
      {},
      {},
      { ExecutionSession: 'child_session', ExpectedMinutes: 25 },
    ])
  })

  it('托管换了默认的地方，不改行就不会把会话钉死', () => {
    const old = readPlan()
    backend.source.scripts[2].lane = 'emu:e9'
    const fresh = readPlan()
    expect(find(fresh, 'B').items[0].lane).toBe('emu:e9')
    expect(diff(old, fresh)).toEqual([])
  })

  it('没开定时的队列改别的，不会打开留着的定时', () => {
    const plan = edit(it => {
      const { slots } = find(it, 'B')
      slots.push({ id: 'n', minute: 600, days: [...ALL], once: null, enabled: true })
    })
    backend.apply(diff(plan))
    expect(find(readPlan(), 'B').slots.map(slot => slot.enabled)).toEqual([false, true])
  })
})

describe('停用和启用', () => {
  it('停用把触发都关掉、记下原来开着哪几个，启用时还原', () => {
    const before = backend.contents()
    backend.apply(diff(edit(it => (find(it, 'B').paused = true))))
    expect(backend.source.data.B.Info).toMatchObject({
      TimeEnabled: false,
      CycleEnabled: false,
      StartUpMode: 'Never',
      PausedTriggers: ['Cycle', 'DailyFirst'],
    })
    expect(find(readPlan(), 'B')).toMatchObject({ paused: true, startup: 'DailyFirst' })
    backend.apply(diff(edit(it => (find(it, 'B').paused = false))))
    expect(backend.contents()).toEqual(before)
  })

  it('关掉的循环再打开，手动挪过的下次跟着再说一遍，不然后端从头数', () => {
    const before = readPlan()
    backend.apply(diff(edit(it => (find(it, 'B').loop = null))))
    const [write] = diff(edit(it => (find(it, 'B').loop = find(before, 'B').loop)))
    expect(write).toMatchObject({
      queue: {
        Info: { CycleEnabled: true },
        Cycle: { NextRunAtOverride: '2026-12-23T15:20:30+08:00' },
      },
    })
  })

  it('停用时改循环、关掉启动时，启用后按改过的来', () => {
    backend.apply(diff(edit(it => (find(it, 'B').paused = true))))
    backend.apply(diff(edit(it => Object.assign(find(it, 'B'), { startup: 'Always', loop: null }))))
    expect(backend.source.data.B.Info).toMatchObject({
      CycleEnabled: false,
      StartUpMode: 'Never',
      PausedTriggers: ['Always'],
    })
  })

  it('旧页面直接打开了一种，就不算停用；下次写它时把记着的清掉', () => {
    backend.apply(diff(edit(it => (find(it, 'B').paused = true))))
    backend.source.data.B.Info!.TimeEnabled = true
    expect(find(readPlan(), 'B')).toMatchObject({ paused: false, loop: null, startup: 'Never' })
    expect(diff(readPlan())).toEqual([])
    backend.apply(diff(edit(it => (find(it, 'B').name = '改名'))))
    expect(backend.source.data.B.Info).toMatchObject({ TimeEnabled: true, PausedTriggers: null })
  })
})

describe('项在队列之间挪动', () => {
  it('旧队列里删，新队列里带着原来全部字段新建', () => {
    const maa = backend.source.data.A.QueueItem!.order[1].uid
    Object.assign(backend.source.data.A.QueueItem!.data[maa].Info!, { Later: '以后的新字段' })
    const plan = edit(it => {
      const [moved] = find(it, 'A').items.splice(1, 1)
      find(it, 'B').items.push(moved)
    })
    backend.apply(diff(plan))
    const { A, B } = backend.source.data
    expect(A.QueueItem!.data[maa]).toBeUndefined()
    // 没选托管的空行还在原来那一块后面
    const rows = B.QueueItem!.order.map(({ uid }) => B.QueueItem!.data[uid].Info)
    expect(rows).toMatchObject([
      { ScriptId: 'm9a' },
      { ScriptId: '-' },
      { ScriptId: 'maa', UserIds: ['u1'], Later: '以后的新字段' },
    ])
  })

  it('拆成两条，画不出来的那项只留在原来那条', () => {
    const plan = edit(it => {
      const queue = find(it, 'A')
      const items = queue.items.splice(2)
      it.queues.push({ ...structuredClone(queue), id: 'C', name: 'C', items })
    })
    const created = backend.apply(diff(plan))
    expect(backend.source.data.A.QueueItem!.order).toHaveLength(2)
    expect(backend.source.data[created.C].QueueItem!.order).toHaveLength(1)
  })
})

describe('画不出来的项', () => {
  /** 运行前脚本总在最前，托管倒过来 */
  const swap = ({ items }: TimelineQueue) => items.push(...items.splice(1).reverse())
  const scriptsOf = (id: string) => {
    const { order, data } = backend.source.data[id].QueueItem!
    return order.map(({ uid }) => data[uid].Info!.ScriptId)
  }

  it('改别的、调先后都留在队列里', () => {
    backend.apply(diff(edit(it => swap(find(it, 'A')))))
    expect(scriptsOf('A')).toEqual(['nodevice', 'hsr', 'maa'])
  })

  it('整条并进别的队列时跟着旁边那一块走，整条删掉才一起删', () => {
    backend.apply(
      diff(
        edit(it => {
          find(it, 'B').items.push(...find(it, 'A').items.slice(1))
          it.queues = it.queues.filter(queue => queue.id !== 'A')
        })
      )
    )
    expect(backend.source.data.A).toBeUndefined()
    expect(scriptsOf('B')).toEqual(['m9a', '-', 'nodevice', 'maa', 'hsr'])

    backend.apply(diff(edit(it => (it.queues = []))))
    expect(Object.keys(backend.source.data)).toEqual(['手动'])
  })

  it('别处刚加的项和定时，时间轴还没读到，也不会被整组替换掉', () => {
    const before = readPlan()
    const { QueueItem, TimeSet } = backend.source.data.A
    QueueItem!.order.push({ uid: 'x' })
    QueueItem!.data.x = { ...item('m9a'), lane: 'emu:e2' }
    TimeSet!.order.push({ uid: 'y' })
    TimeSet!.data.y = time('01:00')
    const after = structuredClone(before)
    swap(after.queues[0])
    after.queues[0].slots.reverse()
    backend.apply(diff(after, before))
    expect(scriptsOf('A')).toEqual(['nodevice', 'hsr', 'm9a', 'maa'])
    expect(backend.source.data.A.TimeSet!.order.at(-1)).toEqual({ uid: 'y' })
  })
})
