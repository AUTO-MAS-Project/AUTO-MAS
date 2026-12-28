import { describe, expect, it, vi } from 'vite-plus/test'
import { computed, reactive, ref } from 'vue'
import type { PlanEdit } from '../context'
import { createClock } from '../model/clock'
import { insertItem, setGap } from '../model/edit'
import { at, createContext, file, item, loop, NOW, queue, show, slot } from '../model/editFixtures'
import type { TimelineItem, TimelineQueue } from '../model/types'
import { useItemSettings } from './useItemSettings'
import type { RunPanelState } from './useRunPanel'

const shared = vi.hoisted(() => ({ ctx: null as unknown }))
const reveal = vi.fn()
vi.mock('../context', () => ({ useTimelineContext: () => shared.ctx }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key, locale: ref('zh-CN') }) }))

/** 选中 pick 找到的那一块，交回设置页和改完的安排。 */
function setup(
  queues: TimelineQueue[],
  pick: (item: TimelineItem) => boolean,
  change: PlanEdit = plan => plan
) {
  const plan = ref(change({ lanes: [], queues }))
  shared.ctx = {
    now: ref(NOW),
    beat: ref(NOW),
    clock: ref(createClock(new Date(2026, 11, 23))),
    plan,
    runs: ref([]),
    files: ref([]),
    lanes: ref([]),
    addableLanes: ref([]),
    scriptOf: () => undefined,
    selection: ref({ source: 'board' }),
    revealCurrent: reveal,
    edit: (next: PlanEdit) => (plan.value = next(plan.value)),
  }
  const own = computed(() => plan.value.queues.find(entry => entry.items.some(pick))!)
  const panel = reactive({
    queue: own,
    item: computed(() => own.value.items.find(pick)),
    script: undefined,
    run: null,
    power: null,
  })
  return { plan, settings: useItemSettings(panel as unknown as RunPanelState) }
}
const named = (id: string) => (entry: TimelineItem) => entry.scriptId === id
const isMid = (entry: TimelineItem) => entry.file === 'mid.bat'

describe('头上粘着脚本文件的', () => {
  const daily = () =>
    queue('q', [file('q', 'before'), item('a', 'main')], { slots: [slot(at(19))] })

  it('时间在托管上改，脚本文件只写排在它前面', () => {
    const lead = setup([daily()], named('a')).settings
    expect([lead.hasTriggers.value, lead.before.value, lead.gap.value]).toEqual([true, null, null])
    const head = setup([daily()], entry => entry.file !== null).settings
    expect([head.hasTriggers.value, head.isGlued.value]).toEqual([false, true])
    expect([head.ahead.value?.id, head.gap.value]).toEqual(['a', 0])
  })

  it('在脚本文件上写隔几分钟，它带着时间单独成一条；写回 0 又是一条', () => {
    const { plan, settings } = setup([daily()], entry => entry.file !== null)
    settings.setGapTo('15')
    expect(show(plan.value)).toEqual(['before.bat 19:00', 'a 接q隔15'])
    expect([settings.isGlued.value, settings.hasTriggers.value]).toEqual([false, true])
    const back = setup(plan.value.queues, named('a'))
    expect([back.settings.before.value?.file, back.settings.gap.value]).toEqual(['before.bat', 15])
    back.settings.setGapTo('0')
    expect(show(back.plan.value)).toEqual(['before.bat+a@main 19:00'])
  })

  it('托管改成接在后面，带着整条走；前面那条的不能选', () => {
    const other = queue('p', [item('b', 'main')], { slots: [slot(at(18))] })
    const { plan, settings } = setup([other, daily()], named('a'))
    expect(settings.targets.value.map(({ id }) => id)).toEqual(['b'])
    settings.setStart('after')
    expect(show(plan.value)).toEqual(['b+before.bat@bg:1+a 18:00'])
  })
})

it('夹在中间的脚本文件改成到点，后面的托管留在原来那一行', () => {
  const pair = queue('q', [item('a', 'main'), item('b', 'main')], { slots: [slot(at(18))] })
  const target = { kind: 'after' as const, itemId: 'a' }
  const { plan, settings } = setup(
    [pair],
    isMid,
    old => insertItem(old, { scriptId: null, file: 'mid.bat' }, target, createContext()).plan
  )
  expect(show(plan.value)).toEqual(['a+mid.bat@bg:1+b 18:00'])
  settings.setStart('at')
  expect(plan.value.queues.map(({ items }) => items.map(({ lane }) => lane))).toEqual([
    ['main'],
    ['bg:1', 'main'],
  ])
})

it('换一个接着的，隔的几分钟不变', () => {
  const queues = [
    queue('a', [item('a', 'main')], { slots: [slot(at(18))] }),
    queue('b', [item('b', 'main'), item('c', 'main')], { slots: [slot(at(19))] }),
  ]
  const { plan, settings } = setup(queues, named('c'), old => setGap(old, 'c', 20, createContext()))
  expect(settings.gap.value).toBe(20)
  settings.joinTo('a')
  expect(show(plan.value)).toEqual(['a 18:00', 'b 19:00', 'c 接a隔20'])
})

describe('接在后面、自己又有时间的', () => {
  const extra = () => [
    queue('a', [item('a', 'main')], { slots: [slot(at(18))] }),
    queue('b', [item('b', 'main')], {
      slots: [slot(at(9), { id: 'x' }), slot(at(12))],
      follow: { queueId: 'a', minutes: 15 },
    }),
  ]

  it('两样都列出来；改时间不影响接在后面，时间轴跟过去', () => {
    const { plan, settings } = setup(extra(), named('b'))
    expect([settings.hasTriggers.value, settings.hasExtra.value]).toEqual([false, true])
    expect([settings.before.value?.id, settings.gap.value]).toEqual(['a', 15])
    reveal.mockClear()
    settings.setTimes('x', '10:30')
    expect(show(plan.value)[1]).toBe('b 10:30/12:00 接a隔15')
    expect(reveal).toHaveBeenCalledOnce()
  })

  it('改成到点，只剩它自己的那几个时间', () => {
    const { plan, settings } = setup(extra(), named('b'))
    settings.setStart('at')
    expect(show(plan.value)[1]).toBe('b 09:00/12:00')
  })
})

it('没排的脚本文件：不能接在它后面；加一个时间就是下一个半点', () => {
  const loose = queue('f', [file('f', 'before')])
  const daily = queue('a', [item('a', 'bg:1')], { slots: [slot(at(18))] })
  expect(setup([loose, daily], named('a')).settings.targets.value).toEqual([])
  const { plan, settings } = setup([loose, daily], entry => entry.file !== null)
  expect(settings.targets.value.map(({ id }) => id)).toEqual(['a'])
  settings.addTime()
  expect(show(plan.value)[0]).toBe('before.bat 18:00')
})

it('间隔比一轮短才提醒：桌面上的会排队，从结束算起的不会积', () => {
  const warns = (lane: string, every: number, anchor: 'start' | 'finish' = 'start') =>
    setup([queue('q', [item('a', lane)], { loop: loop(every, { anchor }) })], named('a')).settings
      .pilesUp.value
  expect(warns('bg:1', 20)).toBe(true)
  expect(warns('emu:1', 20)).toBe(true)
  expect(warns('bg:1', 30)).toBe(false)
  expect(warns('bg:1', 20, 'finish')).toBe(false)
  expect(warns('main', 20)).toBe(false)
})
