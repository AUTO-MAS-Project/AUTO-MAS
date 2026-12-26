import { describe, expect, it } from 'vite-plus/test'
import { insertItem, pickLane, resolveDrop } from './edit'
import type { DragSource, DropInput } from './edit'
import { NOW, TOMORROW, at, createContext, createPlan, run, show } from './editFixtures'

/** 前台：原神 19:00–19:45，绝区零排在后面 19:45–20:06；模拟器 1 上那一轮正在跑 */
const runs = [
  run('gi', at(19), at(19, 45)),
  run('zz', at(19, 45), at(20, 6), { due: at(19, 30), occurrence: at(19, 30) }),
  run('ef', at(20, 45), at(21, 20)),
  run('Reboot', at(21, 20), at(21, 21), { itemId: null, queueId: 'ef', power: 'Reboot' }),
  run('a1', at(17), at(17, 28), {
    lane: 'emu:1',
    taskId: 't1',
    queueId: 'daily',
    state: 'running',
  }),
  run('a2', at(17, 28), at(18, 9), { lane: 'emu:1', taskId: 't1', queueId: 'daily' }),
  run('ba', at(18, 9), at(18, 27), { lane: 'emu:1' }),
]

/** 刚打开时的缩放：一分钟 3.6 像素，吸附范围是 2.5 分钟 */
const drop = (minute: number, part: Partial<DropInput> = {}) =>
  resolveDrop({
    source: { kind: 'item', grab: null },
    lane: 'main',
    home: 'main',
    minute,
    now: NOW,
    pxPerMinute: 3.6,
    snap: true,
    shift: false,
    alt: false,
    runs,
    ...part,
  })
const placedAt = (minute: number, lane = 'main') => ({
  kind: 'place',
  target: { kind: 'at', lane, minute },
  guide: minute,
})
const placedAfter = (itemId: string, guide: number) => ({
  kind: 'place',
  target: { kind: 'after', itemId },
  guide,
})

describe('拖一块', () => {
  it('手动点了在排队的，跑哪几项已经定了，接不上去', () => {
    const queued = run('al', at(20, 20), at(20, 40), { trigger: 'manual', state: 'waiting' })
    expect(drop(at(20, 28), { runs: [...runs, queued] })).toEqual(placedAt(at(20, 25)))
  })

  it('空处是定时，按五分钟凑整', () => {
    expect(drop(at(20, 28))).toEqual(placedAt(at(20, 25)))
    expect(drop(at(18, 3))).toEqual(placedAt(at(18)))
  })

  it('画得小的时候一格更大；关了吸附一分钟一格，也不往末尾贴', () => {
    const minute = at(22, 13)
    expect(drop(minute, { pxPerMinute: 1 })).toEqual(placedAt(at(22)))
    expect(drop(at(22, 50), { pxPerMinute: 0.4 })).toEqual(placedAt(at(22, 30)))
    expect(drop(minute, { snap: false })).toEqual(placedAt(at(22, 11)))
    expect(drop(at(20, 10), { snap: false })).toEqual(placedAt(at(20, 8)))
  })

  it('挪已有的，按抓住的那一点算', () => {
    const source: DragSource = { kind: 'item', grab: 20 }
    expect(drop(at(22, 20), { source })).toEqual(placedAt(at(22)))
  })

  it('贴住末尾是紧跟，前后都吸', () => {
    expect(drop(at(20, 6) + 2.8)).toEqual(placedAfter('zz', at(20, 6)))
    expect(drop(at(20, 6) + 4.5)).toEqual(placedAfter('zz', at(20, 6)))
    expect(drop(at(20, 6) + 5)).toMatchObject({ target: { kind: 'at' } })
  })

  it('落在一块的前半是插到前面，后半是接在后面', () => {
    expect(drop(at(19, 10))).toEqual({
      kind: 'place',
      target: { kind: 'before', itemId: 'gi' },
      guide: at(19),
    })
    expect(drop(at(19, 35))).toEqual(placedAfter('gi', at(19, 45)))
  })

  it('脚本文件能粘在任何一行的块前后，夹在中间也行；空处只能放后台那一行', () => {
    const isFile = true
    expect(drop(at(19, 10), { isFile })).toMatchObject({ target: { kind: 'before', itemId: 'gi' } })
    expect(drop(at(20, 6) + 2.8, { isFile })).toEqual(placedAfter('zz', at(20, 6)))
    expect(drop(at(22), { isFile })).toEqual({ kind: 'refused', reason: 'row' })
    expect(drop(at(22, 2), { isFile, lane: 'bg:1' })).toEqual(placedAt(at(22), 'bg:1'))
  })

  it('按着 Shift 接在前一块后面，记下隔了几分钟，最多一天', () => {
    const shift = true
    const after = { kind: 'place', target: { kind: 'after', itemId: 'zz', gap: 14 } }
    expect(drop(at(20, 22), { shift })).toMatchObject(after)
    expect(drop(at(21, 20) + 1445, { shift, snap: false })).toMatchObject({
      target: { kind: 'at' },
    })
    // 前面什么都没有的照常
    expect(drop(at(18), { shift })).toMatchObject({ target: { kind: 'at' } })
  })

  it('现在线附近是马上跑，再往前是过去；挪已有的没有马上跑', () => {
    expect(drop(NOW + 2)).toEqual({ kind: 'now', guide: NOW })
    expect(drop(NOW - 2)).toEqual({ kind: 'now', guide: NOW })
    expect(drop(at(16, 50))).toEqual({ kind: 'refused', reason: 'past' })
    const source: DragSource = { kind: 'item', grab: 10 }
    expect(drop(NOW + 2, { source })).toEqual(placedAt(at(17, 25)))
    expect(drop(NOW - 1, { source })).toEqual({ kind: 'refused', reason: 'past' })
  })

  it('马上跑只能在它自己那一行；脚本文件要先排上，放在现在就是下一个五分钟', () => {
    expect(drop(NOW, { lane: 'user:guaji' })).toEqual({ kind: 'refused', reason: 'row' })
    const onRow = { isFile: true, lane: 'bg:1' }
    expect(drop(NOW, onRow)).toEqual(placedAt(at(17, 25), 'bg:1'))
  })

  it('拿起来放回原处就是没动，哪怕那儿压着别的块、贴着别的末尾；复制、换了行不算', () => {
    // 绝区零 19:30 到点，等原神跑完，画在 19:45
    const source: DragSource = { kind: 'item', grab: 10 }
    const origin = { lane: 'main', at: at(19, 45) }
    const put = (minute: number, part: Partial<DropInput> = {}) =>
      drop(minute, { source, origin, ...part })
    expect(put(at(19, 56))).toEqual({ kind: 'still', guide: at(19, 45) })
    expect(put(at(19, 53))).toEqual({ kind: 'still', guide: at(19, 45) })
    expect(put(at(19, 51))).not.toMatchObject({ kind: 'still' })
    expect(put(at(19, 56), { alt: true })).toMatchObject({ kind: 'place' })
    expect(put(at(19, 56), { lane: 'bg1' })).toEqual(placedAt(at(19, 45), 'bg1'))
    const loop: DragSource = {
      kind: 'loop',
      grab: 0,
      lane: 'emu:1',
      start: at(18, 9),
      first: at(18),
    }
    const drawn = { lane: 'emu:1', at: at(18, 9) }
    expect(drop(at(18, 10), { source: loop, lane: 'emu:1', origin: drawn }).kind).toBe('still')
  })

  it('已经受理的那一轮接不上也插不进，排在它后面的可以', () => {
    expect(drop(at(17, 50), { lane: 'emu:1' })).toEqual(placedAt(at(17, 50), 'emu:1'))
    expect(drop(at(18, 27) + 3, { lane: 'emu:1' })).toEqual(placedAfter('ba', at(18, 27)))
  })

  it('跳过的、完成后的动作都不能接', () => {
    const only = (part: Parameters<typeof run>[3]) => [run('x', at(19), at(20), part)]
    for (const part of [
      { state: 'skipped' as const },
      { power: 'Sleep' },
      { itemId: null },
      { start: null },
    ]) {
      expect(drop(at(19, 40), { runs: only(part) })).toMatchObject({ target: { kind: 'at' } })
    }
  })

  it('新用户的虚框里哪儿松手都是它那个时间，框外照常', () => {
    const hint = { lane: 'main', minute: at(18), length: 30 }
    for (const minute of [at(18, 1), at(18, 15), at(18, 29)]) {
      expect(drop(minute, { hint })).toEqual(placedAt(at(18)))
    }
    expect(drop(at(18, 45), { hint })).toEqual(placedAt(at(18, 45)))
    expect(drop(at(18, 15), { hint, lane: 'bg1' })).toEqual(placedAt(at(18, 15), 'bg1'))
    // 缩小以后框按最少 100 像素算
    expect(drop(at(19, 30), { hint, runs: [], pxPerMinute: 1 })).toEqual(placedAt(at(18)))
  })

  it('落点拿去放，就是看到的那样', () => {
    const result = drop(at(19, 10))
    if (result.kind !== 'place') throw new Error('没有落点')
    const bh = { scriptId: 'bh', file: null }
    const { plan } = insertItem(createPlan(), bh, result.target, createContext())
    expect(show(plan, 'main')).toContain('bh+gi 19:00')
  })
})

describe('拖循环的', () => {
  const source = (start: number): DragSource => ({
    kind: 'loop',
    grab: 5,
    lane: 'emu:1',
    start,
    first: at(18),
  })

  it('拖哪一轮都是挪下次，落在鼠标那儿，前面几轮跟着', () => {
    expect(drop(at(18, 45), { lane: 'emu:1', source: source(at(18)) })).toEqual({
      kind: 'next',
      next: at(18, 40),
      guide: at(18, 40),
    })
    expect(drop(at(20, 25), { lane: 'emu:1', source: source(at(20)) })).toEqual({
      kind: 'next',
      next: at(18, 20),
      guide: at(20, 20),
    })
  })

  it('下次不会挪到过去', () => {
    expect(drop(at(18), { lane: 'emu:1', source: source(at(20)) })).toMatchObject({
      next: at(17, 25),
    })
  })

  it('换一行只换行，间隔和时刻不变；按 Alt 是复制成定时', () => {
    expect(drop(at(20), { source: source(at(18)) })).toEqual({
      kind: 'lane',
      lane: 'main',
      guide: at(18),
    })
    expect(drop(at(22, 5), { lane: 'emu:1', source: source(at(18)), alt: true })).toEqual(
      placedAt(at(22), 'emu:1')
    )
  })
})

describe('拖完成后的动作', () => {
  const power = (minute: number, part: Partial<DropInput> = {}) =>
    drop(minute, { source: { kind: 'power', grab: null }, ...part })

  it('空处是定时；有在跑的时候，现在线上是都跑完就执行', () => {
    expect(power(at(20, 30))).toEqual(placedAt(at(20, 30)))
    expect(power(NOW + 1)).toEqual({ kind: 'now', guide: NOW })
    // 没有在跑的，后端会一直等到下一次有任务跑完，不如定在几分钟后
    expect(power(NOW, { runs: [] })).toEqual(placedAt(at(17, 25)))
  })

  it('放在已经受理的那一轮上，也是都跑完就执行', () => {
    expect(power(at(17, 40), { lane: 'emu:1' })).toEqual({ kind: 'now', guide: NOW })
  })

  it('放在队列哪一块上都是整条跑完以后，旧队列最后一块在别的行也算', () => {
    const part = { queueId: 'm9', occurrence: at(20, 30) }
    const chain = [
      run('m9', at(20, 30), at(20, 52), part),
      run('ss', at(20, 52), at(21, 5), { ...part, lane: 'bg1' }),
      // 明天那一轮不算
      run('m9', TOMORROW + at(20, 30), TOMORROW + at(20, 52), {
        ...part,
        occurrence: TOMORROW + at(20, 30),
      }),
    ]
    expect(power(at(20, 40), { runs: chain })).toEqual({
      kind: 'power',
      queueId: 'm9',
      guide: at(21, 5),
    })
  })

  it('放在块后面一点点，也算它的', () => {
    expect(power(at(21, 24))).toEqual({ kind: 'power', queueId: 'ef', guide: at(21, 20) })
    expect(power(at(21, 30))).toMatchObject({ kind: 'place' })
  })
})

describe('鼠标指着哪一行', () => {
  const lanes = ['main', 'emu:1', 'emu:2', 'user:guaji', 'bg1']

  it('放得了就是它，放不了落在最近一个能放的', () => {
    const allowed = ['main', 'user:guaji']
    expect(pickLane(lanes, allowed, 'main', 3.5)).toEqual({ lane: 'user:guaji', isNew: false })
    expect(pickLane(lanes, allowed, 'main', 1.2)).toEqual({ lane: 'main', isNew: false })
    expect(pickLane(lanes, allowed, 'main', 2.8)).toEqual({ lane: 'user:guaji', isNew: false })
  })

  it('最下面那条是它自己那一行，还没有就加上', () => {
    expect(pickLane(lanes, lanes, 'main', 5.4)).toEqual({ lane: 'main', isNew: false })
    expect(pickLane(lanes, [], 'emu:3', 5.4)).toEqual({ lane: 'emu:3', isNew: true })
    // 只能跑那一行、那一行又移掉了，指着哪儿都是加回来
    expect(pickLane(lanes, [], 'emu:3', 0.5)).toEqual({ lane: 'emu:3', isNew: true })
  })

  it('一行都放不了', () => {
    expect(pickLane(lanes, [], 'emu:2', 2.5)).toBeNull()
  })
})
