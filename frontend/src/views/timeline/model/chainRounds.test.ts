import { describe, expect, it } from 'vite-plus/test'
import { at, file, item, plan, queue, running, slot, task, waiting } from '../engine/testKit'
import { joinRounds } from './chainRounds'
import { run } from './editFixtures'
import type { StoredPart, TimelineRun } from './types'

const part = (id: string): StoredPart => ({ id, name: id })
/** a → 脚本 f → b，后端是 q、f、g 三条 */
const chain = plan(
  queue(
    'q',
    [
      item('a', 'main', 20),
      { ...file('f', 'before'), split: { own: part('f'), next: part('g') } },
      item('b', 'main', 10),
    ],
    { slots: [slot(18)], name: '早班' }
  )
)
const past = (
  taskId: string,
  queueId: string,
  itemId: string,
  start: number,
  end: number,
  more = {}
) => run(itemId, start, end, { taskId, queueId, occurrence: start, state: 'done', ...more })
const join = (more: Partial<Parameters<typeof joinRounds>[0]>) =>
  joinRounds({ past: [], live: [], waiting: [], plan: chain, isFresh: () => false, ...more })
const seen = (runs: readonly TimelineRun[]) =>
  runs.map(({ round, index, trigger, queueId }) => [round, index, trigger, queueId])

describe('一串在后端是几个任务，接成一轮', () => {
  const first = past('t1', 'q', 'a', at(18), at(18, 20), { trigger: 'cycle' })
  const second = past('t2', 'f', 'f/before', at(18, 20) + 0.02, at(18, 25))
  const third = past('t3', 'g', 'b', at(18, 25) + 0.02, at(18, 30))

  it('后面几段跟着第一段：触发、受理时刻、先后都照它', () => {
    const joined = join({ past: [first, second, third] }).past
    expect(seen(joined)).toEqual([0, 1, 2].map(i => ['q@1080/cycle', i, 'cycle', 'q']))
    expect(joined.map(({ occurrence }) => occurrence)).toEqual(Array(3).fill(at(18)))
    expect(joined[2].key).toBe('q@1080/cycle/b')
  })

  it('第一段排过队的，后面几段也写原定几点', () => {
    const queued = { ...first, planned: at(17, 50) }
    const joined = join({ past: [queued, second] }).past
    expect(joined.map(({ planned }) => planned)).toEqual([at(17, 50), at(17, 50)])
  })

  it('各接各的上一轮；手动从中间跑的自己起头，后面的跟着它', () => {
    const manual = past('t4', 'f', 'f/before', at(20), at(20, 5), { trigger: 'manual' })
    const last = past('t5', 'g', 'b', at(20, 5), at(20, 10))
    const joined = join({ past: [first, second, third, manual, last] }).past
    expect(seen(joined).slice(3)).toEqual([
      ['t4', 0, 'manual', 'q'],
      ['t4', 1, 'manual', 'q'],
    ])
  })

  it('在跑的、在排队的也接得上；叫画面上那条的名字', () => {
    const now = task('f', at(18, 20), [running('f/before', 'bg:1', 5, at(18, 20))])
    const { live } = join({ past: [first], live: [now] })
    expect(live[0]).toMatchObject({
      queueId: 'q',
      partId: 'f',
      name: '早班',
      round: { key: 'q@1080/cycle', trigger: 'cycle', occurrence: at(18) },
      offset: 1,
      count: 3,
    })
    const one = waiting('g', at(18, 25), { kind: 'follow' })
    expect(join({ past: [first, second], waiting: [one] }).waiting[0].after).toMatchObject({
      round: { key: 'q@1080/cycle' },
      offset: 2,
    })
  })

  it('前一段刚跑完、下一段还没排进来，先补上；停掉的、已经有了的不补', () => {
    const isFresh = () => true
    expect(join({ past: [first], isFresh }).waiting).toMatchObject([
      { id: null, kind: 'follow', partId: 'f', planned: at(18, 20), after: { offset: 1 } },
    ])
    expect(join({ past: [{ ...first, state: 'stopped' }], isFresh }).waiting).toEqual([])
    const one = waiting('f', at(18, 20), { kind: 'follow' })
    expect(join({ past: [first], waiting: [one], isFresh }).waiting).toHaveLength(1)
    expect(join({ past: [first, second], isFresh }).waiting).toMatchObject([{ partId: 'g' }])
  })

  it('没有夹着脚本文件的，原样交回', () => {
    const [runs, simple] = [[first], plan(queue('q', [item('a', 'main', 20)]))]
    expect(join({ past: runs, plan: simple }).past).toBe(runs)
  })
})
