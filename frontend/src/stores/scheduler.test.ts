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

let store: ReturnType<(typeof import('./scheduler'))['useSchedulerStore']>
let runtime: typeof import('@/composables/useTaskRuntimeState')
let dispatch: (typeof import('@/services/websocket/subscriptions'))['dispatchMessage']
beforeEach(async () => {
  vi.useFakeTimers()
  vi.stubGlobal('window', {
    electronAPI: { getLogger: () => ({ warn: vi.fn() }) },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  })
  vi.stubGlobal('sessionStorage', { getItem: () => null, setItem: vi.fn() })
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
function finish(
  id: string,
  outcome: 'success' | 'error' | 'cancelled' = 'success',
  partial = false
) {
  expect(
    dispatch({
      id,
      type: 'task.completed',
      data: {
        outcome,
        result: outcome,
        task: partial
          ? {
              scripts: {
                order: [{ uid: 'script-run', type: 'TaskScriptItem' }],
                data: { 'script-run': { info: { status: '异常' } } },
              },
            }
          : {},
      },
    })
  ).toBe(true)
}
const runIds = () => store.tabs.map(tab => tab.taskId).filter(Boolean)

it('连续定时运行只保留正在看的上次成功与最新成功，各轮日志不串', async () => {
  start('reading')
  dispatch({ id: 'reading', type: 'task.log.updated', data: { log: 'first log' } })
  finish('reading')
  const reading = store.activeTab
  for (let i = 1; i <= 30; i++) {
    start('run-' + i)
    dispatch({ id: 'run-' + i, type: 'task.log.updated', data: { log: 'log ' + i } })
    finish('run-' + i)
  }
  expect(runIds()).toEqual(['reading', 'run-30'])
  expect(store.activeTab).toBe(reading)
  expect(runtime.getTaskRuntimeState('reading')?.log).toBe('first log')
  expect(runtime.getTaskRuntimeState('run-30')?.log).toBe('log 30')
  await vi.advanceTimersByTimeAsync(6 * 60 * 1000)
  expect(runtime.getTaskRuntimeState('run-29')).toBeUndefined()
  expect(runtime.getTaskRuntimeState('reading')?.log).toBe('first log')

  store.activeTab = 'main'
  start('run-31')
  finish('run-31')
  expect(runIds()).toEqual(['run-31'])
})

it('只收起相同队列的定时成功，不收起待运行、运行中、手工、异常及取消的标签', async () => {
  const manual = store.addTab()
  start('manual', 'queue-a', TaskTriggerReason.MANUAL)
  store.bindRun(manual, 'manual')
  finish('manual')
  start('cycle', 'queue-a', TaskTriggerReason.CYCLE)
  finish('cycle')
  start('missing-id', null)
  finish('missing-id')
  start('other-queue', 'queue-b')
  finish('other-queue')
  start('failed')
  finish('failed', 'error')
  start('partial')
  finish('partial', 'success', true)
  start('cancelled')
  finish('cancelled', 'cancelled')
  start('unknown')
  await runtime.refreshTaskRuntimeSnapshot()
  start('edited')
  finish('edited')
  const edited = store.tabs.find(tab => tab.taskId === 'edited')!
  edited.scope = { uid: 'queue-a', kind: 'queue', selection: 'none', params: {}, entries: [] }
  start('old')
  finish('old')
  start('created')
  start('running')
  dispatch({
    id: 'running',
    type: 'task.info.updated',
    data: { info: { mode: TaskMode.AUTO_PROXY } },
  })
  store.activeTab = 'main'
  start('new')
  finish('new')
  expect(runIds()).toEqual([
    'manual',
    'cycle',
    'missing-id',
    'other-queue',
    'failed',
    'partial',
    'cancelled',
    'unknown',
    'edited',
    'created',
    'running',
    'new',
  ])
})

it('重连补回旧记录时只合并这批成功，不用晚到的快照替换已看到的运行', async () => {
  start('live')
  finish('live')
  store.activeTab = 'main'
  getFinishedTasks.mockResolvedValue({
    tasks: ['old-1', 'old-2', 'live'].map(taskId => ({
      taskId,
      targetId: 'queue-a',
      mode: TaskMode.AUTO_PROXY,
      trigger: TaskTriggerReason.TIMED,
      task: {},
      outcome: 'success',
      log: taskId,
    })),
  })
  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['live', 'old-2'])
  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['live', 'old-2'])
})

it('仍遵守既有的二十个自动结束标签上限', () => {
  const draft = store.addTab()
  for (let i = 1; i <= 25; i++) {
    start('failure-' + i)
    finish('failure-' + i, 'error')
  }
  expect(runIds()).toHaveLength(20)
  expect(runIds()[0]).toBe('failure-6')
  expect(store.tabs.some(tab => tab.key === draft.key)).toBe(true)
})
