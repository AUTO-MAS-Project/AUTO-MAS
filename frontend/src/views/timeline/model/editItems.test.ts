import { describe, expect, it } from 'vite-plus/test'
import {
  dragGroup,
  duplicateItem,
  gapOf,
  insertFile,
  insertItem,
  isScheduled,
  itemOf,
  joinTargets,
  moveItems,
  moveQueueToLane,
  previousItem,
  queueOf,
  removeItem,
  setDays,
  setEstimate,
  setFile,
  setGap,
  setSlots,
  setUsers,
  tailGroup,
  toLane,
} from './edit'
import type { DropTarget, MoveOptions } from './edit'
import {
  TOMORROW,
  at,
  createContext,
  createPlan,
  file,
  item,
  loop,
  queue,
  show,
  slot,
} from './editFixtures'
import { fileItemId } from './fileQueue'
import type { TimelineItem, TimelinePlan, TimelineSlot } from './types'

const bh = { scriptId: 'bh', file: null }
const insert = (target: DropTarget, plan = createPlan()) =>
  insertItem(plan, bh, target, createContext())
const move = (ids: string[], target: DropTarget, options: MoveOptions = {}, plan = createPlan()) =>
  moveItems(plan, ids, target, options, createContext()).plan
const toAt = (lane: string, hour: number, minute = 0): DropTarget => ({
  kind: 'at',
  lane,
  minute: at(hour, minute),
})
const after = (itemId: string, gap?: number) => ({ kind: 'after' as const, itemId, gap })
const before = (itemId: string) => ({ kind: 'before' as const, itemId })

/** 原神和绝区零粘成一条，后面跟着重启 */
const glued = () => {
  const plan = createPlan()
  plan.queues = [
    queue('gi', [item('gi', 'main'), item('zz', 'main'), item('ef', 'main')], {
      slots: [slot(at(19))],
      loop: loop(60),
      power: 'Reboot',
      powerDelay: 3,
    }),
    queue('bk', [item('bk', 'bg1')], { slots: [slot(at(20, 40))] }),
  ]
  return plan
}

describe('拖进来一块', () => {
  it('放在空处新建一条队列：名字用托管名，每天，全部账号，不循环，无动作', () => {
    const plan = createPlan()
    const placed = insert(toAt('main', 20, 25), plan)
    const [itemId = ''] = placed.itemIds
    expect(placed.plan.queues).toHaveLength(plan.queues.length + 1)
    expect(queueOf(placed.plan, itemId)).toMatchObject({
      name: '崩坏三',
      paused: false,
      startup: 'Never',
      loop: null,
      power: null,
      slots: [{ minute: at(20, 25), enabled: true, days: Array(7).fill(true) }],
      items: [{ scriptId: 'bh', lane: 'main', users: null, estimate: null }],
    })
    expect(plan).toEqual(createPlan())
  })

  it('只带勾上的账号；落在明天的钟点照算', () => {
    const { plan, itemIds } = insertItem(
      createPlan(),
      { ...bh, users: ['u1'] },
      { kind: 'at', lane: 'main', minute: TOMORROW + at(6) },
      createContext()
    )
    expect(itemOf(plan, itemIds[0] ?? '')?.users).toEqual(['u1'])
    expect(show(plan)).toContain('bh 06:00')
  })

  it('接在后面，换到那一块的行', () => {
    expect(show(insert(after('zz')).plan, 'main')).toContain('zz+bh 19:30')
    expect(itemOf(insert(after('zz')).plan, 'new1')?.lane).toBe('main')
  })

  it('那条队列后面还有的就插在中间，动作仍在整条最后', () => {
    const plan = glued()
    expect(show(insert(after('gi'), plan).plan, 'main')).toEqual(['gi+bh+zz+ef 19:00 ~60 →Reboot'])
    expect(show(insert(after('ef')).plan, 'main')).toContain('ef+bh 20:45 →Reboot')
  })

  it('插到第一块前面：还是那条队列，触发照旧', () => {
    const { plan } = insert(before('ba'))
    expect(plan.queues.find(one => one.id === 'ba')).toMatchObject({ name: '崩坏三' })
    expect(show(plan, 'emu:1')).toContain('bh+ba ~120')
  })

  it('插到中间一块前面', () => {
    expect(show(insert(before('zz'), glued()).plan, 'main')).toEqual([
      'gi+bh+zz+ef 19:00 ~60 →Reboot',
    ])
  })
})

describe('脚本文件', () => {
  const backup = { scriptId: null, file: 'backup.bat' }
  /** 02:00、14:00 各跑一次的脚本文件，加上原神、绝区零…… */
  const withFile = () => {
    const ctx = createContext()
    const placed = insertItem(createPlan(), backup, toAt('main', 2), ctx)
    const { id, slots } = placed.plan.queues.at(-1)!
    const plan = setSlots(placed.plan, id, slots[0].id, [at(2), at(14)], ctx)
    return { plan, id, itemId: placed.itemIds[0] ?? '', ctx }
  }
  const roles = (plan: TimelinePlan, queueId: string) =>
    plan.queues.find(({ id }) => id === queueId)?.items.map(({ id, role }) => [id, role])
  /** 头尾各一个脚本的原神 → 绝区零 */
  const wrapped = () => ({
    ...createPlan(),
    queues: [
      queue(
        'q',
        [file('q', 'before'), item('gi', 'main'), item('zz', 'main'), file('q', 'after')],
        {
          name: '原神',
          slots: [slot(at(19))],
          power: 'Reboot',
        }
      ),
    ],
  })

  it('单独放是一条只有运行前脚本的队列，放在哪一行都归后台那一行，编号跟着队列走', () => {
    const { plan, id, itemId } = withFile()
    expect(itemId).toBe(fileItemId(id, 'before'))
    expect(itemOf(plan, itemId)).toMatchObject({
      file: 'backup.bat',
      role: 'before',
      scriptId: null,
      lane: 'bg:1',
    })
    expect(queueOf(plan, itemId)?.name).toBe('backup.bat')
  })

  it('粘在头上是运行前，粘在尾上是运行后；队列名还是托管的', () => {
    const head = insertItem(createPlan(), backup, before('gi'), createContext())
    expect(head.itemIds).toEqual(['gi/before'])
    expect(show(head.plan, 'main')).toContain('backup.bat+gi@main 19:00')
    expect(head.plan.queues.find(({ id }) => id === 'gi')?.name).toBe('原神')
    const tail = insertItem(head.plan, backup, after('gi'), createContext())
    expect(tail.itemIds).toEqual(['gi/after'])
    expect(roles(tail.plan, 'gi')).toEqual([
      ['gi/before', 'before'],
      ['gi', null],
      ['gi/after', 'after'],
    ])
  })

  it('夹在中间的自成一条，后面的托管再一条；拿走了又并回一条', () => {
    const plan = wrapped()
    const placed = insertItem(plan, backup, after('gi'), createContext())
    const [own] = placed.itemIds
    expect(show(placed.plan)).toEqual([
      'before.bat+gi@main+backup.bat+zz@main+after.bat 19:00 →Reboot',
    ])
    expect(itemOf(placed.plan, own)).toMatchObject({
      role: 'before',
      split: { own: { name: 'backup.bat' }, next: { name: '绝区零' } },
    })
    // 尾上那个跟着最后一段走
    const next = itemOf(placed.plan, own)!.split!.next!.id
    expect(roles(placed.plan, 'q')?.at(-1)).toEqual([`${next}/after`, 'after'])
    expect(removeItem(placed.plan, own, createContext())).toEqual(plan)
  })

  it('哪儿都能插，挨着放几个也行；没动过的那几段还是原来那几条', () => {
    const ctx = createContext()
    const put = (plan: TimelinePlan, target: DropTarget) => insertItem(plan, backup, target, ctx)
    const first = put(wrapped(), after('gi'))
    const old = itemOf(first.plan, first.itemIds[0])!.split!
    // 插在原来的运行后脚本后面：那个夹到中间去了，新的也只能自成一条
    const end = put(first.plan, after(first.plan.queues[0].items.at(-1)!.id))
    expect(
      end.plan.queues[0].items.map(({ role, split }) => [role, !!split?.own, !!split?.next])
    ).toEqual([
      ['before', false, false],
      [null, false, false],
      ['before', true, true],
      [null, false, false],
      ['before', true, false],
      ['before', true, false],
    ])
    expect(itemOf(end.plan, first.itemIds[0])!.split).toEqual(old)
    // 插在最前面：原来的运行前脚本挤到中间
    const head = put(first.plan, before('q/before')).plan
    expect(roles(head, 'q')?.[0]).toEqual(['q/before', 'before'])
    expect(head.queues[0].items[1].split?.next?.name).toBe('原神')
  })

  it('托管接在脚本文件后面，留在自己那一行；后台的跟过去', () => {
    const plan = wrapped()
    plan.queues.push(queue('x', [item('x', 'bg:2')]), queue('ef', [item('ef', 'user:guaji')]))
    const lane = (id: string) => itemOf(move([id], after('q/before'), {}, plan), id)?.lane
    expect([lane('ef'), lane('x')]).toEqual(['user:guaji', 'bg:1'])
  })

  it('夹在中间的挪走、复制、换先后，存成哪几条不会重', () => {
    const { plan, itemIds } = insertItem(wrapped(), backup, after('gi'), createContext())
    const partIds = (from: TimelinePlan) =>
      from.queues.flatMap(({ id, items }) => [
        id,
        ...items.flatMap(({ split }) => [split?.own.id ?? [], split?.next?.id ?? []].flat()),
      ])
    const ctx = { ...createContext(), newId: () => crypto.randomUUID() }
    const moves: [DropTarget, MoveOptions][] = [
      [toAt('bg:1', 21), {}],
      [after('zz'), {}],
      [after('zz'), { copy: true }],
      [toAt('bg:1', 21), { copy: true }],
    ]
    for (const [target, options] of moves) {
      const next = moveItems(plan, itemIds, target, options, ctx).plan
      expect(new Set(partIds(next)).size).toBe(partIds(next).length)
      expect(next.queues[0].items.filter(({ file }) => file === 'backup.bat')).toHaveLength(
        target.kind === 'after' && options.copy
          ? 2
          : target.kind === 'after' || options.copy
            ? 1
            : 0
      )
    }
    const copy = move(['gi'], toAt('user:guaji', 21), { copy: true }, plan)
    expect(copy.queues.at(-1)?.items).toHaveLength(1)
    // 整条照抄一份
    const two = { ...plan, queues: [{ ...plan.queues[0], slots: [slot(at(5)), slot(at(19))] }] }
    const ids = dragGroup(two, 'gi')
    const own = moveItems(two, ids, toAt('main', 21), { slotId: 's300' }, ctx).plan
    expect(new Set(partIds(own)).size).toBe(partIds(own).length)
  })
  it('单独一块和托管粘在一起，按先后定是运行前还是运行后', () => {
    const { plan, id, itemId, ctx } = withFile()
    const bg = { ...plan, queues: [...plan.queues, queue('x', [item('x', 'bg:1')])] }
    const front = moveItems(bg, ['x'], before(itemId), {}, ctx).plan
    expect(roles(front, id)).toEqual([
      ['x', null],
      [`${id}/after`, 'after'],
    ])
    const back = moveItems(bg, ['x'], after(itemId), {}, ctx).plan
    expect(roles(back, id)?.map(([, role]) => role)).toEqual(['before', null])
  })

  it('拖托管带着整条走，拖脚本只走自己；拿走运行后脚本，动作还是这条的', () => {
    const plan = wrapped()
    expect(dragGroup(plan, 'gi')).toEqual(['q/before', 'gi', 'zz', 'q/after'])
    expect(dragGroup(plan, 'q/before')).toEqual(['q/before'])
    const next = move(['q/after'], toAt('bg:1', 21), {}, plan)
    expect(show(next)).toEqual(['before.bat+gi@main+zz@main 19:00 →Reboot', 'after.bat 21:00'])
    expect(next.queues[1].items[0].role).toBe('before')
  })

  it('整条换行只换托管，脚本留在后台那一行；换不了行，也没有地方存预计和星期', () => {
    const plan = wrapped()
    const lanes = moveQueueToLane(plan, 'q', 'user:guaji').queues[0].items.map(({ lane }) => lane)
    expect(lanes).toEqual(['bg:1', 'user:guaji', 'user:guaji', 'bg:1'])
    expect(toLane(plan, 'q/before', 'main', at(2), createContext())).toBe(plan)
    expect(setEstimate(plan, 'q/before', 50)).toBe(plan)
    expect(setDays(plan, 'q/before', Array(7).fill(false))).toBe(plan)
  })

  it('托管都去掉了，剩下的运行后脚本自己成一块', () => {
    const plan = { ...createPlan(), queues: [queue('q', [item('gi', 'main'), file('q', 'after')])] }
    const next = removeItem(plan, 'gi', createContext())
    expect(roles(next, 'q')).toEqual([['q/before', 'before']])
  })

  it('换一个文件：自己那条的名字跟着换，别的不动', () => {
    const { plan, itemIds } = insertItem(wrapped(), backup, after('gi'), createContext())
    const next = setFile(plan, itemIds[0], 'new.bat', createContext())
    expect(itemOf(next, itemIds[0])).toMatchObject({
      file: 'new.bat',
      split: { own: { name: 'new.bat' }, next: { name: '绝区零' } },
    })
    expect(next.queues[0].name).toBe('原神')
    const alone = withFile()
    expect(setFile(alone.plan, alone.itemId, 'new.bat', alone.ctx).queues.at(-1)?.name).toBe(
      'new.bat'
    )
    expect(setFile(next, itemIds[0], 'new.bat', createContext())).toBe(next)
  })

  it('复制、只挪一场都另起一条，编号各是各的', () => {
    const { plan, itemId, ctx } = withFile()
    const slotId = queueOf(plan, itemId)?.slots[1].id
    for (const options of [{ copy: true }, { slotId }]) {
      const placed = moveItems(plan, [itemId], toAt('main', 20), options, ctx)
      const own = placed.plan.queues.at(-1)!
      expect(placed.itemIds).toEqual([fileItemId(own.id, 'before')])
      expect(show(placed.plan, 'bg:1').at(-1)).toBe('backup.bat 20:00')
      const ids = placed.plan.queues.flatMap(one => one.items.map(old => old.id))
      expect(new Set(ids).size).toBe(ids.length)
    }
  })

  it('能接在哪几块后面：哪一行的都行', () => {
    const { plan, itemId } = withFile()
    const ids = joinTargets(plan, itemId).map(old => old.id)
    expect(ids).toEqual(['a1', 'a2', 'ba', 'al', 'gi', 'zz', 'ef', 'bk'])
    // 反过来，托管也能接在哪一行都不占的脚本后面
    expect(joinTargets(plan, 'ba').map(old => old.id)).toEqual(['a1', 'a2', itemId])
  })
})

describe('加进来还没排的脚本文件', () => {
  const path = 'D:\\x.bat'
  const loose = () => insertFile(createPlan(), path, createContext())
  const drop = (target: DropTarget, plan = loose()) =>
    insertItem(plan, { scriptId: null, file: path }, target, createContext()).plan

  it('只有它自己一条，没有任何触发', () => {
    expect(show(loose()).at(-1)).toBe(path)
    expect(isScheduled(loose().queues.at(-1)!)).toBe(false)
  })

  it('第一次拖下去用它自己那条，放空处、接在后面都不多出一份', () => {
    const count = createPlan().queues.length
    const placed = drop(toAt('bg:1', 21))
    expect(placed.queues).toHaveLength(count + 1)
    expect(show(placed).at(-1)).toBe(`${path} 21:00`)
    expect(drop(after('gi')).queues).toHaveLength(count)
    // 已经排上的，再拖就是另一份
    expect(drop(toAt('bg:1', 22), placed).queues).toHaveLength(count + 2)
  })
})

describe('隔几分钟', () => {
  const gap = (itemId: string, minutes: number, plan: TimelinePlan) =>
    setGap(plan, itemId, minutes, createContext())

  it('从那里断成两条，后半条等前半条；动作、运行后脚本跟着最后那条', () => {
    const plan = glued()
    plan.queues[0].items.push(file('gi', 'after'))
    const next = gap('zz', 15, plan)
    expect(show(next)).toEqual([
      'gi 19:00 ~60',
      'bk 20:40',
      'zz+ef+after.bat@bg:1 接gi隔15 →Reboot',
    ])
    expect(next.queues.at(-1)).toMatchObject({ name: '绝区零', powerDelay: 3, slots: [] })
    expect([gapOf(next, 'gi'), gapOf(next, 'zz'), gapOf(next, 'ef')]).toEqual([null, 15, 0])
    expect(previousItem(next, 'zz')?.id).toBe('gi')
    // 清成 0 并回去，和原来一样
    expect(gap('zz', 0, next)).toEqual(plan)
  })

  it('改分钟数，最多一天；没变、前面没有别的，交回原对象', () => {
    const next = gap('zz', 15, glued())
    expect(show(gap('zz', 99999, next)).at(-1)).toBe('zz+ef 接gi隔1440 →Reboot')
    expect(gap('zz', 15, next)).toBe(next)
    expect(gap('gi', 15, next)).toBe(next)
    const plan = glued()
    expect(gap('zz', 0, plan)).toBe(plan)
  })

  it('原来接在这条后面的，改成接在后半条后面，并回来再接回去', () => {
    const chain = gap('zz', 10, glued())
    const id = chain.queues.at(-1)!.id
    const three = gap('ef', 20, chain)
    expect(show(three)).toEqual([
      'gi 19:00 ~60',
      'bk 20:40',
      `zz 接gi隔10`,
      `ef 接${id}隔20 →Reboot`,
    ])
    expect(show(gap('zz', 0, three))).toEqual([
      'gi+zz 19:00 ~60',
      'bk 20:40',
      'ef 接gi隔20 →Reboot',
    ])
  })

  it('并回去把脚本文件夹在中间的，它自成一段；再拉开又回到尾上', () => {
    const plan = gap('zz', 10, glued())
    plan.queues[0].items.push(file('gi', 'after'))
    const one = gap('zz', 0, plan)
    expect(show(one)).toEqual(['gi+after.bat@bg:1+zz+ef 19:00 ~60 →Reboot', 'bk 20:40'])
    expect(one.queues[0].items[1].split).toBeDefined()
    const back = gap('zz', 10, one)
    expect(back.queues[0].items[1]).toEqual(plan.queues[0].items[1])
    expect(show(back)).toEqual(show(plan))
  })
  it('拖过去就可以隔着放；插在中间的，后面几块跟着它', () => {
    const placed = insert(after('gi', 30), glued())
    expect(show(placed.plan)).toEqual(['gi 19:00 ~60', 'bk 20:40', 'bh+zz+ef 接gi隔30 →Reboot'])
    expect(placed.itemIds).toHaveLength(1)
    expect(itemOf(placed.plan, placed.itemIds[0])?.scriptId).toBe('bh')
  })

  it('前一条被删，接在后面的继承它的触发；前一条停用着的，跟着停用', () => {
    const plan = gap('zz', 15, glued())
    const [first] = removeItem(plan, 'gi', createContext()).queues.slice(-1)
    expect(show({ ...plan, queues: [first] })).toEqual(['zz+ef 19:00 ~60 →Reboot'])
    const off = {
      ...plan,
      queues: plan.queues.map(old => (old.id === 'gi' ? { ...old, paused: true } : old)),
    }
    expect(show(removeItem(off, 'gi', createContext()))).toContain('zz+ef 19:00 ~60 →Reboot 停用')
  })

  it('接在后面的自己还有定时、启动时跑的，和继承来的合在一起，一样的只留一个', () => {
    const plan = gap('zz', 15, glued())
    const weekend = Array.from({ length: 7 }, (_, i) => i > 4)
    const own = [slot(at(20)), slot(at(19)), slot(at(19), { id: 'weekend', days: weekend })]
    Object.assign(plan.queues.at(-1)!, { slots: own, startup: 'Always' })
    const [left] = removeItem(plan, 'gi', createContext()).queues.slice(-1)
    expect(left).toMatchObject({ startup: 'Always', loop: { every: 60 }, follow: null })
    expect(left.slots).toEqual(own)
    plan.queues[0].slots = [slot(at(7))]
    const [both] = removeItem(plan, 'gi', createContext()).queues.slice(-1)
    expect(both.slots.map(({ minute }) => minute)).toEqual([at(20), at(19), at(19), at(7)])
  })

  it('前一条粘到别的后面，接着它的跟过去，隔的分钟、关机都不变', () => {
    const plan = gap('zz', 15, glued())
    expect(show(move(['gi'], after('bk'), {}, plan))).toEqual([
      'bk+gi 20:40',
      'zz+ef 接bk隔15 →Reboot',
    ])
    const [bk, chain, own] = move(['gi'], after('bk', 5), {}, plan).queues
    expect(show({ ...plan, queues: [bk, own] })).toEqual(['bk 20:40', 'gi 接bk隔5'])
    expect(chain.follow).toEqual({ queueId: own.id, minutes: 15 })
    // 粘到接着它的那条里去，不能接成一圈
    expect(show(move(['gi'], after('ef'), {}, plan))).toEqual([
      'bk 20:40',
      'zz+ef+gi 19:00 ~60 →Reboot',
    ])
    // 只带走一场的，接着的那一份也跟过去
    const twice = gap('a2', 5, createPlan())
    const next = move(['a1'], after('ba'), { slotId: 's1020' }, twice)
    expect(show(next).filter(text => text.startsWith('a2'))).toEqual([
      'a2 接daily隔5',
      'a2 接ba隔5',
    ])
  })

  it('接在后面、自己又有定时的，拖定时那一场只改它的时间', () => {
    const plan = gap('zz', 15, glued())
    plan.queues.at(-1)!.slots = [slot(at(0))]
    const drag = (target: DropTarget, slotId: string | null = 's0') =>
      show(move(['zz', 'ef'], target, { slotId }, plan)).filter(text => /zz/.test(text))
    expect(drag(toAt('main', 1))).toEqual(['zz+ef 01:00 接gi隔15 →Reboot'])
    // 换一行、粘到别的后面，只带走这一场
    expect(drag(toAt('user:guaji', 1))).toEqual(['zz+ef 接gi隔15 →Reboot', 'zz+ef 01:00 →Reboot'])
    expect(drag(after('bk'))).toEqual(['bk+zz+ef 20:40 →Reboot', 'zz+ef 接gi隔15 →Reboot'])
    // 拖接着的那一场，改成到点跑，别的时间还在
    expect(drag(toAt('main', 22), null)).toEqual(['zz+ef 00:00/22:00 →Reboot'])
  })

  it('挪前一条，后面的还接着；把后面的拖到一个时间上就不接了', () => {
    const plan = gap('zz', 15, glued())
    expect(show(move(['gi'], toAt('main', 21), {}, plan))).toContain('zz+ef 接gi隔15 →Reboot')
    expect(show(move(['zz', 'ef'], toAt('main', 22), {}, plan))).toContain('zz+ef 22:00 →Reboot')
  })

  it('只带走一场的，接在后面的也来一份', () => {
    const plan = gap('a2', 5, createPlan())
    const next = move(['a1'], toAt('emu:2', 21), { slotId: 's1020' }, plan)
    const [rest, copy] = next.queues.filter(({ items }) => items[0]?.scriptId === 'a1')
    expect(show(next).filter(text => text.startsWith('a'))).toEqual([
      'a1 05:00',
      'al Always',
      `a2 接${rest.id}隔5`,
      'a1 21:00',
      `a2 接${copy.id}隔5`,
    ])
  })
})

describe('挪', () => {
  it('同一行里挪，只改拖着的那个时间，别的时间、循环、动作都不变', () => {
    const plan = move(['a1', 'a2'], toAt('emu:1', 21, 10), { slotId: 's1020' })
    expect(show(plan, 'emu:1')).toContain('a1+a2 05:00/21:10')
    expect(plan.queues.find(one => one.id === 'daily')?.name).toBe('早晚日常')
    expect(show(move(['ef'], toAt('main', 20, 25)), 'main')).toContain('ef 20:25 →Reboot')
  })

  it('拖回原处等于没动', () => {
    const plan = createPlan()
    expect(move(['gi'], toAt('main', 19), {}, plan)).toBe(plan)
    const chain = glued()
    expect(move(['zz'], after('gi'), {}, chain)).toBe(chain)
  })

  describe('只在某几天跑的挪到另一天，星期跟着挪过去的天数走', () => {
    const only = (...picked: number[]) => Array.from({ length: 7 }, (_, i) => picked.includes(i))
    /** 周三、周日的 23:00 */
    const plan = (part: Partial<TimelineItem> = {}, more: TimelineSlot[] = []) => ({
      ...createPlan(),
      queues: [
        queue('gi', [item('gi', 'main', part)], {
          slots: [slot(at(23), { days: only(2, 6) }), ...more],
        }),
      ],
    })
    const from = at(23)
    const target: DropTarget = { kind: 'at', lane: 'main', minute: TOMORROW + at(0, 35) }

    it('定时的星期', () => {
      const [moved] = move(['gi'], target, { slotId: 's1380', from }, plan()).queues
      expect(moved?.slots).toMatchObject([{ minute: 35, days: only(0, 3) }])
      const same = toAt('main', 21)
      const [stay] = move(['gi'], same, { slotId: 's1380', from }, plan()).queues
      expect(stay?.slots).toMatchObject([{ minute: at(21), days: only(2, 6) }])
      const [, copy] = move(['gi'], target, { copy: true, from }, plan()).queues
      expect(copy?.slots).toMatchObject([{ minute: 35, days: only(0, 3) }])
    })

    it('块自己挑的星期；还有别的时间的单独成一条，别的那几场不变', () => {
      const days = only(2)
      const [moved] = move(['gi'], target, { slotId: 's1380', from }, plan({ days })).queues
      expect(moved?.items[0]?.days).toEqual(only(3))
      const two = plan({ days }, [slot(at(6))])
      const next = move(['gi'], target, { slotId: 's1380', from }, two)
      expect(show(next)).toEqual(['gi 06:00', 'gi 00:35'])
      expect(next.queues.map(one => one.items[0]?.days)).toEqual([days, only(3)])
    })
  })

  it('整条换行时粘着的一起走，旧队列里在别的行的不动', () => {
    const target = toAt('user:guaji', 19, 30)
    expect(show(move(['gi', 'zz', 'ef'], target, {}, glued()), 'user:guaji')).toEqual([
      'gi+zz+ef 19:30 ~60 →Reboot',
    ])
    const old = glued()
    old.queues[0]?.items.splice(1, 1, item('zz', 'bg1'))
    expect(show(move(['gi', 'zz', 'ef'], target, {}, old), 'user:guaji')).toEqual([
      'gi+zz@bg1+ef 19:30 ~60 →Reboot',
    ])
  })

  it('有两个时间的换一行，只带走这一场', () => {
    const plan = createPlan()
    plan.queues = [
      queue('gi', [item('gi', 'main')], {
        slots: [slot(at(6, 15)), slot(at(19), { days: [true, ...Array(6).fill(false)] })],
        power: 'Sleep',
      }),
    ]
    const next = move(['gi'], toAt('user:guaji', 20, 30), { slotId: 's1140' }, plan)
    expect(show(next)).toEqual(['gi 06:15 →Sleep', 'gi 20:30 →Sleep'])
    expect(next.queues[1]?.slots[0]?.days).toEqual([true, ...Array(6).fill(false)])
    expect(next.queues[1]?.items[0]?.id).not.toBe('gi')
  })

  it('只带走一场的，头尾的脚本照抄一份', () => {
    const plan = createPlan()
    plan.queues[0].items.unshift(file('daily', 'before'))
    const next = move(
      ['daily/before', 'a1', 'a2'],
      toAt('user:guaji', 21),
      { slotId: 's1020' },
      plan
    )
    expect(show(next).at(-1)).toBe('before.bat+a1@user:guaji+a2@user:guaji 21:00')
    expect(next.queues.at(-1)?.name).toBe('方舟主号')
  })
  it('有两个时间的接到别人后面，也只带走这一场', () => {
    const next = move(['a1', 'a2'], after('ba'), { slotId: 's1020' })
    expect(show(next, 'emu:1')).toEqual(['a1+a2 05:00', 'ba+a1+a2 ~120'])
  })

  it('第一块带着整条走，后面的只走自己', () => {
    expect(dragGroup(glued(), 'gi')).toEqual(['gi', 'zz', 'ef'])
    expect(dragGroup(glued(), 'zz')).toEqual(['zz'])
    expect(tailGroup(glued(), 'zz')).toEqual(['zz', 'ef'])
  })

  it('中间的拖开就脱离，后面的补上去；自己成一条，名字用自己的', () => {
    const next = move(['zz'], toAt('main', 22), {}, glued())
    expect(show(next, 'main')).toEqual(['gi+ef 19:00 ~60 →Reboot', 'zz 22:00'])
    expect(next.queues.at(-1)?.name).toBe('绝区零')
  })

  it('最后一块带着动作和延时走', () => {
    const next = move(['ef'], toAt('main', 22), {}, glued())
    expect(show(next, 'main')).toEqual(['gi+zz 19:00 ~60', 'ef 22:00 →Reboot'])
    expect(next.queues.at(-1)?.powerDelay).toBe(3)
  })

  it('只拿走第一块，剩下的接管触发，还是那条队列', () => {
    const next = move(['gi'], toAt('main', 22), {}, glued())
    expect(next.queues[0]).toMatchObject({ id: 'gi', name: '绝区零' })
    expect(show(next, 'main')).toEqual(['zz+ef 19:00 ~60 →Reboot', 'gi 22:00'])
  })

  it('整条接到别人后面：触发没了，动作还在最后；两边都有动作的留刚放下的', () => {
    const next = move(['ef'], after('zz'))
    expect(show(next, 'main')).toEqual(['gi 19:00', 'zz+ef 19:30 →Reboot'])
    const both = createPlan()
    both.queues = both.queues.map(one => (one.id === 'gi' ? { ...one, power: 'Sleep' } : one))
    expect(show(move(['gi'], after('ef'), {}, both), 'main')).toContain('ef+gi 20:45 →Sleep')
  })

  it('一条里换先后', () => {
    expect(show(move(['ef'], before('gi'), {}, glued()), 'main')).toEqual([
      'ef+gi+zz 19:00 ~60 →Reboot',
    ])
  })

  it('接到自己身上不动', () => {
    const plan = createPlan()
    expect(move(['a1', 'a2'], after('a2'), {}, plan)).toBe(plan)
  })

  it('只在启动时跑的拖到一个时间上，改成到点跑', () => {
    const plan = createPlan()
    plan.queues = [queue('gi', [item('gi', 'main')], { startup: 'DailyFirst' })]
    expect(show(move(['gi'], toAt('main', 20), {}, plan))).toEqual(['gi 20:00'])
  })
})

describe('复制', () => {
  it('复制到空处只带一个时间，不带循环和动作，原来的不动', () => {
    const next = move(['ef'], toAt('main', 18), { copy: true })
    expect(show(next, 'main')).toEqual(['gi 19:00', 'zz 19:30', 'ef 20:45 →Reboot', 'ef 18:00'])
  })

  it('有几个时间的，沿用拖着那一场的星期', () => {
    const weekend = [...Array(5).fill(false), true, true]
    const plan = createPlan()
    plan.queues = [
      queue('gi', [item('gi', 'main')], { slots: [slot(at(6)), slot(at(19), { days: weekend })] }),
    ]
    const next = move(['gi'], toAt('main', 21), { copy: true, slotId: 's1140' }, plan)
    expect(next.queues[1]?.slots).toMatchObject([{ minute: at(21), days: weekend }])
  })

  it('复制一份跟在后面，账号和预计照抄', () => {
    const plan = setEstimate(setUsers(createPlan(), 'gi', ['u2'], ['u1', 'u2']), 'gi', 50)
    const { plan: next, itemIds } = duplicateItem(plan, 'gi', createContext())
    expect(show(next, 'main')).toContain('gi+gi 19:00')
    expect(itemOf(next, itemIds[0] ?? '')).toMatchObject({ users: ['u2'], estimate: 50 })
  })
})

describe('换一行', () => {
  const change = (itemId: string, lane: string, plan = createPlan()) =>
    toLane(plan, itemId, lane, at(19, 45), createContext())

  it('单独一块换过去，什么时候跑不变', () => {
    expect(show(change('zz', 'user:guaji'), 'user:guaji')).toEqual(['zz 19:30'])
    const plan = createPlan()
    expect(change('zz', 'main', plan)).toBe(plan)
  })

  it('旧队列本来就跨行的，照样连着', () => {
    const plan = glued()
    plan.queues[0]?.items.splice(1, 1, item('zz', 'bg1'))
    expect(show(change('zz', 'user:guaji', plan), 'main')).toEqual([
      'gi+zz@user:guaji+ef 19:00 ~60 →Reboot',
    ])
  })

  it('同一行粘着的换走就不粘了，从它现在的时刻开始；别的不动', () => {
    expect(show(change('zz', 'bg1', glued()))).toEqual([
      'gi+ef 19:00 ~60 →Reboot',
      'bk 20:40',
      'zz 19:45',
    ])
  })

  it('第一块换走，两边都照原来的触发', () => {
    expect(show(change('gi', 'bg1', glued()))).toEqual([
      'zz+ef 19:00 ~60 →Reboot',
      'bk 20:40',
      'gi 19:00 ~60',
    ])
  })

  it('整条换行，循环不变', () => {
    const plan = createPlan()
    expect(show(moveQueueToLane(plan, 'ba', 'emu:2'), 'emu:2')).toEqual(['ba ~120', 'al Always'])
    expect(moveQueueToLane(plan, 'ba', 'emu:1')).toBe(plan)
  })
})

describe('去掉', () => {
  const remove = (itemId: string, plan = createPlan()) => removeItem(plan, itemId, createContext())

  it('空了的队列连同动作一起没了', () => {
    expect(show(remove('ef'), 'main')).toEqual(['gi 19:00', 'zz 19:30'])
    expect(remove('ef').queues).toHaveLength(createPlan().queues.length - 1)
  })

  it('去掉第一块，后面的接管触发，节奏不变', () => {
    const next = remove('a1')
    expect(show(next, 'emu:1')).toContain('a2 05:00/17:00')
    // 自己起过的名字留着
    expect(next.queues[0]).toMatchObject({ id: 'daily', name: '早晚日常' })
  })

  it('去掉中间的，动作还在；去掉最后一块，动作一起去掉', () => {
    expect(show(remove('zz', glued()), 'main')).toEqual(['gi+ef 19:00 ~60 →Reboot'])
    expect(show(remove('ef', glued()), 'main')).toEqual(['gi+zz 19:00 ~60'])
  })

  it('没有这一块就不动', () => {
    const plan = createPlan()
    expect(remove('nope', plan)).toBe(plan)
  })
})

describe('只管这一项的设置', () => {
  const all = ['u1', 'u2', 'u3']

  it('账号按原来的先后存，全选是 null，至少留一个', () => {
    const plan = createPlan()
    const two = setUsers(plan, 'a2', ['u3', 'u1'], all)
    expect(itemOf(two, 'a2')?.users).toEqual(['u1', 'u3'])
    expect(setUsers(two, 'a2', [], all)).toBe(two)
    expect(itemOf(setUsers(two, 'a2', all, all), 'a2')?.users).toBeNull()
    expect(setUsers(plan, 'a2', all, all)).toBe(plan)
  })

  it('预计收在一分钟到一周，去掉就按历史', () => {
    const plan = createPlan()
    expect(itemOf(setEstimate(plan, 'gi', 99999), 'gi')?.estimate).toBe(10080)
    expect(itemOf(setEstimate(plan, 'gi', 0), 'gi')?.estimate).toBe(1)
    const set = setEstimate(plan, 'gi', 50)
    expect(itemOf(setEstimate(set, 'gi', null), 'gi')?.estimate).toBeNull()
  })

  it('改星期', () => {
    const days = [true, true, false, true, true, true, true]
    const plan = setDays(createPlan(), 'a2', days)
    expect(itemOf(plan, 'a2')?.days).toEqual(days)
    expect(setDays(plan, 'a2', [...days])).toBe(plan)
  })

  it('接在谁后面：只有同一行的，原来就跨行接着的那一块留着', () => {
    const ids = (itemId: string, plan = createPlan()) =>
      joinTargets(plan, itemId).map(old => old.id)
    expect(ids('zz')).toEqual(['gi', 'ef'])
    expect(ids('a1')).toEqual(['ba'])
    const plan = createPlan()
    plan.queues.push(queue('old', [item('gi2', 'main'), item('bk2', 'bg1')]))
    expect(ids('bk2', plan)).toEqual(['bk', 'gi2'])
  })
})
