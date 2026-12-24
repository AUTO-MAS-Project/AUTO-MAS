import { describe, expect, it } from 'vite-plus/test'
import { computed, nextTick, ref, shallowRef } from 'vue'
import { at, file, item, live, plan, project, queue, running, slot, task } from './engine/testKit'
import { run } from './model/editFixtures'
import type { LiveTask, TimelineQueue, TimelineRun } from './model/types'
import { useTimelineSelection } from './useTimelineSelection'

function setup(...queues: TimelineQueue[]) {
  const source = shallowRef(plan(...queues))
  const tasks = shallowRef<LiveTask[]>([])
  const runs = computed(() => project(source.value, live(at(17), { tasks: tasks.value })).runs)
  const collapsed = ref(false)
  return {
    source,
    tasks,
    runs,
    ...useTimelineSelection({ plan: source, runs, collapsed } as never),
  }
}

describe('右上选中的', () => {
  it('窄窗口里去看一眼日志，还算在挑账号', async () => {
    const { selectScript, picks, tab, picking } = setup(
      queue('q', [item('a', 'main', 5)], { slots: [slot(20)] })
    )
    selectScript('a')
    picks.value = ['u']
    await nextTick()
    tab.value = 'log'
    await nextTick()
    expect(picking.value).toBe(true)
    tab.value = 'settings'
    await nextTick()
    tab.value = 'log'
    await nextTick()
    expect(picking.value).toBe(false)
  })

  it('单独的完成后动作改了时间、存好换了 id，还是它', () => {
    const timer = (id: string, hour: number) =>
      queue(id, [], { slots: [slot(hour)], power: 'Sleep' })
    const { source, runs, selectRun, renamed, current } = setup(timer('new', 20))
    selectRun(runs.value[0])
    source.value = plan(timer('new', 21))
    expect(current.value).toMatchObject({ power: 'Sleep', start: at(21) })
    renamed(new Map([['new', 'q1']]))
    source.value = plan(timer('q1', 21))
    expect(current.value?.queueId).toBe('q1')
  })

  it('计划起来以后，选中的跟到在跑的那次', () => {
    const { tasks, runs, selectRun, current } = setup(
      queue('q', [item('a', 'main', 5)], { slots: [slot(17, 1), slot(20)] })
    )
    selectRun(runs.value[0])
    const accepted = at(17, 1) + 0.02
    tasks.value = [task('q', accepted, [running('a', 'main', 5, accepted)])]
    expect(current.value).toMatchObject({ taskId: 't-q', state: 'running' })
  })

  it('左上开始、先排着的，开跑了跟过去，跑完停在它上；取消了不跳到别的在跑的上', async () => {
    const direct = (id: string, part: Partial<TimelineRun>) =>
      run(id, at(17), at(18), { queueId: null, itemId: null, trigger: 'manual', ...part })
    const other = direct('one', { taskId: 't1', state: 'running' })
    const queued = direct('two', { waitingId: 'w', state: 'waiting' })
    const runs = shallowRef([other, queued])
    const { selectRun, current } = useTimelineSelection({
      plan: ref(plan()),
      runs,
      collapsed: ref(false),
    } as never)
    selectRun(queued)
    expect(current.value).toBe(queued)
    runs.value = [other]
    expect(current.value).toBeNull()
    runs.value = [other, queued]
    selectRun(queued)
    expect(current.value).toBe(queued)
    runs.value = [other, direct('two', { key: 'begun', taskId: 't2', state: 'running' })]
    await nextTick()
    expect(current.value?.key).toBe('begun')
    runs.value = [other, direct('two', { key: 'begun', taskId: 't2', state: 'done' })]
    await nextTick()
    expect(current.value).toMatchObject({ key: 'begun', state: 'done' })
  })

  it.each(['running', 'waiting'] as const)(
    '有托管直接开始、状态是 %s 时，点别的没排的托管就看它，能勾账号',
    state => {
      const busy = run('one', at(17), at(18), { queueId: null, itemId: null, state })
      const { selectRun, selectScript, current, picking, selection } = useTimelineSelection({
        plan: ref(plan()),
        runs: shallowRef([busy]),
        collapsed: ref(false),
      } as never)
      selectRun(busy)
      expect(current.value).toBe(busy)
      selectScript('two')
      expect([current.value, picking.value]).toEqual([null, true])
      expect(selection.value.scriptId).toBe('two')
    }
  )

  it('选中的那块去掉了，换到同一个托管还排着的下一块；加回来又是它，都没了才是没排', () => {
    const block = (id: string, hour: number) =>
      queue(id, [item(id, 'main', 5, { scriptId: 'a' })], { slots: [slot(hour)] })
    const other = queue('b', [item('b', 'main', 5)], { slots: [slot(18)] })
    const [late, soon, picked] = [block('late', 22), block('soon', 20), block('picked', 19)]
    const { source, runs, selectRun, selection, current } = setup(other, late, soon, picked)
    selectRun(runs.value.find(({ itemId }) => itemId === 'picked')!)
    source.value = plan(other, late, soon)
    expect([selection.value.itemId, current.value?.itemId]).toEqual(['soon', 'soon'])
    source.value = plan(other, late, soon, picked)
    expect(current.value?.itemId).toBe('picked')
    source.value = plan(other)
    expect(selection.value).toMatchObject({ itemId: null, scriptId: 'a' })
    expect(current.value).toBeNull()
  })

  it('点脚本文件：排着的看下一次，没排的看它自己那条，能直接开始', () => {
    const own = (id: string, name: string, more = {}) =>
      queue(id, [{ ...file(id, 'before'), file: name }], more)
    const { selectFile, selection, current, picking } = setup(
      own('p', 'planned.bat', { slots: [slot(20)] }),
      own('l', 'loose.bat')
    )
    selectFile('planned.bat')
    expect(current.value).toMatchObject({ file: 'planned.bat', start: at(20) })
    selectFile('loose.bat')
    expect(selection.value.itemId).toBe('l/before')
    expect([current.value, picking.value]).toEqual([null, true])
  })
})
