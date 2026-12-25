import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { createPinia, setActivePinia } from 'pinia'
import { PowerSignal, Service, TaskMode, TaskTriggerReason } from '@/api'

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
  fetchTaskTargets: async () => [{ value: 'queue-a', name: 'queue', kind: 'queue' }],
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
let performance: ReturnType<(typeof import('./performance'))['usePerformanceStore']>
let activityListener: ((activity: 'visible' | 'background') => void) | undefined
let documentState: { visibilityState: 'visible' | 'hidden' }
let runtime: typeof import('@/composables/useTaskRuntimeState')
let dispatch: (typeof import('@/services/websocket/subscriptions'))['dispatchMessage']
beforeEach(async () => {
  vi.useFakeTimers()
  activityListener = undefined
  documentState = { visibilityState: 'visible' }
  vi.stubGlobal('document', documentState)
  vi.stubGlobal('window', {
    electronAPI: {
      getLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
      loadConfig: async () => ({}),
      getWindowActivity: async () => 'visible',
      onWindowActivityChange: (listener: (activity: 'visible' | 'background') => void) => {
        activityListener = listener
        return () => {
          activityListener = undefined
        }
      },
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
  performance = (await import('./performance')).usePerformanceStore()
  store.bootstrap()
  runtime.bootstrapTaskRuntimeState()
})
afterEach(() => {
  store.$dispose()
  performance.$dispose()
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
it('没有打开调度台时连续定时成功，切到最新结果且不保留自动旧标签', () => {
  for (let i = 1; i <= 30; i++) {
    start('unattended-' + i)
    dispatch({ id: 'unattended-' + i, type: 'task.log.updated', data: { log: 'log ' + i } })
    finish('unattended-' + i)
  }
  expect(runIds()).toEqual(['unattended-30'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('unattended-30')
  expect(runtime.getTaskRuntimeState('unattended-30')?.log).toBe('log 30')
})

it('无人查看时新定时运行一开始就切过去，即使之后失败', () => {
  start('previous-success')
  finish('previous-success')
  start('new-failure')
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('new-failure')
  finish('new-failure', 'error')
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('new-failure')
  expect(runIds()).toContain('new-failure')
})

it('没有查看调度台时重复重连应只保留并打开服务端最新成功结果', async () => {
  const finished: string[] = []
  for (let i = 1; i <= 23; i++) {
    finished.push('unattended-offline-' + i)
    getFinishedTasks.mockResolvedValue(finishedSnapshot(finished.slice(-10)))
    await runtime.refreshTaskRuntimeSnapshot()
  }
  expect(runIds()).toEqual(['unattended-offline-23'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('unattended-offline-23')
})

it('浏览器页面不可见时不保留自动旧焦点', () => {
  store.viewing = true
  start('browser-visible')
  finish('browser-visible')
  documentState.visibilityState = 'hidden'
  start('browser-hidden')
  finish('browser-hidden')
  expect(runIds()).toEqual(['browser-hidden'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('browser-hidden')
})

it('桌面窗口隐藏但 document 仍可见时切到最新；窗口恢复时保留正在读的结果', async () => {
  await performance.initialize()
  expect(activityListener).toBeTypeOf('function')
  store.viewing = true
  start('native-visible')
  finish('native-visible')
  activityListener!('background')
  start('native-hidden')
  finish('native-hidden')
  expect(runIds()).toEqual(['native-hidden'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('native-hidden')
  activityListener!('visible')
  start('native-restored')
  finish('native-restored')
  expect(runIds()).toEqual(['native-hidden', 'native-restored'])
  expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('native-hidden')
})

it('真实页面 initialize、激活/停用及 cleanup 只在当前查看时保留旧焦点', async () => {
  const power = vi.spyOn(Service, 'getPowerApiDispatchGetPowerPost').mockResolvedValue({
    code: 200,
    signal: PowerSignal.NO_ACTION,
  })
  const logic = (await import('@/views/scheduler/useSchedulerLogic')).useSchedulerLogic()
  try {
    expect(store.viewing).toBe(false)
    await logic.initialize()
    expect(store.viewing).toBe(true)
    start('before-leave')
    finish('before-leave')
    await logic.setSchedulerViewActive(false)
    expect(store.viewing).toBe(false)
    start('after-leave')
    finish('after-leave')
    expect(runIds()).toEqual(['after-leave'])
    expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('after-leave')
    await logic.setSchedulerViewActive(true)
    expect(store.viewing).toBe(true)
    start('after-return')
    finish('after-return')
    expect(runIds()).toEqual(['after-leave', 'after-return'])
    expect(store.tabs.find(tab => tab.key === store.activeTab)?.taskId).toBe('after-leave')
  } finally {
    logic.cleanup()
    power.mockRestore()
  }
  expect(store.viewing).toBe(false)
})

it('连续定时运行只保留正在看的上次成功与最新成功，各轮日志不串', async () => {
  store.viewing = true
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

it('连续重连每次补一条成功，只保留正在看的旧结果和最新结果', async () => {
  store.viewing = true
  const finished: string[] = []
  for (let i = 1; i <= 23; i++) {
    finished.push(`offline-${i}`)
    getFinishedTasks.mockResolvedValue(finishedSnapshot(finished.slice(-10)))
    await runtime.refreshTaskRuntimeSnapshot()
  }
  expect(runIds()).toEqual(['offline-1', 'offline-23'])
  const inspected = store.tabs.find(tab => tab.key === store.activeTab)
  expect(inspected?.taskId).toBe('offline-1')
  expect(runtime.getTaskRuntimeState('offline-1')?.log).toBe('offline-1')
  expect(runtime.getTaskRuntimeState('offline-23')?.log).toBe('offline-23')
})

it('重连补回更早的运行时，不另开已被本地成功结果取代的旧标签', async () => {
  start('live')
  finish('live')
  store.activeTab = 'main'
  getFinishedTasks.mockResolvedValue(finishedSnapshot(['old-1', 'old-2', 'live']))

  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['live'])
  expect(store.activeTab).toBe('main')
  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['live'])
})

it('已有运行不在快照中时无法比较先后，不收起本地已有的标签', async () => {
  start('local')
  finish('local')
  store.activeTab = 'main'
  getFinishedTasks.mockResolvedValue(finishedSnapshot(['offline-1', 'offline-2']))

  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['local', 'offline-2'])
})

it('已打开的运行断线期间成功时，也按服务端顺序收起旧成功', async () => {
  start('prior-success')
  finish('prior-success')
  start('running-when-disconnected')
  store.activeTab = 'main'
  getFinishedTasks.mockResolvedValue(
    finishedSnapshot(['prior-success', 'running-when-disconnected'])
  )

  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['running-when-disconnected'])
  expect(runtime.getTaskRuntimeState('running-when-disconnected')?.log).toBe(
    'running-when-disconnected'
  )
})

it('重连收起旧成功时保留草稿、手工、异常及运行中标签', async () => {
  start('draft')
  finish('draft')
  const draft = store.tabs.find(tab => tab.taskId === 'draft')!
  draft.scope = { uid: 'queue-a', kind: 'queue', selection: 'none', params: {}, entries: [] }
  start('failed')
  finish('failed', 'error')
  start('manual', 'queue-a', TaskTriggerReason.MANUAL)
  finish('manual')
  start('partial')
  finish('partial', 'success', true)
  start('running')
  store.activeTab = 'main'
  getRuntimeTasks.mockResolvedValue({
    tasks: [
      {
        taskId: 'running',
        mode: TaskMode.AUTO_PROXY,
        trigger: TaskTriggerReason.TIMED,
        targetId: 'queue-a',
        task: {},
      },
    ],
  })
  getFinishedTasks.mockResolvedValue(
    finishedSnapshot(['draft', 'failed', 'manual', 'partial', 'old-offline', 'latest'])
  )

  await runtime.refreshTaskRuntimeSnapshot()
  expect(runIds()).toEqual(['draft', 'failed', 'manual', 'partial', 'running', 'latest'])
  expect(runtime.getTaskRuntimeState('running')?.phase).toBe('active')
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
