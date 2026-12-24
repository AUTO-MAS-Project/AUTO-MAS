import { afterEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, ref } from 'vue'
import type { PlanEdit, TimelineContext } from '../context'
import { at, createContext, file, item, queue, run, slot } from '../model/editFixtures'
import type { TimelinePlan, TimelineQueue, TimelineRun } from '../model/types'
import type { BlockView } from './blockModel'
import { clipActions } from './clipActions'
import type { RunText } from './useRunText'

const notice = vi.hoisted(() => vi.fn())
vi.mock('./useRemove', () => ({ useRemove: () => ({ remove: vi.fn(), notice }) }))
afterEach(() => vi.clearAllMocks())

function setup(queues: TimelineQueue[], shown: TimelineRun) {
  const plan = ref<TimelinePlan>({ lanes: [], queues })
  const itemOf = (id: string | null) =>
    plan.value.queues.flatMap(q => q.items).find(i => i.id === id)
  const calls = { dropWaiting: vi.fn(), start: vi.fn(), startFrom: vi.fn() }
  const edit = (change: PlanEdit) => (plan.value = change(plan.value))
  const ctx = { ...calls, plan: computed(() => plan.value), itemOf, edit }
  const text = {
    t: (key: string) => key,
    slotText: String,
    shortDate: String,
    editContext: createContext,
  }
  const actions = () =>
    clipActions(
      ctx as unknown as TimelineContext,
      text as unknown as RunText,
      { run: shown } as BlockView
    )
  return {
    plan,
    calls,
    keys: () => actions().map(({ key }) => key),
    pick: (key: string) => actions().find(action => action.key === key)!,
  }
}

const gi = (part: Partial<TimelineQueue> = {}) =>
  queue('gi', [item('gi', 'main')], { slots: [slot(at(19), { id: 's' })], ...part })

describe('右键菜单', () => {
  it('在排队的能取消这一次；手动点的写取消，到点来的写这次不跑', () => {
    const waiting = (trigger: TimelineRun['trigger']) =>
      setup([gi()], run('gi', at(19), at(20), { state: 'waiting', waitingId: 'w', trigger }))
    expect(waiting('manual').pick('drop').label).toBe('core.common.cancel')
    const { pick, calls } = waiting('timed')
    expect(pick('drop').label).toBe('core.timeline.panel.skipOnce')
    pick('drop').act()
    expect(calls.dropWaiting).toHaveBeenCalledWith('w')
  })

  it('只跑画着的那一天，再点一次改回每天', () => {
    const { plan, pick } = setup([gi()], run('gi', at(43), at(44), { slotId: 's' }))
    pick('once').act()
    expect(plan.value.queues[0].slots[0].once).toBe(1)
    expect(notice).not.toHaveBeenCalled()
    pick('once').act()
    expect(plan.value.queues[0].slots[0]).toMatchObject({ once: null, days: Array(7).fill(true) })
  })

  it('好几块的只跑一次，跑完会从时间轴上消失，先说一声；粘着脚本文件的不算', () => {
    const shown = run('gi', at(19), at(20), { slotId: 's' })
    const once = (own: TimelineQueue) => setup([own], shown).pick('once').act()
    once(gi({ items: [item('gi', 'main'), file('gi', 'after')] }))
    expect(notice).not.toHaveBeenCalled()
    once(gi({ items: [item('gi', 'main'), item('zz', 'main')] }))
    expect(notice).toHaveBeenCalledOnce()
  })

  it('脚本文件后面还有别的，单独跑不了，只能从它往后跑', () => {
    const own = gi({ items: [file('gi', 'before'), item('gi', 'main')] })
    const shown = run('gi/before', at(19), at(19, 5), {
      queueId: 'gi',
      scriptId: null,
      file: 'a.bat',
    })
    const { keys } = setup([own], shown)
    expect(keys()).toContain('runFrom')
    expect(keys()).not.toContain('run')
  })
})
