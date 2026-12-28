// @vitest-environment vue-client
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, defineComponent, nextTick, shallowRef, type Ref } from 'vue'
import type { RunRecord, TimelineLiveTask } from '@/api'
import type { TaskRuntimeState } from '@/composables/useTaskRuntimeState'
import { testView } from '../../../tests/vueRenderer'
import type { TimelineContext } from './context'
import { file, item, loop, queue, slot } from './engine/testKit'
import { addSlot, moveSlot } from './model/edit'
import type { Lane, TimelineItem, TimelinePlan, TimelineScript } from './model/types'

const { NO_LIVE } = vi.hoisted(() => ({ NO_LIVE: { tasks: [], waiting: [] } }))
const mocks = vi.hoisted(() => ({
  tasks: null as unknown as Ref<Map<string, unknown>>,
  countdown: null as unknown as Ref<unknown>,
  startTasks: vi.fn(),
  cancelWaiting: vi.fn(async () => {}),
  accepted: vi.fn(),
  warning: vi.fn(),
  stopTask: vi.fn(async () => {}),
  cancelPower: vi.fn(async () => {}),
  setPower: vi.fn(async () => {}),
  fetchLive: vi.fn(async (): Promise<{ tasks: unknown[]; waiting: unknown[] }> => NO_LIVE),
  getPower: vi.fn(async () => ({ code: 200, signal: 'NoAction' })),
  data: null as unknown,
}))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), warning: mocks.warning },
  theme: { useToken: () => ({ token: { value: {} } }) },
}))
vi.mock('@/api', () => ({
  PowerSignal: { NO_ACTION: 'NoAction' },
  TaskMode: { AUTO_PROXY: 'AutoProxy' },
  Service: { getPowerApiDispatchGetPowerPost: mocks.getPower },
}))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('@/composables/useTaskRuntimeState', () => ({
  useTaskRuntimeState: () => ({ tasks: mocks.tasks }),
  getTaskRuntimeState: (id: string) => mocks.tasks.value.get(id),
  registerAcceptedTask: mocks.accepted,
}))
vi.mock('@/composables/useAppLifecycle', () => ({
  useAppLifecycle: () => ({
    powerCountdown: mocks.countdown,
    cancelPowerCountdown: mocks.cancelPower,
  }),
}))
vi.mock('@/composables/useTaskApi', () => ({
  useTaskApi: () => ({ stopTask: mocks.stopTask }),
}))
vi.mock('@/services/websocket/connection', () => ({ onConnected: () => () => {} }))
vi.mock('@/services/websocket/subscriptions', () => ({
  subscribe: () => 'id',
  unsubscribe: () => {},
}))
vi.mock('@/views/scheduler/schedulerConstants', () => ({ POWER_ACTION_LABEL_KEY: {} }))
vi.mock('./queueAnalytics', () => ({ observeStart: (_: unknown, run: () => unknown) => run() }))
vi.mock('./timelineApi', () => ({
  setPower: mocks.setPower,
  fetchLive: mocks.fetchLive,
  startTasks: mocks.startTasks,
  cancelWaiting: mocks.cancelWaiting,
}))
vi.mock('./useTimelineData', () => ({ useTimelineData: () => mocks.data }))
const { useTimeline } = await import('./useTimeline')

const iso = (hour: number, minute = 0, second = 0) =>
  new Date(2026, 11, 23, hour, minute, second).toISOString()
const LANES: Lane[] = [{ id: 'main', kind: 'desktop', name: '前台' }]
const script = (id: string, lane = 'main'): TimelineScript => ({
  id,
  name: id,
  type: 'General',
  users: [
    { id: 'u', name: '甲', enabled: true },
    { id: 'v', name: '乙', enabled: true },
  ],
  lane,
  lanes: [lane],
  takesTurns: false,
  estimate: null,
})

let ctx: TimelineContext
let unmount: () => void
const records = shallowRef<RunRecord[]>([])
const reloadRecords = vi.fn(async () => {})
const refresh = vi.fn(async () => {})
const saveCollapsed = vi.fn()

function mount(
  queues: TimelinePlan['queues'],
  scripts = [script('a'), script('b')],
  collapsed = false
) {
  const source = { data: {} as Record<string, unknown> }
  const saved = shallowRef({ plan: { lanes: LANES, queues }, hidden: [], source })
  const addable: Lane[] = [
    { id: 'emu:2', kind: 'emulator', name: '模拟器 2' },
    { id: 'bg:1', kind: 'background', name: '后台' },
  ]
  mocks.data = {
    saved,
    records,
    reloadRecords,
    refresh,
    scripts: computed(() => scripts),
    fileEstimates: shallowRef({}),
    wakeEnabled: shallowRef(false),
    addableLanes: shallowRef(addable),
    collapsed: shallowRef(collapsed),
    saveCollapsed,
    laneOf: (id: string) => addable.find(lane => lane.id === id) ?? { ...addable[1], id },
    apply: vi.fn(async () => ({})),
    reload: vi.fn(async () => {}),
  }
  const view = testView(
    defineComponent(() => {
      ctx = useTimeline()
      return () => null
    })
  )
  view.mount()
  unmount = () => view.app.unmount()
  return { source }
}

interface Node {
  id: string
  status: string
  lane?: string
  start?: string
  end?: string
}
const state = (
  taskId: string,
  nodes: Node[],
  more: Partial<TaskRuntimeState> = {},
  power = 'NoAction',
  scripts = {}
): TaskRuntimeState =>
  ({
    taskId,
    mode: 'AutoProxy',
    trigger: 'timed',
    phase: 'active',
    completedAt: null,
    tree: {
      info: {},
      execution: { after_accomplish: power, after_accomplish_delay: 1, ...scripts },
      scripts: {
        order: nodes.map(({ id }) => ({ uid: `r-${id}` })),
        data: Object.fromEntries(
          nodes.map(({ id, status }) => [`r-${id}`, { info: { script_id: id, status } }])
        ),
      },
    },
    ...more,
  }) as unknown as TaskRuntimeState
/** /live 交回的：在哪一行、几点起止 */
const place = (taskId: string, nodes: Node[], more = {}): TimelineLiveTask => ({
  taskId,
  queueId: 'q',
  acceptedAt: iso(10),
  scriptFile: null,
  places: Object.fromEntries(
    nodes.map(({ id, lane = 'main' }) => [`r-${id}`, { lane, queueItemId: id }])
  ),
  spans: Object.fromEntries(
    nodes.map(({ id, start, end }) => [
      `r-${id}`,
      { startedAt: start ?? null, endedAt: end ?? null },
    ])
  ),
  turns: {},
  ...more,
})
const record = (id: string, more: Partial<RunRecord> = {}): RunRecord => ({
  recordId: `r-${id}`,
  taskId: 't',
  queueId: 'q',
  queueItemId: id,
  scriptId: id,
  scriptName: id,
  scriptFile: null,
  lane: 'main',
  trigger: 'timed',
  users: [],
  acceptedAt: iso(10),
  dueAt: iso(10),
  startedAt: iso(10),
  endedAt: iso(10, 5),
  status: 'done' as RunRecord['status'],
  ...more,
})
async function push(...states: TaskRuntimeState[]) {
  mocks.tasks.value = new Map(states.map(entry => [entry.taskId, entry]))
  await nextTick()
  // 等 /live 读回来
  await vi.advanceTimersByTimeAsync(0)
}
/** 推一次运行状态，/live 跟着是同样的内容 */
async function run(taskId: string, nodes: Node[], more = {}, power = 'NoAction') {
  mocks.fetchLive.mockResolvedValue({ tasks: [place(taskId, nodes, more)], waiting: [] })
  await push(state(taskId, nodes, {}, power))
}
/** 今天画着的：哪一块、什么状态 */
const drawn = () =>
  ctx.runs.value
    .filter(run => run.power === null && (run.start ?? run.due) < 1440)
    .map(run => `${run.itemId} ${run.state}`)

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  vi.stubGlobal(
    'window',
    Object.assign(globalThis, { addEventListener() {}, removeEventListener() {} })
  )
  mocks.tasks = shallowRef(new Map())
  mocks.countdown = shallowRef(null)
  mocks.fetchLive.mockResolvedValue(NO_LIVE)
  records.value = []
})
afterEach(() => {
  unmount()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('刚跑完、记录还没读回来', () => {
  it('记录比完成消息晚到：块一直在，只画一块，后面的计划照旧', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 8))
    mount([
      queue('q', [item('a', 'main', 5), item('b', 'main', 5)], { slots: [slot(10), slot(12)] }),
    ])
    const a = { id: 'a', status: '完成', start: iso(10), end: iso(10, 5) }
    const b = { id: 'b', status: '运行', start: iso(10, 5) }
    await run('t', [a, b], {}, 'Sleep')
    expect(drawn()).toEqual(['a done', 'b running'])

    const done = [a, { ...b, status: '完成', end: iso(10, 8) }]
    await run('t', done, {}, 'Sleep')
    expect(drawn()).toEqual(['a done', 'b done'])
    reloadRecords.mockClear()
    // 任务一结束，/live 就不再交回它
    mocks.fetchLive.mockResolvedValue(NO_LIVE)
    await push(state('t', done, { phase: 'completed', completedAt: Date.now() }, 'Sleep'))
    // 任务结束时再读一次；没读回来的那会儿不当它登记着睡眠
    expect(reloadRecords).toHaveBeenCalled()
    expect(refresh).toHaveBeenCalled()
    expect(drawn()).toEqual(['a done', 'b done', 'a plan', 'b plan'])
    expect(ctx.gaps.value).toEqual([])

    records.value = [record('a'), record('b', { dueAt: iso(10, 5), startedAt: iso(10, 5) })]
    expect(drawn()).toEqual(['a done', 'b done', 'a plan', 'b plan'])
    expect(new Set(ctx.runs.value.map(run => run.key)).size).toBe(ctx.runs.value.length)
  })

  it('后端中途死掉、不会再有记录的，不当成在跑，几秒后就不画了', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 8))
    mount([queue('q', [item('a', 'main', 30)])])
    const node = { id: 'a', status: '运行', start: iso(10) }
    await run('t', [node])
    mocks.fetchLive.mockResolvedValue(NO_LIVE)
    await push(state('t', [node], { phase: 'completed', completedAt: Date.now() }))
    expect(drawn()).toEqual(['a stopped'])
    await vi.advanceTimersByTimeAsync(6000)
    expect(drawn()).toEqual([])
  })

  it('一受理就报错的，同一次不会又当成计划再画一块', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 9, 59, 50))
    mount([queue('q', [item('a', 'main', 30)], { slots: [slot(10)] })])
    await vi.advanceTimersByTimeAsync(12_000)
    const times = { acceptedAt: iso(10, 0, 1), dueAt: iso(10, 0, 1), endedAt: iso(10, 0, 2) }
    records.value = [record('a', { ...times, startedAt: null, status: 'failed' as never })]
    expect(drawn()).toEqual(['a failed'])
  })
})

describe('跨零点', () => {
  it('昨天受理的跑完，昨天那份记录也重读；今天的只读今天的', async () => {
    vi.setSystemTime(new Date(2026, 11, 24, 0, 30))
    mount([queue('q', [item('a', 'main', 60)])])
    const finish = async (taskId: string, acceptedAt: string) => {
      const node = { id: 'a', status: '运行', start: acceptedAt }
      await run(taskId, [node], { acceptedAt })
      reloadRecords.mockClear()
      mocks.fetchLive.mockResolvedValue(NO_LIVE)
      const done = { ...node, status: '完成' }
      await push(state(taskId, [done], { phase: 'completed', completedAt: Date.now() }))
    }
    await finish('t', iso(23, 30))
    expect(reloadRecords).toHaveBeenLastCalledWith(true)
    await finish('t2', new Date(2026, 11, 24, 0, 10).toISOString())
    expect(reloadRecords).toHaveBeenLastCalledWith(false)
  })
})

describe('行', () => {
  it('在跑的、跑过的那几行没排过东西也补上；有东西用着的不给去掉', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([], [script('a', 'emu:2')])
    const removable = () =>
      Object.fromEntries(ctx.lanes.value.map(lane => [lane.id, lane.removable]))
    expect(removable()).toEqual({ main: false })
    // 已经删掉的模拟器，跑过的也不再出来
    records.value = [
      record('a', { recordId: 'old', taskId: 'old', lane: 'emu:gone' }),
      record('a', { lane: 'bg:1' }),
    ]
    expect(removable()).toEqual({ main: false, 'bg:1': false })
    await run('t2', [{ id: 'a', status: '运行', lane: 'emu:2', start: iso(10) }])
    expect(Object.keys(removable())).toEqual(['main', 'emu:2', 'bg:1'])
    // 后台总能再来一条
    expect(ctx.addableLanes.value.map(lane => lane.id)).toEqual(['bg:2'])
  })
})

it('收着的时候拖东西只是临时展开，没放下就还收着；真的展开了才存', async () => {
  mount([], [], true)
  ctx.lifted.value = true
  await nextTick()
  expect(ctx.collapsed.value).toBe(false)
  ctx.lifted.value = false
  await nextTick()
  expect(ctx.collapsed.value).toBe(true)
  expect(saveCollapsed).not.toHaveBeenCalled()

  ctx.lifted.value = true
  ctx.collapsed.value = false
  await nextTick()
  expect([ctx.collapsed.value, ctx.lifted.value]).toEqual([false, false])
  expect(saveCollapsed.mock.calls).toEqual([[false]])
})

describe('加脚本文件', () => {
  it('加进来先不排，只选中它；排上了才多出后台行，再加同一个不另加一份', () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([])
    const lanes = () => ctx.lanes.value.map(lane => lane.id)
    const path = 'D:\\备份.bat'
    ctx.addFile(path)
    ctx.addFile(path)
    const [own, ...rest] = ctx.plan.value.queues
    expect(rest).toEqual([])
    expect(own).toMatchObject({ slots: [], startup: 'Never', loop: null, follow: null })
    expect(ctx.files.value.map(entry => entry.path)).toEqual([path])
    expect(ctx.selection.value.itemId).toBe(own.items[0].id)
    expect([ctx.current.value, ctx.picking.value]).toEqual([null, true])
    expect([ctx.runs.value, lanes()]).toEqual([[], ['main']])

    const edit = { now: ctx.now.value, newId: () => 's' }
    ctx.edit(plan => addSlot(plan, own.id, edit, 0))
    expect(lanes()).toEqual(['main', 'bg:1'])
    expect(ctx.current.value).toMatchObject({ file: path, start: 12 * 60 })
  })

  it('只跑脚本文件的任务，画在它那条队列的那一块上', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 2))
    mount([queue('q', [file('q', 'before')], { slots: [slot(10), slot(12)] })])
    mocks.fetchLive.mockResolvedValue({
      tasks: [place('t', [], { scriptFile: 'before.bat', places: {} })],
      waiting: [],
    })
    await push(state('t', [], {}, 'NoAction', { script_before: 'before.bat' }))
    expect(drawn()).toEqual(['q/before running', 'q/before plan'])
  })

  it('带着托管的那两个脚本，记录读回来以前先照运行状态画', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 8))
    mount([queue('q', [file('q', 'before'), item('a', 'main', 5), file('q', 'after')])])
    const nodes = [{ id: 'a', status: '完成', start: iso(10, 2), end: iso(10, 7) }]
    const scripts = { script_before: 'before.bat', script_after: 'after.bat' }
    const at = place('t', nodes, { turns: { 'r-a': iso(10, 1) } })
    mocks.fetchLive.mockResolvedValue({ tasks: [at], waiting: [] })
    await push(state('t', nodes, {}, 'NoAction', scripts))
    expect(drawn()).toEqual(['q/before done', 'a done', 'q/after running'])
    const over = { phase: 'completed', completedAt: Date.now(), outcome: 'success' } as const
    mocks.fetchLive.mockResolvedValue(NO_LIVE)
    await push(state('t', nodes, over as never, 'NoAction', scripts))
    const all = ['q/before done', 'a done', 'q/after done']
    expect(drawn()).toEqual(all)
    const script = { queueItemId: null, scriptId: null, scriptFile: 'x.bat', lane: 'bg:1' }
    records.value = [
      record('', { ...script, recordId: 't/before', fileRole: 'before' as never }),
      record('a', { dueAt: iso(10, 5), startedAt: iso(10, 5), endedAt: iso(10, 7) }),
      record('', {
        ...script,
        recordId: 't/after',
        fileRole: 'after' as never,
        ...{ dueAt: iso(10, 7), startedAt: iso(10, 7), endedAt: iso(10, 8) },
      }),
    ]
    expect(drawn()).toEqual(all)
  })
})

describe('中间夹着脚本文件的', () => {
  const middle = {
    ...file('f', 'before'),
    split: { own: { id: 'f', name: '' }, next: { id: 'g', name: '' } },
  }
  const chain = (last = 'main') =>
    queue('q', [item('a', 'main', 5), middle, item('b', last, 5)], { slots: [slot(10)] })

  it('一段跑完、下一段还没受理的那一两秒，后面几块不会闪没', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 5))
    mount([chain()])
    const a = { id: 'a', status: '运行', start: iso(10) }
    await run('t', [a])
    const all = ['a running', 'f/before plan', 'b plan']
    expect(drawn()).toEqual(all)
    const [, ...keys] = ctx.runs.value.slice(0, 3).map(({ key }) => key)
    const done = { ...a, status: '完成', end: iso(10, 5) }
    const over = { phase: 'completed', completedAt: Date.now(), outcome: 'success' } as const
    mocks.fetchLive.mockResolvedValue(NO_LIVE)
    await push(state('t', [done], over as never))
    expect(drawn()).toEqual(['a done', ...all.slice(1)])
    expect(ctx.runs.value.slice(1, 3).map(({ key }) => key)).toEqual(keys)

    // 停掉的，后面的不跑
    await push(state('t', [{ ...done, status: '已取消' }], over as never))
    expect(drawn()).toEqual(['a stopped'])
  })

  it('从后面一段开始，发的是那一段的队列', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 9))
    mount([chain()])
    mocks.startTasks.mockResolvedValue('t')
    for (const [id, uid] of [
      ['a', 'q'],
      ['f/before', 'f'],
      ['b', 'g'],
    ]) {
      await ctx.startFrom(id)
      expect(mocks.startTasks).toHaveBeenLastCalledWith({ '0': { uid } })
    }
  })

  it('停前一段，别的行上还没受理的后面几段也不跑，要先说', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 2))
    mount([chain('emu:2')])
    await run('t', [{ id: 'a', status: '运行', start: iso(10) }])
    expect(drawn()).toEqual(['a running', 'f/before plan', 'b plan'])
    expect(ctx.stopsOthers('main')).toBe(true)
  })
})

describe('到了点在排队', () => {
  const setup = async (...rest: TimelineItem[]) => {
    vi.setSystemTime(new Date(2026, 11, 23, 9, 59, 58))
    mount([queue('w', [item('b', 'main', 5), ...rest], { slots: [slot(10)] })])
    const nodes = [{ id: 'a', status: '运行', start: iso(9, 30) }]
    const busy = place('t', nodes, { queueId: null, acceptedAt: iso(9, 30) })
    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting: [] })
    await push(state('t', nodes, { trigger: 'manual' as never }))
    const one = { waitingId: 'w', kind: 'timed', queueId: 'w', picks: [], plannedAt: iso(10) }
    const waiting = [one]
    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting })
    return { nodes, busy }
  }
  const block = () => ctx.runs.value.find(entry => entry.itemId === 'b')

  it('这一次不跑了，别的行上的那几项也不跑，要先说', async () => {
    await setup(item('c', 'emu:2', 5))
    await vi.advanceTimersByTimeAsync(5000)
    expect(drawn()).toEqual(['a running', 'b waiting', 'c plan'])
    expect(ctx.stopsOthers('main')).toBe(true)
  })

  it('到点就去问一声，画成在等、写明等谁', async () => {
    await setup()
    expect(block()).toMatchObject({ state: 'plan', due: 600 })
    await vi.advanceTimersByTimeAsync(4000)
    expect(block()).toMatchObject({
      state: 'waiting',
      taskId: null,
      waitingId: 'w',
      due: 600,
      blockedBy: { scriptId: 'a', lane: 'main' },
    })
    // 不会又当成计划再画一块
    const today = ctx.runs.value.filter(entry => entry.itemId === 'b' && entry.due < 1440)
    expect(today).toHaveLength(1)
  })

  it('看着它等的，开跑以后接着看它', async () => {
    const { nodes, busy } = await setup()
    await vi.advanceTimersByTimeAsync(4000)
    ctx.selectRun(block()!)
    const begun = [{ id: 'b', status: '运行', start: iso(10, 0, 4) }]
    const next = place('t2', begun, { queueId: 'w', acceptedAt: iso(10, 0, 4) })
    mocks.fetchLive.mockResolvedValue({ tasks: [busy, next], waiting: [] })
    vi.setSystemTime(new Date(2026, 11, 23, 10, 2))
    const manual = { trigger: 'manual' as never }
    await push(state('t', nodes, manual), state('t2', begun, { trigger: 'timed' as never }))
    expect(ctx.current.value).toMatchObject({ taskId: 't2', state: 'running' })
  })
})

describe('循环', () => {
  it('刚受理的那次，配置还没读回来也不再推一遍；上一轮没跑完照样到点', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 0, 20))
    // 前台到点会排队，后台才照样攒
    const looped = queue('q', [item('a', 'bg:1', 90)], { loop: loop(60) })
    const { source } = mount([looped])
    source.data.q = { Info: { CycleEnabled: true }, Cycle: { LastRunAt: iso(9) } }
    const nodes = [{ id: 'a', status: '运行', start: iso(10, 0, 1) }]
    const live = place('t', nodes, { acceptedAt: iso(10, 0, 1) })
    mocks.fetchLive.mockResolvedValue({ tasks: [live], waiting: [] })
    await push(state('t', nodes, { trigger: 'cycle' as never }))
    const dues = ctx.runs.value.map(entry => Math.round(entry.due)).slice(0, 3)
    expect(dues).toEqual([600, 660, 720])
  })

  it('后端提前几秒接手去排队的，下次已经推走了也画成在等；同一分钟到点的别的不跟着没了', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 9, 59, 55))
    const looped = queue('q', [item('a', 'main', 5)], { loop: { ...loop(60), next: 10 * 60 + 10 } })
    const { source } = mount([looped, queue('p', [item('b', 'bg:1', 5)], { slots: [slot(10)] })])
    source.data.q = { Info: { CycleEnabled: true }, Cycle: { LastRunAt: iso(9) } }
    const nodes = [{ id: 'z', status: '运行', start: iso(9, 30) }]
    const busy = place('t', nodes, { queueId: null, acceptedAt: iso(9, 30) })
    const one = { waitingId: 'q', kind: 'cycle', queueId: 'q', picks: [], plannedAt: iso(10) }
    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting: [one] })
    await push(state('t', nodes, { trigger: 'manual' as never }))
    const near = ctx.runs.value.filter(entry => entry.due < 630 && entry.scriptId !== 'z')
    expect(near.map(({ itemId, state: now, due }) => [itemId, now, due])).toEqual([
      ['b', 'plan', 600],
      ['a', 'waiting', 600],
    ])
  })
})

it('每日首次今天启动时跑过、正在跑的，重启以后不再推一遍', async () => {
  vi.setSystemTime(new Date(2026, 11, 23, 10, 0, 20))
  const restart = queue('p', [item('b', 'main', 5)], { slots: [slot(20)], power: 'RestartSelf' })
  mount([queue('q', [item('a', 'main', 5)], { startup: 'DailyFirst' }), restart])
  expect(drawn()).toEqual(['b plan', 'a plan'])
  records.value = [record('a', { trigger: 'startup', acceptedAt: iso(9), taskId: 't0' })]
  await nextTick()
  expect(drawn()).toEqual(['a done', 'b plan'])

  records.value = []
  const nodes = [{ id: 'a', status: '运行', start: iso(10, 0, 1) }]
  mocks.fetchLive.mockResolvedValue({ tasks: [place('t', nodes)], waiting: [] })
  await push(state('t', nodes, { trigger: 'startup' as never }))
  expect(drawn()).toEqual(['a running', 'b plan'])
})

it('撤销、重做动了选中的那块才跟过去；只是跟着多等一会儿的不算，画面不动', () => {
  vi.setSystemTime(new Date(2026, 11, 23, 10))
  mount(['a', 'b'].map(id => queue(`q-${id}`, [item(id, 'main', 5)], { slots: [slot(12)] })))
  const select = (id: string) => ctx.selectRun(ctx.runs.value.find(run => run.itemId === id)!)
  select('a')
  ctx.edit(plan => moveSlot(plan, 'q-a', 's12:0', 14 * 60, 0))
  select('b')
  const before = ctx.reveals.value
  ctx.undo()
  ctx.redo()
  // 没得重做了
  ctx.redo()
  expect(ctx.reveals.value).toBe(before)
  select('a')
  ctx.undo()
  expect(ctx.current.value?.start).toBe(12 * 60)
  expect(ctx.reveals.value).toBe(before + 1)
})

describe('开始和停止', () => {
  const start = async (taskId: string | null) => {
    mocks.startTasks.mockResolvedValue(taskId)
    await ctx.start('a', null)
  }

  it('在哪一行跑看托管自己的设置，不另外带；一跑起来就选中它', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([], [script('a', 'bg:1')])
    await start('t')
    expect(mocks.startTasks).toHaveBeenCalledWith({
      '0': { uid: '-', children: { '0': { uid: 'a' } } },
    })
    expect(mocks.accepted).toHaveBeenCalledWith('t', 'AutoProxy')
    expect(ctx.current.value).toBeNull()
    await run('t', [{ id: 'a', status: '运行', lane: 'bg:1', start: iso(11) }])
    expect(ctx.current.value).toMatchObject({ taskId: 't', state: 'running' })
    expect(ctx.launches.value).toBe(1)
  })

  it('还没跑起来就点了别的，不抢', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([queue('q', [item('b', 'main', 5)], { slots: [slot(12)] })])
    await start('t')
    ctx.selectRun(ctx.runs.value[0])
    await run('t', [{ id: 'a', status: '运行', start: iso(11) }])
    expect(ctx.current.value?.itemId).toBe('b')
  })

  it('桌面上有人在跑就排着：选中排着的那块，能单独取消，停一行也一起取消', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([])
    const busy = place('t', [{ id: 'b', status: '运行', start: iso(10, 50) }], { queueId: null })
    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting: [] })
    await push(state('t', [{ id: 'b', status: '运行' }], { trigger: 'manual' as never }))
    const picks = [{ id: 'a', users: [] }]
    const one = { waitingId: 'w1', kind: 'manual', queueId: null, picks, plannedAt: iso(11) }
    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting: [one] })
    await start(null)
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.accepted).not.toHaveBeenCalled()
    expect(ctx.current.value).toMatchObject({
      state: 'waiting',
      waitingId: 'w1',
      scriptId: 'a',
      lane: 'main',
      blockedBy: { scriptId: 'b' },
    })
    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting: [] })
    await ctx.dropWaiting('w1')
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.cancelWaiting).toHaveBeenCalledWith('w1')
    expect(drawn()).toEqual(['b running'])

    mocks.fetchLive.mockResolvedValue({ tasks: [busy], waiting: [{ ...one, waitingId: 'w2' }] })
    await vi.advanceTimersByTimeAsync(1000)
    await start(null)
    await vi.advanceTimersByTimeAsync(0)
    await ctx.stopLane('main')
    expect(mocks.cancelWaiting).toHaveBeenLastCalledWith('w2')
    expect(mocks.stopTask).toHaveBeenCalledWith('t', { source: 'scheduler' })
  })

  it('停一行：还没开跑的也停得下来，登记着的动作先取消', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 8))
    mocks.getPower.mockResolvedValue({ code: 200, signal: 'Sleep' })
    mount([queue('q', [item('a', 'main', 5), item('b', 'main', 5)])])
    await run('t', [
      { id: 'a', status: '完成', start: iso(10), end: iso(10, 5) },
      { id: 'b', status: '等待' },
    ])
    await vi.advanceTimersByTimeAsync(0)
    expect(ctx.powerOnce.value).toBe('Sleep')
    await ctx.stopLane('main')
    expect(mocks.setPower).toHaveBeenCalledWith('NoAction')
    expect(mocks.stopTask).toHaveBeenCalledWith('t', { source: 'scheduler' })
    mocks.getPower.mockResolvedValue({ code: 200, signal: 'NoAction' })
  })

  it('选的账号都停用、删掉了就不跑，不会变成跑全部；还剩几个就跑几个', async () => {
    const off = { id: 'off', name: '乙', enabled: false }
    const one = script('a')
    mount([], [{ ...one, users: [...one.users, off] }])
    mocks.startTasks.mockResolvedValue('t')
    await ctx.start('a', ['off'])
    await ctx.start('a', ['gone'])
    expect(mocks.startTasks).not.toHaveBeenCalled()
    expect(mocks.warning).toHaveBeenCalledTimes(2)
    await ctx.start('a', ['u', 'off', 'gone'])
    const children = { '0': { uid: 'a', children: { '0': { uid: 'u' } } } }
    expect(mocks.startTasks).toHaveBeenCalledExactlyOnceWith({ '0': { uid: '-', children } })
  })

  it('同一个连点两下只跑一次，点别的不挡；跑起来、过了双击的工夫才能再点', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([queue('q', [item('c', 'main', 5)])])
    mocks.startTasks.mockResolvedValue('t')
    void ctx.start('a', null)
    void ctx.start('a', null)
    void ctx.startFrom('c')
    void ctx.startFrom('c')
    void ctx.start('b', ['u'])
    void ctx.start('b', ['v'])
    expect(mocks.startTasks).toHaveBeenCalledTimes(4)
    // 跑起来后勾的账号会清掉，第二下就成了跑全部
    void ctx.start('b', null)
    expect(mocks.startTasks).toHaveBeenCalledTimes(4)
    expect(ctx.isStarting('a', null)).toBe(true)
    await run('t', [{ id: 'a', status: '运行', start: iso(11) }])
    await vi.advanceTimersByTimeAsync(700)
    expect(ctx.isStarting('a', null)).toBe(true)
    await vi.advanceTimersByTimeAsync(200)
    expect(ctx.isStarting('a', null)).toBe(false)
  })

  it('没开成马上能再点；受理了却一直没出现的，几秒后也能再点', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 11))
    mount([])
    mocks.startTasks.mockRejectedValueOnce(new Error('托管正忙'))
    await ctx.start('a', null)
    expect(ctx.isStarting('a', null)).toBe(false)
    await start('t')
    await vi.advanceTimersByTimeAsync(2000)
    expect(ctx.isStarting('a', null)).toBe(true)
    await vi.advanceTimersByTimeAsync(4000)
    expect(ctx.isStarting('a', null)).toBe(false)
  })

  it('停这一行会把别的行也停下，要先说；别的行已经跑完的、下一轮的不算', async () => {
    vi.setSystemTime(new Date(2026, 11, 23, 10, 8))
    const slots = [slot(10), slot(12)]
    mount([queue('q', [item('a', 'emu:2', 5), item('b', 'main', 5)], { slots })])
    const b = { id: 'b', status: '等待' }
    await run('t', [{ id: 'a', status: '运行', lane: 'emu:2', start: iso(10) }, b])
    expect([ctx.stopsOthers('main'), ctx.stopsOthers('emu:2')]).toEqual([true, true])
    await run('t', [
      { id: 'a', status: '完成', lane: 'emu:2', start: iso(10), end: iso(10, 5) },
      { ...b, status: '运行', start: iso(10, 5) },
    ])
    expect(ctx.stopsOthers('main')).toBe(false)
  })
})
