import { describe, expect, it } from 'vite-plus/test'
import type { TimelineLiveTask } from '@/api'
import type { TaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { createClock } from './clock'
import { finishedBlocks, progressOf, toLiveTask, toWaiting, type LiveTaskInput } from './liveTasks'
import type { TimelinePlan, TimelineScript } from './types'

const clock = createClock(new Date(2026, 11, 23, 9))
const at = (hour: number, minute = 0) => new Date(2026, 11, 23, hour, minute).toISOString()
const plan: TimelinePlan = {
  lanes: [{ id: 'emu:1', kind: 'emulator', name: '模拟器 1' }],
  queues: [
    {
      id: 'q1',
      name: '早晚日常',
      paused: false,
      slots: [],
      startup: 'Never',
      loop: null,
      follow: null,
      power: null,
      powerDelay: 1,
      items: ['i1', 'i2'].map(id => ({
        id,
        scriptId: 's1',
        file: null,
        role: null,
        lane: 'emu:1',
        users: null,
        days: Array<boolean>(7).fill(true),
        estimate: id === 'i1' ? 40 : null,
      })),
    },
  ],
}
const script: TimelineScript = {
  id: 's1',
  name: '方舟',
  type: 'Maa',
  users: ['a1', 'a2', 'off'].map(id => ({ id, name: id, enabled: id !== 'off' })),
  lane: 'emu:1',
  lanes: ['emu:1'],
  takesTurns: true,
  estimate: null,
}
const input: LiveTaskInput = {
  toMinute: instant => clock.toMinute(new Date(instant)),
  plan,
  scriptOf: id => (id === 's1' ? script : undefined),
  estimateOf: () => 25,
}
/** 运行树里的几个托管，按先后是 n0、n1……，每个带一个账号 */
const running = (
  statuses: string[],
  more: Partial<TaskRuntimeState> = {},
  scripts: { script_before?: string; script_after?: string } = {}
): TaskRuntimeState =>
  ({
    taskId: 't1',
    mode: 'AutoProxy',
    trigger: 'timed',
    phase: 'active',
    taskName: '早晚日常',
    completedAt: null,
    tree: {
      info: {},
      execution: { after_accomplish: 'Shutdown', after_accomplish_delay: 2, ...scripts },
      scripts: {
        order: statuses.map((_, index) => ({ uid: `n${index}` })),
        data: Object.fromEntries(
          statuses.map((status, index) => [
            `n${index}`,
            {
              info: { script_id: 's1', name: '方舟', status },
              users: {
                order: [{ uid: `u${index}` }],
                data: { [`u${index}`]: { info: { user_id: 'a1', name: '甲', status } } },
              },
            },
          ])
        ),
      },
    },
    ...more,
  }) as unknown as TaskRuntimeState
const place = (
  spans: Record<string, [string | null, string | null]> = {},
  more: Partial<TimelineLiveTask> = {}
): TimelineLiveTask => ({
  taskId: 't1',
  queueId: 'q1',
  acceptedAt: at(17),
  scriptFile: null,
  places: {
    n0: { lane: 'emu:1', queueItemId: 'i1' },
    n1: { lane: 'emu:1', queueItemId: 'i2' },
  },
  spans: Object.fromEntries(
    Object.entries(spans).map(([id, [startedAt, endedAt]]) => [id, { startedAt, endedAt }])
  ),
  turns: {},
  ...more,
})

describe('运行树换成时间轴上的在跑任务', () => {
  it('同一个托管排了两次也对得上各自那一块，前一项收尾就轮到下一项', () => {
    const spans = { n0: [at(17, 1), at(17, 30)], u0: [at(17, 1), at(17, 29)] } as const
    const task = toLiveTask(
      running(['完成', '等待']),
      place(structuredClone(spans) as never),
      input
    )
    expect(task).toMatchObject({
      queueId: 'q1',
      accepted: 1020,
      power: 'Shutdown',
      powerDelay: 2,
    })
    expect(task?.items).toMatchObject([
      {
        itemId: 'i1',
        state: 'done',
        due: 1020,
        start: 1021,
        end: 1050,
        estimate: 40,
        users: ['a1'],
        accounts: [{ id: 'a1', name: '甲', status: '完成', start: 1021, end: 1049 }],
      },
      { itemId: 'i2', state: 'waiting', due: 1050, start: null, lane: 'emu:1', estimate: 25 },
    ])
  })

  it('排过队的带着原定几点，跑完、记录还没读回来时也有；推算照旧用受理时刻', () => {
    const queued = place({ n0: [at(17, 1), at(17, 30)] }, { plannedAt: at(16, 50) })
    const state = running(['完成', '等待'])
    expect(toLiveTask(state, queued, input)?.round).toMatchObject({
      planned: 1010,
      occurrence: 1020,
    })
    expect(finishedBlocks(state, queued)[0].plannedAt).toBe(at(16, 50))
  })

  it('各种状态各归各的；今天不跑的不占先后，轮到的那项后面都是还没轮到', () => {
    const states = (...statuses: string[]) =>
      toLiveTask(running(statuses), place(), input)?.items.map(item => item.state)
    expect(states('已取消', '部分失败', '异常', '跳过', '运行', '等待')).toEqual([
      'stopped',
      'failed',
      'failed',
      'skipped',
      'running',
      'pending',
    ])
    expect(states('跳过', '等待', '等待')).toEqual(['skipped', 'waiting', 'pending'])
  })

  it('打开原生配置不算在跑；树、在哪一行有一样没到的先不画', () => {
    expect(toLiveTask(running(['运行'], { mode: 'ScriptConfig' }), place(), input)).toBeNull()
    expect(toLiveTask(running(['运行'], { tree: null }), place(), input)).toBeNull()
    expect(toLiveTask(running(['运行']), undefined, input)).toBeNull()
  })

  it('只跑脚本文件的任务，整个任务就是那一块', () => {
    const file = place({}, { queueId: 'q9', scriptFile: 'D:\\a.bat', places: {} })
    const scripts = { script_before: 'D:\\a.bat' }
    const task = toLiveTask(running([], {}, scripts), file, input)
    expect(task?.items).toMatchObject([
      { itemId: 'q9/before', file: 'D:\\a.bat', lane: 'bg:1', state: 'running', start: 1020 },
    ])
    expect(finishedBlocks(running([], {}, scripts), file)).toEqual([])
    const completedAt = Date.parse(at(17, 3))
    const over = running([], { phase: 'completed', completedAt, outcome: 'success' }, scripts)
    // 编号就是后端给这条记录的，读回来以后不会画两块
    expect(finishedBlocks(over, file)).toMatchObject([
      { recordId: 't1', startedAt: at(17), endedAt: at(17, 3), status: 'done' },
    ])
  })
})

describe('带着托管的运行前、运行后脚本', () => {
  const scripts = { script_before: 'D:\\pre.bat', script_after: 'D:\\post.bat' }
  // 17:03 脚本跑完，轮到第一个托管
  const turned = { turns: { n0: at(17, 3) } }
  const items = (statuses: string[], spans: Parameters<typeof place>[0] = {}, more = {}) =>
    toLiveTask(running(statuses, {}, scripts), place(spans, more), input)?.items.map(
      ({ itemId, state, start, end }) => [itemId, state, start, end]
    )
  const first: [string, string | null] = [at(17, 4), null]

  it('运行前是受理到轮到第一个托管；它在跑的时候还没轮到托管', () => {
    expect(items(['等待', '等待'])).toEqual([
      ['q1/before', 'running', 1020, null],
      ['i1', 'pending', null, null],
      ['i2', 'pending', null, null],
      ['q1/after', 'pending', null, null],
    ])
    expect(items(['运行', '等待'], { n0: first }, turned)?.slice(0, 2)).toEqual([
      ['q1/before', 'done', 1020, 1023],
      ['i1', 'running', 1024, null],
    ])
    // 脚本跑完了，托管在等别人让出模拟器
    const waits = running(['等待', '等待'], {}, scripts)
    expect(toLiveTask(waits, place({}, turned), input)?.items.slice(0, 2)).toMatchObject([
      { state: 'done', end: 1023 },
      { state: 'waiting', due: 1023 },
    ])
  })

  it('运行后是最后一个托管结束到任务结束', () => {
    const spans = { n0: [at(17, 3), at(17, 20)], n1: [at(17, 20), at(17, 40)] }
    const both = spans as unknown as Parameters<typeof place>[0]
    expect(items(['完成', '完成'], both)?.at(-1)).toEqual(['q1/after', 'running', 1060, null])
    const completedAt = Date.parse(at(17, 42))
    const done = (outcome: string) =>
      finishedBlocks(
        running(['完成', '完成'], { phase: 'completed', completedAt, outcome } as never, scripts),
        place(both, turned)
      ).filter(block => block.fileRole)
    expect(done('success')).toMatchObject([
      { recordId: 't1/before', fileRole: 'before', startedAt: at(17), endedAt: at(17, 3) },
      { fileRole: 'after', startedAt: at(17, 40), endedAt: at(17, 42), status: 'done' },
    ])
    expect(done('cancelled')[1].status).toBe('stopped')
  })

  it('半路停掉的，没轮到的运行后脚本不画', () => {
    const over = running(['已取消', '等待'], { phase: 'completed' }, scripts)
    const spans = { n0: [at(17, 3), at(17, 5)] } as unknown as Parameters<typeof place>[0]
    const roles = finishedBlocks(over, place(spans)).map(
      block => block.fileRole ?? block.queueItemId
    )
    expect(roles).toEqual(['before', 'i1'])
    // 只有一个托管的，停掉以后也没有没轮到的
    const only = running(['已取消'], { phase: 'completed' }, scripts)
    expect(finishedBlocks(only, place(spans)).map(block => block.fileRole)).toEqual([
      'before',
      null,
    ])
  })
})

it('只有状态动了才要重读，推日志、换名字不算', () => {
  const before = progressOf(running(['运行', '等待']))
  expect(progressOf(running(['运行', '等待'], { log: '一行', taskName: 'x' }))).toBe(before)
  expect(progressOf(running(['完成', '等待']))).not.toBe(before)
})

describe('接口说的在排队的', () => {
  const waiting = (more: object) =>
    toWaiting(
      {
        waitingId: 'w',
        queueId: null,
        picks: [],
        plannedAt: at(17),
        kind: 'manual' as never,
        ...more,
      },
      input
    )

  it('整条的不带项；挑了几项的照队列里那一项画', () => {
    expect(waiting({ queueId: 'q1', kind: 'cycle' })).toEqual({
      id: 'w',
      kind: 'cycle',
      partId: 'q1',
      items: null,
      planned: 1020,
      after: null,
    })
    const picked = waiting({ queueId: 'q1', picks: [{ id: 'i1', users: ['a2'] }] })
    expect(picked.items).toMatchObject([
      { itemId: 'i1', scriptId: 's1', lane: 'emu:1', users: ['a2'], estimate: 40 },
    ])
  })

  it('直接跑托管的照托管自己的设置，没挑账号的是启用着的全部', () => {
    expect(waiting({ picks: [{ id: 's1', users: [] }] }).items).toMatchObject([
      { itemId: null, scriptId: 's1', lane: 'emu:1', users: ['a1', 'a2'], state: 'pending' },
    ])
  })
})
