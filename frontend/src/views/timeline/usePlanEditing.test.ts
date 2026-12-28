import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, effectScope, nextTick, shallowRef, triggerRef } from 'vue'
import { setHostUtcOffset } from '@/utils/hostTime'
import { createClock, DAY } from './model/clock'
import * as edits from './model/edit'
import { FakeQueueBackend } from './model/fakeQueueBackend'
import { planFromQueues } from './model/queues'
import type { QueueWrite } from './model/queueFields'
import type { TimelineItem, TimelinePlan, TimelineScript } from './model/types'
import { usePlanEditing } from './usePlanEditing'

const scripts: TimelineScript[] = ['a', 'b'].map(id => ({
  id,
  name: `托管 ${id}`,
  type: 'General',
  users: [],
  lane: 'main',
  lanes: ['main'],
  takesTurns: false,
  estimate: 30,
}))
const lanes = [{ id: 'main', kind: 'desktop' as const, name: '前台' }]

function setup() {
  const clock = shallowRef(createClock(new Date(2026, 11, 23, 9)))
  const backend = shallowRef(new FakeQueueBackend(scripts))
  const saved = computed(() => ({
    plan: planFromQueues({ ...backend.value.read(), lanes, clock: clock.value }).plan,
    source: backend.value.source,
  }))
  const apply = vi.fn(async (writes: QueueWrite[]) => backend.value.apply(writes))
  const reload = vi.fn(async () => triggerRef(backend))
  const onError = vi.fn()
  const onUnread = vi.fn()
  const renamed = new Map<string, string>()
  const scope = effectScope()
  const editing = scope.run(() =>
    usePlanEditing({
      saved,
      clock: computed(() => clock.value),
      apply,
      reload,
      onError,
      onUnread,
      onRenamed: ids => ids.forEach((to, from) => renamed.set(from, to)),
    })
  )!
  let seq = 0
  const ctx: edits.EditContext = {
    now: 9 * 60,
    newId: () => `temp-${++seq}`,
    nameOf: (item: TimelineItem) => item.scriptId ?? '',
  }
  const add = (scriptId: string, minute: number) => (plan: TimelinePlan) =>
    edits.insertItem(plan, { scriptId, file: null }, { kind: 'at', lane: 'main', minute }, ctx).plan
  const settle = async () => {
    await vi.waitFor(() => expect(editing.saving.value).toBe(false))
    await nextTick()
  }
  const slots = (plan: TimelinePlan) =>
    plan.queues.map(queue => `${queue.name}@${queue.slots.map(slot => slot.minute).join()}`)
  /** 旧页面、别的窗口或者后端自己改了，时间轴重新读到 */
  const elsewhere = (writes: QueueWrite[]) => {
    backend.value.apply(writes)
    triggerRef(backend)
  }
  const find = (name: string) => saved.value.plan.queues.find(queue => queue.name === name)!
  const infoOf = (name: string) => backend.value.source.data[find(name).id].Info!
  return {
    clock,
    backend,
    saved,
    apply,
    reload,
    onError,
    onUnread,
    renamed,
    editing,
    ctx,
    scope,
    ...{ add, settle, slots, elsewhere, find, infoOf },
  }
}

describe('先在本地改，再排队写回', () => {
  it('写的途中接着改，不丢也不重复建', async () => {
    const { editing, apply, add, settle, saved, slots } = setup()
    editing.edit(add('a', 600))
    expect(slots(editing.plan.value)).toEqual(['a@600'])
    editing.edit(add('b', 700))
    editing.edit(plan => edits.moveSlot(plan, plan.queues[0].id, plan.queues[0].slots[0].id, 615))
    await settle()
    expect(slots(saved.value.plan)).toEqual(['a@615', 'b@700'])
    expect(editing.plan.value).toBe(saved.value.plan)
    // 第一批只有第一块，后两步合成一批
    expect(apply).toHaveBeenCalledTimes(2)
  })

  it('撤销新建就删掉，重做再建，撤到头不会多出来', async () => {
    const { editing, add, settle, saved, slots } = setup()
    editing.edit(add('a', 600))
    await settle()
    editing.edit(add('b', 700))
    await settle()
    const ids = saved.value.plan.queues.map(queue => queue.id)
    editing.undo()
    await settle()
    // 撤的是第二块，第一块还是原来那条队列，不是删了重建
    expect(saved.value.plan.queues.map(queue => queue.id)).toEqual(ids.slice(0, 1))
    editing.redo()
    await settle()
    expect(slots(saved.value.plan)).toEqual(['a@600', 'b@700'])
    editing.undo()
    editing.undo()
    await settle()
    expect(saved.value.plan.queues).toEqual([])
    expect(editing.canUndo.value).toBe(false)
  })

  it('新建的块存好以后换成后端的 id', async () => {
    const { editing, add, settle, saved, renamed } = setup()
    let temporary = ''
    editing.edit(plan => {
      const next = add('a', 600)(plan)
      temporary = next.queues[0].items[0].id
      return next
    })
    await settle()
    expect(renamed.get(temporary)).toBe(saved.value.plan.queues[0].items[0].id)
  })

  it('脚本文件换了头尾、夹到中间，id 跟着变，选中的跟过去；撤销再跟回来', async () => {
    const { editing, add, settle, saved, renamed, ctx } = setup()
    editing.edit(add('a', 600))
    await settle()
    const [{ id, items }] = saved.value.plan.queues
    const file = { scriptId: null, file: 'D:\\x.bat' }
    const target = { kind: 'after' as const, itemId: items[0].id }
    editing.edit(plan => edits.insertItem(plan, file, target, ctx).plan)
    await settle()
    renamed.clear()
    const next = { scriptId: 'b', file: null }
    const tail = { kind: 'after' as const, itemId: `${id}/after` }
    editing.edit(plan => edits.insertItem(plan, next, tail, ctx).plan)
    await settle()
    const middle = saved.value.plan.queues[0].items[1]
    expect(middle.split).toBeDefined()
    // 先换成临时的，存好以后再换成后端的
    expect(renamed.get(renamed.get(`${id}/after`)!)).toBe(middle.id)
    renamed.clear()
    editing.undo()
    expect(renamed.get(middle.id)).toBe(`${id}/after`)
    await settle()
    expect(saved.value.plan.queues[0].items).toHaveLength(2)
  })

  it('写不进去就退回后端的样子，下一次改不会把失败的那步带上', async () => {
    const { editing, apply, onError, add, settle, saved, slots } = setup()
    apply.mockRejectedValueOnce(new Error('托管不存在'))
    editing.edit(add('a', 600))
    await settle()
    expect(onError).toHaveBeenCalledTimes(1)
    expect(editing.plan.value.queues).toEqual([])
    editing.edit(add('b', 700))
    await settle()
    expect(slots(saved.value.plan)).toEqual(['b@700'])
  })

  it('过了零点再撤销，手动指定的下次还是原来那一刻', async () => {
    const { editing, clock, add, settle, saved, ctx } = setup()
    editing.edit(add('a', 600))
    await settle()
    const { id } = saved.value.plan.queues[0]
    // 用过了的下次不会写回去，得是以后的
    const next = 400 * DAY + 90
    editing.edit(plan => edits.setLoop(plan, id, { next }, ctx))
    await settle()
    editing.edit(plan => edits.setLoop(plan, id, { next: next + 60 }, ctx))
    await settle()
    clock.value = createClock(new Date(2026, 11, 24, 0, 1))
    await nextTick()
    editing.undo()
    await settle()
    expect(saved.value.plan.queues[0].loop?.next).toBe(next - DAY)
  })
})

describe('撤销只退自己那一步，别处改的留着', () => {
  beforeEach(() => setHostUtcOffset(8 * 60))
  afterEach(() => setHostUtcOffset(null))

  const legacy = (name: string, script: string, hour: string): QueueWrite => ({
    op: 'create',
    ref: name,
    queue: {
      Info: { Name: name, TimeEnabled: true },
      TimeSet: [{ uid: null, Info: { Time: `2000-01-01T${hour}:00:00+08:00` } }],
      QueueItem: [{ uid: null, Info: { ScriptId: script }, Schedule: {} }],
    },
  })
  const names = (plan: TimelinePlan) => plan.queues.map(queue => queue.name)

  it('这期间在旧页面建的队列、改的名字和时间都不动', async () => {
    const { editing, add, settle, saved, elsewhere, find, slots, apply } = setup()
    editing.edit(add('a', 600))
    await settle()
    const { id, slots: old } = find('a')
    editing.edit(plan => edits.setPower(plan, id, 'Sleep'))
    await settle()
    elsewhere([
      legacy('旧页面建的', 'b', '20'),
      {
        op: 'update',
        queueId: id,
        queue: {
          Info: { Name: '改了名' },
          TimeSet: [{ uid: old[0].id, Info: { Time: '2000-01-01T21:00:00+08:00' } }],
        },
      },
    ])
    editing.undo()
    await settle()
    expect(apply).toHaveBeenLastCalledWith([
      { op: 'update', queueId: id, queue: { Info: { AfterAccomplish: 'NoAction' } } },
    ])
    expect(names(saved.value.plan)).toEqual(['改了名', '旧页面建的'])
    // 再撤一步：队列是自己加的，删掉；旧页面建的还在
    editing.undo()
    await settle()
    expect(names(saved.value.plan)).toEqual(['旧页面建的'])
    editing.redo()
    await settle()
    expect(slots(saved.value.plan)).toContain('a@600')
    expect(names(saved.value.plan)).toContain('旧页面建的')
  })

  it('别处停用的，撤销别的改动不会把它重新开起来', async () => {
    const { editing, add, settle, elsewhere, find, infoOf } = setup()
    editing.edit(add('a', 600))
    editing.edit(add('b', 700))
    await settle()
    editing.edit(plan => edits.setPower(plan, find('a').id, 'Sleep'))
    await settle()
    const Info = { TimeEnabled: false, PausedTriggers: ['Time' as const] }
    elsewhere([{ op: 'update', queueId: find('b').id, queue: { Info } }])
    editing.undo()
    await settle()
    expect(infoOf('b')).toMatchObject(Info)
  })

  it('同一个地方别处又改过，撤销不盖掉', async () => {
    const { editing, add, settle, saved, elsewhere, find, slots } = setup()
    editing.edit(add('a', 600))
    await settle()
    const { id, slots: old } = find('a')
    editing.edit(plan => edits.moveSlot(plan, id, old[0].id, 660))
    await settle()
    const Info = { Time: '2000-01-01T20:00:00+08:00' }
    elsewhere([{ op: 'update', queueId: id, queue: { TimeSet: [{ uid: old[0].id, Info }] } }])
    editing.undo()
    await settle()
    expect(slots(saved.value.plan)).toEqual(['a@1200'])
  })

  it('写的途中旧页面改了，后面排着的那几步不会把它改回去', async () => {
    const { editing, apply, backend, add, settle, saved, elsewhere } = setup()
    apply.mockImplementationOnce(async writes => {
      const created = backend.value.apply(writes)
      elsewhere([legacy('旧页面建的', 'b', '20')])
      return created
    })
    editing.edit(add('a', 600))
    editing.edit(add('a', 700))
    await settle()
    expect(names(saved.value.plan).sort()).toEqual(['a', 'a', '旧页面建的'])
  })

  it('移除再撤销，回到原来的先后', async () => {
    const { editing, saved, settle, elsewhere, find } = setup()
    elsewhere(['一', '二', '三'].map((name, i) => legacy(name, 'a', String(10 + i))))
    editing.edit(plan => edits.dropQueue(plan, find('一').id))
    editing.edit(plan => edits.dropQueue(plan, find('二').id))
    await settle()
    elsewhere([legacy('四', 'a', '15')])
    editing.undo()
    editing.undo()
    await settle()
    expect(names(saved.value.plan)).toEqual(['一', '二', '三', '四'])
  })

  it('没撤成的那步还留着，能再撤一次', async () => {
    const { editing, apply, settle, saved, elsewhere, find } = setup()
    elsewhere([legacy('一', 'a', '10')])
    editing.edit(plan => edits.dropQueue(plan, find('一').id))
    await settle()
    apply.mockRejectedValueOnce(new Error('后端不收'))
    editing.undo()
    await settle()
    expect(saved.value.plan.queues).toEqual([])
    editing.undo()
    await settle()
    expect(names(saved.value.plan)).toEqual(['一'])
  })
})

it('隔着的几分钟里移除前一条，后一条照原来的循环接着数，不是照自己那几分钟', async () => {
  const { editing, clock, backend, settle } = setup()
  clock.value = createClock(new Date())
  const inMinutes = (minutes: number) => {
    const time = new Date(Date.now() + minutes * 60_000)
    time.setSeconds(0, 0)
    return time.toISOString()
  }
  const QueueItem = [{ uid: null, Info: { ScriptId: 'a' }, Schedule: {} }]
  const Cycle = { IntervalMinutes: 360 }
  backend.value.add('loop', { Info: { Name: '前', CycleEnabled: true }, Cycle, QueueItem })
  backend.value.add('next', {
    Info: { Name: '后', FollowQueueId: 'loop', CycleEnabled: true },
    Cycle: { NextRunAtOverride: inMinutes(5) },
    QueueItem,
  })
  const NextRunAt = inMinutes(300)
  Object.assign(backend.value.source.data.loop.Cycle!, { NextRunAt })
  triggerRef(backend)
  await nextTick()
  editing.edit(plan => edits.dropQueue(plan, 'loop'))
  await settle()
  const stored = backend.value.source.data.next
  expect(stored.Info).toMatchObject({ CycleEnabled: true, FollowQueueId: null })
  expect(stored.Cycle).toMatchObject(Cycle)
  expect(Date.parse(stored.Cycle!.NextRunAtOverride!)).toBe(Date.parse(NextRunAt))
})

describe('存好了，没读回来', () => {
  const lost = () => Promise.reject(new Error('连接断了'))

  it('不退回；接着改，先补读，只写新的那一步；读回来以后照样能撤销', async () => {
    const { editing, apply, reload, onError, onUnread, add, settle, saved, slots } = setup()
    reload.mockImplementationOnce(lost)
    editing.edit(add('a', 600))
    await settle()
    expect(onUnread).toHaveBeenCalledOnce()
    expect(onError).not.toHaveBeenCalled()
    expect(slots(editing.plan.value)).toEqual(['a@600'])
    expect(editing.canUndo.value).toBe(true)

    editing.edit(add('b', 700))
    await settle()
    expect(apply.mock.lastCall![0]).toMatchObject([
      { op: 'create', queue: { Info: { Name: 'b' } } },
    ])
    expect(slots(saved.value.plan)).toEqual(['a@600', 'b@700'])
    editing.undo()
    editing.undo()
    await settle()
    expect(saved.value.plan.queues).toEqual([])
  })

  it('还是读不回来，就只退没存进去的那一步', async () => {
    const { editing, apply, reload, onError, add, settle, saved, slots } = setup()
    reload.mockImplementationOnce(lost).mockImplementationOnce(lost)
    editing.edit(add('a', 600))
    await settle()
    editing.edit(add('b', 700))
    await settle()
    expect(onError).toHaveBeenCalledOnce()
    expect(apply).toHaveBeenCalledOnce()
    expect(slots(editing.plan.value)).toEqual(['a@600'])
    editing.undo()
    await settle()
    expect(saved.value.plan.queues).toEqual([])
    expect(editing.canUndo.value).toBe(false)
  })

  it('写的途中又改的那一步，读不回来时也只退它', async () => {
    const { editing, reload, onError, add, settle, slots } = setup()
    reload.mockImplementationOnce(lost)
    editing.edit(add('a', 600))
    editing.edit(add('b', 700))
    await settle()
    expect(onError).toHaveBeenCalledOnce()
    expect(slots(editing.plan.value)).toEqual(['a@600'])
    expect(editing.canUndo.value).toBe(true)
  })

  it('别的途径读到了就接上，换成后端的 id', async () => {
    const { editing, reload, elsewhere, add, settle, saved, renamed } = setup()
    reload.mockImplementationOnce(lost)
    editing.edit(add('a', 600))
    await settle()
    const [{ id }] = editing.plan.value.queues
    elsewhere([])
    await nextTick()
    expect(editing.plan.value).toBe(saved.value.plan)
    expect(renamed.get(id)).toBe(saved.value.plan.queues[0].id)
    editing.undo()
    await settle()
    expect(saved.value.plan.queues).toEqual([])
  })
})

describe('停用、移除过的循环回来以后', () => {
  it.each([
    ['停用', (plan: TimelinePlan) => edits.setPaused(plan, 'day', true)],
    [
      '关掉',
      (plan: TimelinePlan) => edits.setLoop(plan, 'day', null, { now: 0, newId: () => 'x' }),
    ],
    ['移除', (plan: TimelinePlan) => edits.dropQueue(plan, 'day')],
  ])('打开循环、%s，再撤两步，循环也撤得掉', async (_, change) => {
    const { editing, clock, backend, ctx, settle, saved } = setup()
    clock.value = createClock(new Date())
    backend.value.add('day', {
      Info: { Name: '每天', TimeEnabled: true },
      TimeSet: [{ uid: null, Info: {} }],
      QueueItem: [{ uid: null, Info: { ScriptId: 'a' }, Schedule: {} }],
    })
    triggerRef(backend)
    await nextTick()
    editing.edit(plan => edits.setLoop(plan, 'day', { every: 120 }, ctx))
    await settle()
    const next = new Date(Date.now() + 120 * 60_000).toISOString()
    Object.assign(backend.value.source.data.day.Cycle!, { NextRunAt: next })
    triggerRef(backend)
    await nextTick()
    editing.edit(change)
    await settle()
    editing.undo()
    await settle()
    expect(saved.value.plan.queues[0].loop?.every).toBe(120)
    editing.undo()
    await settle()
    expect(saved.value.plan.queues[0].loop).toBeNull()
  })

  it('原来的下次还没过，接着用它；后端会从现在重新数', async () => {
    const next = new Date(Date.now() + 5 * 60_000)
    next.setSeconds(0, 0)
    type Editing = ReturnType<typeof setup>['editing']
    const pause = (paused: boolean) => (plan: TimelinePlan) => edits.setPaused(plan, 'loop', paused)
    const undo = (editing: Editing) => editing.undo()
    const cases: [(plan: TimelinePlan) => TimelinePlan, (editing: Editing) => void][] = [
      [pause(true), undo],
      [pause(true), editing => editing.edit(pause(false))],
      [plan => edits.dropQueue(plan, 'loop'), undo],
    ]
    for (const [change, back] of cases) {
      const { editing, clock, backend, settle, saved } = setup()
      clock.value = createClock(new Date())
      backend.value.add('loop', {
        Info: { Name: '循环', CycleEnabled: true },
        Cycle: { IntervalMinutes: 360 },
        QueueItem: [{ uid: null, Info: { ScriptId: 'a' }, Schedule: {} }],
      })
      Object.assign(backend.value.source.data.loop.Cycle!, { NextRunAt: next.toISOString() })
      triggerRef(backend)
      await nextTick()
      editing.edit(change)
      await settle()
      back(editing)
      await settle()
      const { Cycle } = backend.value.source.data[saved.value.plan.queues[0].id]
      expect(Date.parse(Cycle!.NextRunAtOverride!)).toBe(next.getTime())
    }
  })
})
