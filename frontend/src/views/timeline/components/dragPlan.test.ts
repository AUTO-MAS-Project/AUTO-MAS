import { describe, expect, it } from 'vite-plus/test'
import type { DropResult } from '../model/edit'
import { at, createContext, createPlan, item, queue, run, show, slot } from '../model/editFixtures'
import { applyDrop, joinedOnce, withoutDragged, withRealIds } from './dragPlan'
import type { Dragged } from './dragPlan'

it('拿起整条时，接在它后面的一起拿走，不然落点会撞上它们', () => {
  const plan = createPlan()
  const follow = (queueId: string) => ({ follow: { queueId, minutes: 5 } })
  plan.queues.push(queue('x', [item('x', 'main')], follow('gi')))
  plan.queues.push(queue('y', [item('y', 'main')], follow('x')))
  const held: Dragged = { kind: 'run', name: '原神', run: run('gi', at(19), at(19, 45)) }
  const left = withoutDragged(plan, held, createContext())
  expect(show(left, 'main')).toEqual(['zz 19:30', 'ef 20:45 →Reboot'])
})

it('接到只跑一次的那条里，说得出只在哪天；挪它自己、接到每天的都不说', () => {
  const plan = createPlan()
  plan.queues.find(({ id }) => id === 'gi')!.slots[0].once = 0
  const join = (itemId: string, held: string) => {
    const dragged: Dragged = { kind: 'run', name: '', run: run(held, at(19), at(20)) }
    const target = { kind: 'after', itemId } as const
    return joinedOnce(plan, dragged, { kind: 'place', target, guide: at(20) })
  }
  expect(join('gi', 'zz')).toEqual({ queueId: 'gi', day: 0 })
  expect(join('gi', 'gi')).toBeNull()
  expect(join('ef', 'zz')).toBeNull()
})

describe('拖着的时候刚好存完', () => {
  const ids: Record<string, string> = { 'new-q': 'q', 'new-i': 'bh', 'new-s': 's', 'new-gi': 'gi' }
  const realId = (id: string) => ids[id] ?? id
  const held: Dragged = {
    kind: 'run',
    name: '崩坏三',
    run: run('new-i', at(21), at(21, 30), { queueId: 'new-q', slotId: 'new-s' }),
  }
  const saved = () => {
    const plan = createPlan()
    plan.queues.push(queue('q', [item('bh', 'main')], { slots: [slot(at(21), { id: 's' })] }))
    return plan
  }
  const drop = (result: DropResult) => {
    const real = withRealIds(held, result, realId)
    const options = { copy: false, newLane: null }
    return show(
      applyDrop(saved(), real.dragged, real.result, options, createContext()).plan,
      'main'
    )
  }

  it('手里那一块换成存好以后的 id，照样挪得动', () => {
    const target = { kind: 'at', lane: 'main', minute: at(22) } as const
    expect(drop({ kind: 'place', target, guide: at(22) })).toContain('bh 22:00')
  })

  it('接到的那一块也是刚建的，一起换', () => {
    const target = { kind: 'after', itemId: 'new-gi' } as const
    expect(drop({ kind: 'place', target, guide: at(19, 45) })).toContain('gi+bh 19:00')
  })
})
