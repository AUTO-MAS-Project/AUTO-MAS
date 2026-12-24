import { afterEach, beforeEach, describe, expect, it } from 'vite-plus/test'
import { setHostUtcOffset } from '@/utils/hostTime'
import {
  ALL,
  backend,
  diff,
  edit,
  find,
  newFile,
  newItem,
  newQueue,
  readPlan,
  seedBackend,
} from './queueFixtures'
import {
  addSlot,
  insertItem,
  moveItems,
  removeItem,
  dropQueue,
  setGap,
  setLoop,
  setSlotOnce,
  setStartup,
} from './edit'
import type { EditContext } from './edit'
import { applyDiff } from './planDiff'
import { matchIds, renameIds } from './queueIds'
import type { TimelineLoop, TimelinePlan } from './types'

const ANCHORS: TimelineLoop['anchor'][] = ['start', 'finish']

beforeEach(() => {
  setHostUtcOffset(8 * 60)
  seedBackend()
})
afterEach(() => setHostUtcOffset(null))

describe('撤销', () => {
  it('定时改回原来的钟点和星期，配置和原来一致', () => {
    const [plan, contents] = [readPlan(), backend.contents()]
    backend.apply(diff(edit(it => Object.assign(find(it, 'A').slots[0], { minute: 1, days: ALL }))))
    expect(backend.contents()).not.toEqual(contents)
    backend.apply(diff(plan))
    expect(backend.contents()).toEqual(contents)
  })

  it('删掉整条再撤销，时间轴不认识的字段和画不出来的项都回来', () => {
    const [plan, contents] = [readPlan(), backend.contents()]
    backend.apply(diff(edit(it => it.queues.shift())))
    backend.apply(diff(plan))
    expect(backend.contents()).toEqual(contents)
  })

  it('已经用掉的「下次」不写回去，不然马上多跑一轮', () => {
    const plan = readPlan()
    backend.apply(diff(edit(it => (find(it, 'B').name = '改名'))))
    // 到点受理以后，后端自己把它清掉
    backend.source.data.B.Cycle!.NextRunAtOverride = null
    backend.apply(diff(plan, readPlan(), 16 * 60))
    expect(backend.source.data.B).toMatchObject({
      Info: { Name: '循环' },
      Cycle: { NextRunAtOverride: null },
    })
  })

  it('撤销不碰时间轴不认识、后来又改过的字段', () => {
    const plan = readPlan()
    backend.apply(diff(edit(it => (find(it, 'A').name = '改名'))))
    Object.assign(backend.source.data.A.Info!, { Later: '以后的新字段' })
    backend.apply(diff(plan))
    expect(backend.source.data.A.Info).toMatchObject({
      Name: '早班',
      Later: '以后的新字段',
    })
  })
})

describe('随便改若干步再一路撤销、重做', () => {
  /** 固定种子的随机数，失败时能照着重跑 */
  const randomOf = (seed: number) => () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
    return seed / 2 ** 32
  }

  function randomEdit(plan: TimelinePlan, random: () => number, step: number): void {
    const pick = <T>(list: T[]) => list[Math.floor(random() * list.length)]

    const queue = pick(plan.queues)
    const add = () => plan.queues.push(newQueue(`new${step}`, [newItem('m9a', 'emu:e2')]))
    if (!queue) return void add()
    const other = pick(plan.queues)
    const block = pick(queue.items)
    // 没启用的定时界面上看不见，改不到
    const slot = pick(queue.slots.filter(({ enabled }) => enabled))
    const off = pick(queue.slots)
    let seq = 0
    const ctx: EditContext = {
      now: 600,
      newId: () => `e${step}-${++seq}`,
      nameOf: item => item.scriptId ?? item.file ?? '',
    }
    const commit = (next: TimelinePlan) => void Object.assign(plan, next)
    pick([
      add,
      () => commit(dropQueue(plan, queue.id)),
      () => (queue.paused = !queue.paused),
      () => commit(setStartup(plan, queue.id, pick(['Never', 'Always', 'DailyFirst']))),
      () => commit(setLoop(plan, queue.id, null, ctx)),
      () => {
        const change = { every: 30, next: pick([null, 1500]), anchor: pick(ANCHORS) }
        commit(setLoop(plan, queue.id, change, ctx))
      },
      () =>
        Object.assign(queue, { name: `名${step}`, power: pick([null, 'Sleep']), powerDelay: 9 }),
      () => commit(addSlot(plan, queue.id, ctx)),
      () => slot && commit(setSlotOnce(plan, queue.id, slot.id, pick([null, 3, 9]), ctx)),
      () => slot && queue.slots.splice(queue.slots.indexOf(slot), 1),
      () => slot && Object.assign(slot, { minute: Math.floor(random() * 1440) }),
      () => off && Object.assign(off, { enabled: !off.enabled }),
      () => slot && (slot.days = slot.days.map(() => random() > 0.5)),
      () => block && commit(setGap(plan, block.id, pick([0, 10, 25]), ctx)),
      () => {
        const file = { scriptId: null, file: `D:\\${step}.ps1` }
        const kind = pick(['before', 'after'] as const)
        if (block) commit(insertItem(plan, file, { kind, itemId: block.id }, ctx).plan)
      },
      () => block && commit(removeItem(plan, block.id, ctx)),
      () => {
        if (block?.file) block.file = `D:\\${step}.bat`
        else if (block) Object.assign(block, { estimate: pick([null, 40]), users: ['u9'] })
      },
      () => plan.queues.push(newQueue(`f${step}`, [newFile(`f${step}`, 'D:\\new.bat')])),
      () => block && !block.file && (block.days = block.days.map(() => random() > 0.5)),
      () => block?.scriptId === 'hsr' && (block.lane = pick(['main', 'desktop', 'user:7'])),
      () => {
        // 拖走一块接到另一条后面，原来那条空了就没了
        const target = pick(other.items)
        if (!block || !target) return
        const gap = pick([0, 5])
        const place = { kind: 'after' as const, itemId: target.id, gap }
        commit(moveItems(plan, [block.id], place, {}, ctx).plan)
      },
      () => {
        // 从中间拉开成两条
        const place = { kind: 'at' as const, lane: block?.lane ?? 'main', minute: 1300 }
        if (block) commit(moveItems(plan, [block.id], place, {}, ctx).plan)
      },
    ])()
  }

  it('每撤一步都回到那一步的配置', () => {
    // 第 9 天也是周五：改成只跑那一次再撤销，是同一天
    for (const { Info } of Object.values(backend.source.data.A.TimeSet!.data)) {
      Info!.Days = ['Friday']
    }
    for (let seed = 1; seed <= 100; seed++) {
      const random = randomOf(seed)
      let past = [{ plan: readPlan(), contents: backend.contents() }]
      const commit = (after: TimelinePlan) => {
        const created = backend.apply(diff(after))
        const ids = matchIds(after, readPlan(), created)
        past = past.map(entry => ({ ...entry, plan: renameIds(entry.plan, ids) }))
      }
      const start = structuredClone(backend.source)
      for (let step = 0; step < 8; step++) {
        const after = edit(plan => randomEdit(plan, random, step))
        commit(after)
        past.push({ plan: readPlan(), contents: backend.contents() })
      }
      // 一路撤到头，再重做到最后，然后隔着几步来回跳
      const route = [7, 6, 5, 4, 3, 2, 1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 2, 6, 0, 8]
      let from = past.length - 1
      for (const index of route) {
        commit(applyDiff(readPlan(), past[from].plan, past[index].plan))
        from = index
        expect(backend.contents(), `种子 ${seed}，到第 ${index} 步`).toEqual(past[index].contents)
      }
      backend.source = start
    }
  }, 30_000)

  it('换成新 id 以后，再撤销不会把队列删了重建', () => {
    const plan = readPlan()
    const after = edit(it => it.queues.shift())
    backend.apply(diff(after))
    const created = backend.apply(diff(plan))
    const ids = matchIds(plan, readPlan(), created)
    expect(ids.get('A')).toBe(created.A)
    expect(diff(renameIds(plan, ids))).toEqual([])
  })

  it('前一条删了重建，接在它后面的还接着它', () => {
    const chained = edit(it => {
      const after = newQueue('C', [newItem('m9a', 'emu:e2')])
      it.queues.push({ ...after, slots: [], follow: { queueId: 'A', minutes: 5 } })
    })
    const { C } = backend.apply(diff(chained))
    const plan = readPlan()
    const gone = edit(it => Object.assign(it, dropQueue(it, 'A')))
    backend.apply(diff(gone))
    expect(find(readPlan(), C)).toMatchObject({ follow: null, slots: [{ minute: 450 }, {}] })
    const now = readPlan()
    const back = applyDiff(now, now, plan)
    const created = backend.apply(diff(back))
    expect(find(readPlan(), C)).toMatchObject({
      follow: { queueId: created.A, minutes: 5 },
      slots: [],
    })
    const ids = matchIds(back, readPlan(), created)
    expect(diff(renameIds(back, ids))).toEqual([])
  })
})
