import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { createPinia, setActivePinia } from 'pinia'
import { TaskMode, TaskTriggerReason } from '@/api'

const getRuntimeTasks = vi.hoisted(() => vi.fn())
const getFinishedTasks = vi.hoisted(() => vi.fn())
vi.mock('@/services/realtimeSnapshotApi', () => ({
  realtimeSnapshotApi: { getRuntimeTasks, getFinishedTasks },
}))
vi.mock('@/services/websocket/connection', () => ({
  connectionState: () => ({ value: 'idle' }),
  onConnected: () => () => {},
}))
vi.mock('@/utils/environment', () => ({ isRemoteWeb: true }))
vi.mock('@/i18n', () => ({ translate: (key: string) => key }))
vi.mock('ant-design-vue', () => ({ message: { info: vi.fn(), warn: vi.fn(), error: vi.fn() } }))
vi.mock('@/composables/useConfirm', () => ({ openAlert: vi.fn(), openConfirm: vi.fn() }))
vi.mock('@/composables/useTaskApi', () => ({
  TaskStartCancelled: class extends Error {},
  useTaskApi: () => ({}),
}))
vi.mock('@/composables/useAudioPlayer', () => ({ useAudioPlayer: () => ({}) }))
vi.mock('@/composables/useTaskOptions', () => ({
  fetchTaskTargets: async () => [],
  fetchTaskScope: async () => ({
    uid: 'queue-a',
    kind: 'queue',
    selection: 'all',
    params: {},
    entries: [],
  }),
}))
vi.mock('@/services/configUiSync', () => ({
  useConfigLoader: (_key: unknown, load: (read: () => void) => Promise<unknown>) => () =>
    load(() => {}),
}))

let store: ReturnType<(typeof import('./scheduler'))['useSchedulerStore']>
let runtime: typeof import('@/composables/useTaskRuntimeState')
let dispatch: (typeof import('@/services/websocket/subscriptions'))['dispatchMessage']

beforeEach(async () => {
  vi.useFakeTimers()
  vi.stubGlobal('document', { visibilityState: 'visible' })
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
      loadConfig: async () => ({}),
    },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })
  vi.stubGlobal('sessionStorage', { getItem: () => null, setItem: vi.fn() })
  vi.stubGlobal('localStorage', { getItem: () => null })
  getRuntimeTasks.mockResolvedValue({ tasks: [] })
  getFinishedTasks.mockResolvedValue({ tasks: [] })
  setActivePinia(createPinia())
  runtime = await import('@/composables/useTaskRuntimeState')
  dispatch = (await import('@/services/websocket/subscriptions')).dispatchMessage
  store = (await import('./scheduler')).useSchedulerStore()
  store.bootstrap()
  runtime.bootstrapTaskRuntimeState()
})
afterEach(() => {
  store.$dispose()
  runtime.disposeTaskRuntimeState()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function start(id: string, queue: string | null = 'queue-a', trigger = TaskTriggerReason.TIMED) {
  expect(
    dispatch({
      id: 'TaskManager',
      type: 'task.created',
      data: {
        taskId: id,
        targetId: queue,
        taskName: '同名队列',
        mode: TaskMode.AUTO_PROXY,
        trigger,
        scripts: [],
      },
    })
  ).toBe(true)
}
function finish(id: string, outcome: 'success' | 'error' | 'cancelled' = 'success') {
  expect(
    dispatch({
      id,
      type: 'task.completed',
      data: { outcome, result: outcome, task: {} },
    })
  ).toBe(true)
}
const runIds = () => store.tabs.map(tab => tab.taskId).filter(Boolean)

function finishedSnapshot(taskIds: string[]) {
  return {
    tasks: taskIds.map(taskId => ({
      taskId,
      targetId: 'queue-a',
      mode: TaskMode.AUTO_PROXY,
      trigger: TaskTriggerReason.TIMED,
      task: {},
      outcome: 'success',
      log: taskId,
    })),
  }
}

it('同一队列连续 30 次定时成功只保留主台与一个自动标签，日志随最新一轮更新', () => {
  for (let i = 1; i <= 30; i++) {
    start('run-' + i)
    dispatch({ id: 'run-' + i, type: 'task.log.updated', data: { log: 'log ' + i } })
    finish('run-' + i)
  }
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['run-30'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('run-30')
  expect(runtime.getTaskRuntimeState('run-30')?.log).toBe('log 30')
})

it('循环触发同样复用同队列上次的调度台', () => {
  for (let i = 1; i <= 5; i++) {
    start('cycle-' + i, 'queue-a', TaskTriggerReason.CYCLE)
    finish('cycle-' + i)
  }
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['cycle-5'])
})

it('启动时运行与定时运行共用同一套复用规则', () => {
  start('startup-1', 'queue-a', TaskTriggerReason.STARTUP)
  finish('startup-1')
  start('timed-1', 'queue-a', TaskTriggerReason.TIMED)
  finish('timed-1')
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['timed-1'])
})

it('重叠运行中的同队列任务各自占台，不覆盖对方', () => {
  start('running-1')
  start('running-2')
  expect(store.tabs).toHaveLength(3)
  expect(runIds()).toEqual(['running-1', 'running-2'])
  expect(store.statusFor(store.tabs.find(tab => tab.taskId === 'running-1')!)).toBe('运行')
  expect(store.statusFor(store.tabs.find(tab => tab.taskId === 'running-2')!)).toBe('运行')
})

it('失败结束后同队列下一轮复用该失败标签，不重复堆失败台', () => {
  start('failed-1')
  finish('failed-1', 'error')
  expect(store.statusFor(store.tabs.find(tab => tab.taskId === 'failed-1')!)).toBe('异常')
  start('retry-1')
  finish('retry-1')
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['retry-1'])
})

it('主调度台手工选中的同队列不被定时运行占用', () => {
  const main = store.tabs.find(tab => tab.key === 'main')!
  main.selectedTaskId = 'queue-a'
  start('timed-1')
  finish('timed-1')
  expect(store.tabs).toHaveLength(2)
  expect(main.taskId).toBeNull()
  expect(main.selectedTaskId).toBe('queue-a')
  expect(runIds()).toEqual(['timed-1'])
})

it('没有运行记录的手动空白台和用户改过范围的手动台都不参与复用', () => {
  const blank = store.addTab()
  blank.selectedTaskId = 'queue-a'
  start('timed-1')
  finish('timed-1')
  expect(store.tabs).toHaveLength(3)

  const edited = store.addTab()
  edited.selectedTaskId = 'queue-b'
  edited.scope = {
    uid: 'queue-b',
    kind: 'queue',
    selection: 'explicit',
    params: {},
    entries: [],
  }
  start('timed-2', 'queue-b')
  finish('timed-2')
  expect(store.tabs).toHaveLength(5)
  expect(edited.taskId).toBeNull()
})

it('首页快速开始 HTTP 先到：临时标签被收掉，复用旧自动标签', () => {
  start('run-1')
  finish('run-1')
  runtime.registerAcceptedTask('run-2', TaskMode.AUTO_PROXY)
  store.trackStartedTask({
    taskId: 'run-2',
    selectedTaskId: 'queue-a',
    selectedMode: TaskMode.AUTO_PROXY,
    taskLabel: '同名队列',
    modeLabel: '自动代理',
  })
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['run-2'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('run-2')
})

it('首页快速开始 WS 先到：沿用已绑定标签，不新增运行标签', () => {
  start('run-1')
  finish('run-1')
  start('run-2', 'queue-a', TaskTriggerReason.MANUAL)
  store.trackStartedTask({
    taskId: 'run-2',
    selectedTaskId: 'queue-a',
    selectedMode: TaskMode.AUTO_PROXY,
    taskLabel: '同名队列',
    modeLabel: '自动代理',
  })
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['run-2'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('run-2')
})

it('调度台手动点击「开始」时：WS 先到建临时标签，HTTP 返回绑定用户自己的台并收掉临时标签', () => {
  start('run-1')
  finish('run-1')
  const manual = store.addTab()
  manual.selectedTaskId = 'queue-a'
  manual.starting = true
  start('manual-1', 'queue-a', TaskTriggerReason.MANUAL)
  expect(manual.taskId).toBeNull()
  // 手动触发保守新建临时标签，不抢占用户自己的台
  expect(store.tabs).toHaveLength(4)
  store.bindRun(manual, 'manual-1')
  manual.starting = false
  expect(store.tabs).toHaveLength(3)
  expect(runIds()).toEqual(['run-1', 'manual-1'])
  expect(manual.taskId).toBe('manual-1')
})

it('手动触发的运行不复用自动标签，仍按原行为新建', () => {
  start('run-1')
  start('manual-1', 'queue-a', TaskTriggerReason.MANUAL)
  expect(store.tabs).toHaveLength(3)
  expect(runIds()).toEqual(['run-1', 'manual-1'])
})

it('手动启动中的同队列标签不被定时运行复用', () => {
  const manual = store.addTab()
  manual.selectedTaskId = 'queue-a'
  manual.starting = true
  start('run-1')
  expect(manual.taskId).toBeNull()
  expect(store.tabs).toHaveLength(3)
  expect(runIds()).toEqual(['run-1'])
  expect(store.tabs.find(tab => tab.taskId === 'run-1')?.key).not.toBe(manual.key)
})

it('重连快照补回多条同队列成功运行时只保留一个复用标签', async () => {
  getFinishedTasks.mockResolvedValue(finishedSnapshot(['old-1', 'old-2', 'old-3']))
  await runtime.refreshTaskRuntimeSnapshot()
  expect(store.tabs).toHaveLength(2)
  expect(runIds()).toEqual(['old-3'])
  expect(runtime.getTaskRuntimeState('old-3')?.log).toBe('old-3')
})

it('仍遵守既有的二十个自动结束标签上限', () => {
  for (let i = 1; i <= 25; i++) {
    start('failure-' + i, 'queue-' + i)
    finish('failure-' + i, 'error')
  }
  expect(runIds()).toHaveLength(20)
  expect(runIds()[0]).toBe('failure-6')
  expect(store.tabs.some(tab => tab.key === 'main')).toBe(true)
})
