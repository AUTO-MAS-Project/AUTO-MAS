import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { ref } from 'vue'
import { TaskMode, TaskTriggerReason, type TaskItemDocument } from '@/api'

// ==================== 全局桩 ====================

const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }

const getRuntimeTasks = vi.hoisted(() => vi.fn())
const getFinishedTasks = vi.hoisted(() => vi.fn())
vi.mock('@/core/services/realtimeSnapshotApi', () => ({
  realtimeSnapshotApi: { getRuntimeTasks, getFinishedTasks },
}))

const connectionStateRef = ref<'idle' | 'open' | 'reconnecting'>('idle')
vi.mock('@/core/websocket/connection', () => ({
  connectionState: () => connectionStateRef,
  onConnected: () => () => undefined,
}))

// 常驻订阅按消息类型记下处理函数，测试里据此模拟请求期间到达的增量事件
type Handler = (message: { id: string; type: string; data: unknown }) => void
const subscriptionHandlers = vi.hoisted(() => new Map<string, Handler>())
vi.mock('@/core/websocket/subscriptions', () => ({
  subscribe: (filter: { id: string; type: string }, handler: Handler) => {
    subscriptionHandlers.set(`${filter.id}:${filter.type}`, handler)
    return `sub_${filter.id}_${filter.type}`
  },
  unsubscribe: vi.fn(),
}))

const EMPTY_SNAPSHOT = { tasks: [] }
let createdTaskCounter = 0

const pushTaskCreated = (): void => {
  const handler = subscriptionHandlers.get('TaskManager:task.created')
  if (!handler) throw new Error('未注册 task.created 常驻订阅')
  createdTaskCounter++
  handler({
    id: 'TaskManager',
    type: 'task.created',
    data: {
      taskId: `task_${createdTaskCounter}`,
      mode: 'AutoProxy',
      scripts: [{ scriptId: 's1', scriptType: 'MAA' }],
    },
  })
}

const loadRuntimeState = async () => {
  vi.resetModules()
  subscriptionHandlers.clear()
  const mod = await import('./useTaskRuntimeState')
  mod.bootstrapTaskRuntimeState()
  return mod
}

describe('useTaskRuntimeState 快照对账', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    connectionStateRef.value = 'idle'
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => logger },
      setTimeout: (fn: () => void, ms?: number) => setTimeout(fn, ms),
      clearTimeout: (id: number) => clearTimeout(id),
      setInterval: (fn: () => void, ms?: number) => setInterval(fn, ms),
      clearInterval: (id: number) => clearInterval(id),
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it.each(['snapshot', 'websocket'])('新任务树通过 %s 保留重复运行身份', async source => {
    const script = (status: string) => ({
      info: { script_id: 's1', name: 'same script', status },
      users: {
        order: [{ uid: 'user-run', type: 'TaskUserItem' }],
        data: { 'user-run': { info: { user_id: 'user-config', status } } },
      },
    })
    const tree: TaskItemDocument = {
      info: {
        name: '受理时的队列名称',
        mode: TaskMode.AUTO_PROXY,
        status: 'running',
        trigger: TaskTriggerReason.CYCLE,
      },
      current: { log: 'current log' },
      scripts: {
        order: [
          { uid: 'run-1', type: 'TaskScriptItem' },
          { uid: 'run-2', type: 'TaskScriptItem' },
        ],
        data: {
          'run-2': script('运行'),
          'run-1': script('完成'),
        },
      },
    }
    const mod = await loadRuntimeState()
    let taskId: string
    if (source === 'snapshot') {
      taskId = 'restored'
      getRuntimeTasks.mockResolvedValue({
        tasks: [
          {
            taskId,
            mode: 'AutoProxy',
            trigger: TaskTriggerReason.CYCLE,
            logSeq: 7,
            logFirstLine: 9,
            scripts: [{ scriptId: 's1', scriptType: 'MAA' }],
            task: tree,
          },
        ],
      })
      await mod.refreshTaskRuntimeSnapshot()
    } else {
      pushTaskCreated()
      taskId = `task_${createdTaskCounter}`
      subscriptionHandlers.get(`${taskId}:task.info.updated`)!({
        id: taskId,
        type: 'task.info.updated',
        data: tree,
      })
    }
    const states = mod.getTaskRuntimeStates()
    const state = states.find(item => item.taskId === taskId)!
    expect(state.taskName).toBe('受理时的队列名称')
    expect(state.trigger).toBe(TaskTriggerReason.CYCLE)
    expect(state.log).toBe(source === 'snapshot' ? 'current log' : '')
    expect(state.logSeq).toBe(source === 'snapshot' ? 7 : undefined)
    expect(state.logFirstLine).toBe(source === 'snapshot' ? 9 : undefined)
    expect(state.taskInfo.map(item => item.script_id)).toEqual(['run-1', 'run-2'])
    expect(state.taskInfo.map(item => item.config_id)).toEqual(['s1', 's1'])
    subscriptionHandlers.get(`${taskId}:task.completed`)!({
      id: taskId,
      type: 'task.completed',
      data: { task: tree, result: 'failed', outcome: 'error' },
    })
    const completed = mod.getTaskRuntimeState(taskId)!
    expect(completed.phase).toBe('completed')
    expect(completed.log).toBe(state.log)
    expect(completed.logSeq).toBe(state.logSeq)
    expect(completed.taskInfo.map(item => item.script_id)).toEqual(['run-1', 'run-2'])
    mod.disposeTaskRuntimeState()
  })
})

describe('运行日志的唯一归属', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    connectionStateRef.value = 'idle'
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => logger },
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
    })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  const snapshot = (taskId: string, log: string, logSeq: number) => ({
    taskId,
    mode: TaskMode.AUTO_PROXY,
    trigger: TaskTriggerReason.MANUAL,
    task: { info: { mode: TaskMode.AUTO_PROXY, name: 'snapshot name' } },
    log,
    logSeq,
  })
  const pushLog = (taskId: string, log: string, seq: number, append = false) =>
    subscriptionHandlers.get(`${taskId}:task.log.updated`)!({
      id: taskId,
      type: 'task.log.updated',
      data: { log, seq, append, firstLine: 1 },
    })

  it('快照请求途中的新日志不会被旧基线覆盖，也不会触发元数据重试', async () => {
    const mod = await loadRuntimeState()
    pushTaskCreated()
    const id = `task_${createdTaskCounter}`
    const prefetch = { target: 'MaaEnd', method: 'FluxDown', progress: '50%' }
    pushLog(id, 'one\n', 1)
    let resolve = (_value: unknown) => {}
    getRuntimeTasks.mockReturnValue(
      new Promise(accept => {
        resolve = accept
      })
    )
    const refreshing = mod.refreshTaskRuntimeSnapshot()
    pushLog(id, 'two\n', 2, true)
    resolve({
      tasks: [
        {
          ...snapshot(id, 'one\n', 1),
          task: {
            info: { mode: TaskMode.AUTO_PROXY, name: 'snapshot name' },
            current: { prefetch },
          },
        },
      ],
    })
    await refreshing
    expect(mod.getTaskRuntimeState(id)?.taskName).toBe('snapshot name')
    expect(mod.getTaskRuntimeState(id)?.log).toBe('one\ntwo\n')
    expect(getRuntimeTasks).toHaveBeenCalledTimes(1)
    expect(mod.getTaskRuntimeState(id)?.prefetch).toEqual(prefetch)
    const updateInfo = subscriptionHandlers.get(`${id}:task.info.updated`)!
    updateInfo({
      id,
      type: 'task.info.updated',
      data: { current: { prefetch: { ...prefetch, progress: '75%' } } },
    })
    expect(mod.getTaskRuntimeState(id)).toMatchObject({
      prefetch: { progress: '75%' },
      log: 'one\ntwo\n',
      logSeq: 2,
    })
    updateInfo({ id, type: 'task.info.updated', data: { current: { prefetch: null } } })
    expect(mod.getTaskRuntimeState(id)).toMatchObject({
      prefetch: null,
      log: 'one\ntwo\n',
      logSeq: 2,
    })
    updateInfo({ id, type: 'task.info.updated', data: { current: { prefetch } } })
    getRuntimeTasks.mockResolvedValueOnce(EMPTY_SNAPSHOT)
    await mod.refreshTaskRuntimeSnapshot()
    expect(mod.getTaskRuntimeState(id)).toMatchObject({
      phase: 'completed',
      prefetch: null,
      log: 'one\ntwo\n',
      logSeq: 2,
    })
    mod.disposeTaskRuntimeState()

    const recovery = await loadRuntimeState()
    pushTaskCreated()
    const recoveredId = `task_${createdTaskCounter}`
    const requestsBeforeGap = getRuntimeTasks.mock.calls.length
    pushLog(recoveredId, 'one\n', 1)
    let resolveSnapshot: (value: unknown) => void = () => undefined
    getRuntimeTasks.mockReturnValue(
      new Promise(accept => {
        resolveSnapshot = accept
      })
    )
    pushLog(recoveredId, 'lost\n', 3, true)
    pushLog(recoveredId, 'lost too\n', 4, true)
    expect(getRuntimeTasks).toHaveBeenCalledTimes(requestsBeforeGap + 1)
    resolveSnapshot({ tasks: [snapshot(recoveredId, 'recovered\n', 4)] })
    await vi.advanceTimersByTimeAsync(0)
    pushLog(recoveredId, 'tail\n', 5, true)
    expect(recovery.getTaskRuntimeState(recoveredId)?.log).toBe('recovered\ntail\n')
    expect(recovery.getTaskRuntimeState(recoveredId)?.logSeq).toBe(5)

    const requestsBeforeMutations = getRuntimeTasks.mock.calls.length
    getRuntimeTasks.mockImplementation(async () => {
      pushTaskCreated()
      return EMPTY_SNAPSHOT
    })
    await recovery.refreshTaskRuntimeSnapshot()
    expect(getRuntimeTasks).toHaveBeenCalledTimes(requestsBeforeMutations + 1)
    await vi.advanceTimersByTimeAsync(499)
    expect(getRuntimeTasks).toHaveBeenCalledTimes(requestsBeforeMutations + 1)
    await vi.advanceTimersByTimeAsync(1)
    expect(getRuntimeTasks).toHaveBeenCalledTimes(requestsBeforeMutations + 2)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(getRuntimeTasks).toHaveBeenCalledTimes(requestsBeforeMutations + 6)
    expect(recovery.getTaskRuntimeState(recoveredId)?.log).toBe('recovered\ntail\n')
    recovery.disposeTaskRuntimeState()
  })
})

describe('调度台与远程网页补看已结束运行', () => {
  let disposeScheduler: (() => void) | undefined
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    connectionStateRef.value = 'idle'
    vi.stubGlobal('window', {
      electronAPI: { getLogger: () => logger },
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
    })
    vi.doMock('@/core/runtime/environment', () => ({ isRemoteWeb: true }))
  })
  afterEach(() => {
    disposeScheduler?.()
    disposeScheduler = undefined
    vi.doUnmock('@/core/runtime/environment')
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  async function loadScheduler(saved?: unknown) {
    let session = saved ? JSON.stringify(saved) : null
    vi.stubGlobal('sessionStorage', {
      getItem: () => session,
      setItem: (_key: string, value: string) => {
        session = value
      },
    })
    getRuntimeTasks.mockResolvedValue(EMPTY_SNAPSHOT)
    getFinishedTasks.mockResolvedValue(EMPTY_SNAPSHOT)
    const runtime = await loadRuntimeState()
    const { createPinia } = await import('pinia')
    const { useSchedulerStore } = await import('@/modules/scheduler/public/store')
    const scheduler = useSchedulerStore(createPinia())
    scheduler.bootstrap()
    disposeScheduler = () => {
      scheduler.$dispose()
      runtime.disposeTaskRuntimeState()
    }
    return { scheduler, runtime }
  }

  const queueRun = (taskId: string, trigger = TaskTriggerReason.TIMED, targetId = 'queue') => ({
    taskId,
    targetId,
    trigger,
    mode: TaskMode.AUTO_PROXY,
    scripts: [],
    task: { info: { mode: TaskMode.AUTO_PROXY, trigger } },
  })
  const push = (id: string, type: string, data: unknown) =>
    subscriptionHandlers.get(`${id}:${type}`)!({ id, type, data })

  it('定时、循环和启动运行复用同队列的空闲台，上一轮失败和日志不跟到下一轮', async () => {
    const { scheduler, runtime } = await loadScheduler()
    scheduler.tabs[0].selectedTaskId = 'queue'
    push('TaskManager', 'task.created', queueRun('first'))
    const key = scheduler.activeTab
    push('first', 'task.log.updated', { log: '上一轮日志', seq: 1, firstLine: 1 })
    push('first', 'task.completed', { task: {}, result: '失败', outcome: 'error' })
    for (const trigger of [
      TaskTriggerReason.CYCLE,
      TaskTriggerReason.STARTUP,
      TaskTriggerReason.TIMED,
    ]) {
      push('TaskManager', 'task.created', queueRun(trigger, trigger))
      expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, trigger])
      expect(scheduler.activeTab).toBe(key)
      expect(scheduler.panels[1].runtime?.log).toBe('')
      push(trigger, 'task.completed', { task: {}, result: '完成', outcome: 'success' })
    }
    expect(runtime.getTaskRuntimeState('first')?.log).toBe('上一轮日志')
  })

  it('跳过正在启动、正在运行、其他队列和有临时参数的草稿', async () => {
    const { scheduler } = await loadScheduler()
    const starting = scheduler.addTab()
    starting.selectedTaskId = 'queue'
    starting.starting = true
    const draft = scheduler.addTab()
    draft.selectedTaskId = 'queue'
    draft.scope = {
      uid: 'queue',
      kind: 'queue',
      selection: 'all',
      params: { custom: true },
      entries: [],
    }
    push('TaskManager', 'task.created', queueRun('other', TaskTriggerReason.TIMED, 'queue-b'))
    push('other', 'task.completed', { task: {}, outcome: 'success' })
    push('TaskManager', 'task.created', queueRun('running'))
    push('TaskManager', 'task.created', queueRun('next'))
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([
      null,
      null,
      null,
      'other',
      'running',
      'next',
    ])
  })

  it.each(['HTTP', 'WS'])(
    '手动启动时 %s 先到，快捷启动复用旧台，调度台启动仍绑定原台',
    async first => {
      const { scheduler, runtime } = await loadScheduler()
      push('TaskManager', 'task.created', queueRun('previous'))
      const idle = scheduler.tabs[1]
      push('previous', 'task.completed', { task: {}, outcome: 'success' })
      const manual = scheduler.tabs[0]
      manual.selectedTaskId = 'queue'
      const accept = (id: string) => {
        const created = () =>
          push('TaskManager', 'task.created', queueRun(id, TaskTriggerReason.MANUAL))
        if (first === 'WS') created()
        runtime.registerAcceptedTask(id, TaskMode.AUTO_PROXY)
        return () => {
          if (first === 'HTTP') created()
        }
      }
      let finishManual = () => {}
      await scheduler.startOnTab(manual, async () => {
        finishManual = accept('manual')
        return { taskId: 'manual' }
      })
      finishManual()
      expect(scheduler.tabs.map(tab => tab.key)).toEqual(['main', idle.key])
      const finishQuick = accept('quick')
      scheduler.trackStartedTask({
        taskId: 'quick',
        selectedTaskId: 'queue',
        selectedMode: TaskMode.AUTO_PROXY,
      })
      finishQuick()
      expect(scheduler.tabs.map(tab => tab.taskId)).toEqual(['manual', 'quick'])
      expect(scheduler.activeTab).toBe(idle.key)
    }
  )

  it.each(['快捷入口', '调度台'])('%s 回执迟于下一轮结束时，保留新一轮的结果', async source => {
    const { scheduler, runtime } = await loadScheduler()
    push('TaskManager', 'task.created', queueRun('prior'))
    push('prior', 'task.completed', { task: {}, outcome: 'success' })
    const submit = async () => {
      push('TaskManager', 'task.created', queueRun('manual', TaskTriggerReason.MANUAL))
      push('manual', 'task.completed', { task: {}, outcome: 'success' })
      push('TaskManager', 'task.created', queueRun('next'))
      push('next', 'task.completed', { task: {}, outcome: 'error', result: '新一轮失败' })
      runtime.registerAcceptedTask('manual', TaskMode.AUTO_PROXY, 'queue')
      return { taskId: 'manual' }
    }
    if (source === '调度台') await scheduler.startOnTab(scheduler.tabs[1], submit)
    else
      scheduler.trackStartedTask({
        ...(await submit()),
        selectedTaskId: 'queue',
        selectedMode: TaskMode.AUTO_PROXY,
      })
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'next'])
    expect(scheduler.panels[1].runtime?.result).toBe('新一轮失败')
  })

  it('用户新建、改目标和改范围都会保留页签，刷新范围不会接管托管台', async () => {
    const { scheduler, runtime } = await loadScheduler()
    const user = scheduler.addTab()
    scheduler.editDraft(user, 'B')
    scheduler.trackStartedTask({
      taskId: 'A1',
      selectedTaskId: 'A',
      selectedMode: TaskMode.AUTO_PROXY,
    })
    const first = scheduler.tabs[2]
    const run = queueRun('A1', TaskTriggerReason.MANUAL, 'A')
    push('A1', 'task.completed', { task: run.task, result: '失败', outcome: 'error' })
    getFinishedTasks.mockResolvedValue({ tasks: [run] })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(runtime.getTaskRuntimeState('A1')?.targetId).toBe('A')
    scheduler.editDraft(first, 'B')
    const start = (id: string) =>
      push('TaskManager', 'task.created', queueRun(id, TaskTriggerReason.TIMED, 'B'))
    start('B1')
    push('B1', 'task.completed', { task: {}, outcome: 'success' })
    const managed = scheduler.tabs[3]
    const scope = {
      uid: 'B',
      kind: 'queue' as const,
      selection: 'all' as const,
      entries: [],
      params: {},
    }
    managed.scope = scope
    start('B2')
    expect(managed.taskId).toBe('B2')
    push('B2', 'task.completed', { task: {}, outcome: 'success' })
    scheduler.editDraft(managed, 'B', { ...scope, selection: 'none' })
    scheduler.editDraft(managed, 'B', scope)
    start('B3')
    expect(scheduler.tabs.map(tab => [tab.kind, tab.taskId])).toEqual([
      ['main', null],
      ['user', null],
      ['user', 'A1'],
      ['user', 'B2'],
      ['managed', 'B3'],
    ])
    // 切换后立刻刷新，不能依赖 800ms 草稿防抖计时器。
    scheduler.activeTab = user.key
    const { loadWorkspace } = await import('@/modules/scheduler/public/schedulerWorkspace')
    const restored = loadWorkspace()
    expect(restored.activeTab).toBe(user.key)
    expect(restored.tabs.map(tab => tab.kind)).toEqual(['main', 'user', 'user', 'user', 'managed'])
  })

  it('重连补齐只有运行 ID 的结束页签时保留本地结果，后续同目标可复用', async () => {
    const { scheduler, runtime } = await loadScheduler()
    runtime.registerAcceptedTask('unidentified', TaskMode.AUTO_PROXY)
    const key = scheduler.activeTab
    push('unidentified', 'task.completed', { task: {}, outcome: 'error', result: '本地失败' })
    getFinishedTasks.mockResolvedValue({ tasks: [queueRun('unidentified')] })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(scheduler.panels[1].runtime).toMatchObject({ targetId: 'queue', result: '本地失败' })
    push('TaskManager', 'task.created', queueRun('next'))
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'next'])
    expect(scheduler.activeTab).toBe(key)
  })

  it('并发任务各有独立页签，旧任务后结束时保留较新一轮，延迟创建不能重开终态', async () => {
    const { scheduler, runtime } = await loadScheduler()
    for (const id of ['older', 'newer']) push('TaskManager', 'task.created', queueRun(id))
    const key = scheduler.activeTab
    push('newer', 'task.completed', { task: {}, outcome: 'error', result: '新一轮失败' })
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'older', 'newer'])
    scheduler.activeTab = scheduler.tabs[1].key
    push('older', 'task.completed', { task: {}, outcome: 'success' })
    push('TaskManager', 'task.created', queueRun('newer'))
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'newer'])
    expect(scheduler.activeTab).toBe(key)
    expect(runtime.getTaskRuntimeState('newer')?.result).toBe('新一轮失败')
  })

  it('只回收最久未使用的空闲托管台，保留用户台、正在启动和运行的任务', async () => {
    const { scheduler } = await loadScheduler()
    const user = scheduler.addTab()
    for (let i = 0; i < 30; i++)
      push(
        'TaskManager',
        'task.created',
        queueRun('run' + i, TaskTriggerReason.CYCLE, 'target' + i)
      )
    expect(scheduler.tabs).toHaveLength(32)
    for (let i = 0; i < 20; i++) push('run' + i, 'task.completed', { task: {}, outcome: 'success' })
    const reserved = scheduler.tabs[2]
    scheduler.activeTab = scheduler.tabs[3].key
    await expect(
      scheduler.startOnTab(reserved, async () => {
        for (let i = 20; i < 29; i++)
          push('run' + i, 'task.completed', { task: {}, outcome: 'success' })
        expect(scheduler.tabs).toHaveLength(24)
        expect(scheduler.tabs).toContain(reserved)
        throw new Error('未受理')
      })
    ).rejects.toThrow('未受理')
    expect(reserved.starting).toBe(false)
    expect(scheduler.tabs).toHaveLength(23)
    expect(scheduler.tabs).toContain(user)
    expect(scheduler.tabs.map(tab => tab.taskId)).toContain('run1')
    expect(scheduler.tabs.map(tab => tab.taskId)).not.toContain('run2')
    expect(scheduler.tabs.map(tab => tab.taskId)).toContain('run29')
    push('run29', 'task.completed', { task: {}, outcome: 'success' })
    expect(scheduler.tabs).toHaveLength(22)
  })

  it('恢复旧会话时保留不明归属的草稿，并按结束快照收拢重复托管台', async () => {
    const { scheduler, runtime } = await loadScheduler({
      activeTab: 'tab-2',
      tabs: [
        { key: 'main', taskId: null, selectedTaskId: null },
        { key: 'tab-2', taskId: null, selectedTaskId: 'queue', title: '用户台' },
        { key: 'tab-3', taskId: 'prior', selectedTaskId: 'queue', automatic: true },
        { key: 'tab-4', taskId: 'recent', selectedTaskId: 'queue', automatic: true },
      ],
    })
    getFinishedTasks.mockResolvedValue({ tasks: [queueRun('prior'), queueRun('recent')] })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(scheduler.tabs.map(tab => tab.kind)).toEqual(['main', 'user', 'managed'])
    expect(scheduler.activeTab).toBe('tab-2')
    expect(scheduler.tabs[2].taskId).toBe('recent')
    push('TaskManager', 'task.created', queueRun('new'))
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, null, 'new'])
  })

  it('漏收创建消息后，重连补回的旧定时结果不会覆盖更新的手动失败或运行中的任务', async () => {
    const { runtime, scheduler } = await loadScheduler()
    const known = {
      ...queueRun('known', TaskTriggerReason.MANUAL),
      outcome: 'error',
      result: '手动失败',
    }
    // HTTP 已受理，但未收到 task.created，运行快照返回前已收到完成消息。
    scheduler.trackStartedTask({
      taskId: known.taskId,
      selectedTaskId: known.targetId,
      selectedMode: known.mode,
    })
    const key = scheduler.activeTab
    push(known.taskId, 'task.completed', {
      task: known.task,
      outcome: known.outcome,
      result: known.result,
    })
    getFinishedTasks.mockResolvedValue({
      tasks: [{ ...queueRun('older'), outcome: 'success', result: '定时成功' }, known],
    })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'known'])
    expect(scheduler.panels[1].runtime?.result).toBe('手动失败')
    getFinishedTasks.mockResolvedValue({ tasks: [queueRun('missed'), queueRun('latest')] })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'latest'])
    expect(runtime.getTaskRuntimeState('missed')?.phase).toBe('completed')
    getFinishedTasks.mockResolvedValue({ tasks: [queueRun('latest'), queueRun('newer')] })
    getRuntimeTasks.mockResolvedValue({ tasks: [queueRun('active')] })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'active'])
    expect(scheduler.activeTab).toBe(key)
    expect(runtime.getTaskRuntimeState('newer')?.phase).toBe('completed')
  })

  it('调度台只为自动代理建页签，配置和查看会话仍可从运行与结束快照查到', async () => {
    const { scheduler, runtime } = await loadScheduler()
    const snapshot = (taskId: string, mode: TaskMode) => ({
      taskId,
      mode,
      scripts: [{ scriptId: 's1', scriptType: 'MAA' }],
      task: { info: { mode } },
    })
    const edit = snapshot('edit', TaskMode.SCRIPT_CONFIG)
    const view = snapshot('view', TaskMode.SCRIPT_VIEW)
    getRuntimeTasks.mockResolvedValue({ tasks: [edit] })
    getFinishedTasks.mockResolvedValue(EMPTY_SNAPSHOT)
    runtime.registerAcceptedTask(edit.taskId, edit.mode)
    subscriptionHandlers.get('TaskManager:task.created')!({
      id: 'TaskManager',
      type: 'task.created',
      data: view,
    })
    expect(scheduler.tabs).toHaveLength(1)
    expect(scheduler.activeTab).toBe('main')

    const run = { ...snapshot('run', TaskMode.AUTO_PROXY), targetId: 'queue' }
    getRuntimeTasks.mockResolvedValue({ tasks: [edit, run] })
    getFinishedTasks.mockResolvedValue({
      tasks: [
        { ...view, taskId: 'offline-view', log: '预览已结束' },
        { ...run, taskId: 'offline-run', log: '代理已结束' },
      ],
    })
    await runtime.refreshTaskRuntimeSnapshot()
    expect(runtime.getTaskRuntimeState('edit')?.phase).toBe('active')
    expect(runtime.getTaskRuntimeState('offline-view')?.log).toBe('预览已结束')
    expect(runtime.getTaskRuntimeState('offline-run')?.log).toBe('代理已结束')
    expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'run'])
  })

  it('首次快照补回运行结束后才连上时错过的最终日志，再次快照不重复补回', async () => {
    getRuntimeTasks.mockResolvedValue(EMPTY_SNAPSHOT)
    getFinishedTasks.mockResolvedValue({
      tasks: [
        {
          taskId: 'finished-1',
          mode: TaskMode.AUTO_PROXY,
          targetId: 'queue-1',
          trigger: TaskTriggerReason.TIMED,
          task: { info: { mode: TaskMode.AUTO_PROXY, name: '定时队列' } },
          log: '第一行\n最后一行\n',
          logSeq: null,
          result: '全部完成',
          outcome: 'success',
          finishedAt: '2026-12-04 05:30:00',
        },
      ],
    })
    const mod = await loadRuntimeState()
    const events: Parameters<Parameters<typeof mod.onTaskRuntimeEvent>[0]>[0][] = []
    mod.onTaskRuntimeEvent(event => void events.push(event))

    await mod.refreshTaskRuntimeSnapshot()
    const state = mod.getTaskRuntimeState('finished-1')
    expect(state).toMatchObject({ phase: 'completed', outcome: 'success', result: '全部完成' })
    expect(state?.log).toContain('最后一行')
    const first = events.find(event => event.type === 'snapshot')
    expect(first?.type === 'snapshot' && first.restored?.map(item => item.taskId)).toEqual([
      'finished-1',
    ])
    // 补回的运行不作为“完成”事件广播，避免再次弹出完成通知
    expect(events.some(event => event.type === 'completed')).toBe(false)

    events.length = 0
    await mod.refreshTaskRuntimeSnapshot()
    const again = events.find(event => event.type === 'snapshot')
    expect(again?.type === 'snapshot' && again.restored).toEqual([])
  })

  it('重连后补齐断线期间结束的运行，并补回离线时新跑完的运行', async () => {
    const finishedItem = (taskId: string, log: string) => ({
      taskId,
      mode: TaskMode.AUTO_PROXY,
      targetId: 'queue-1',
      trigger: TaskTriggerReason.TIMED,
      task: { info: { mode: TaskMode.AUTO_PROXY, name: '定时队列' } },
      log,
      logSeq: null,
      result: '全部完成',
      outcome: 'success' as const,
      finishedAt: '2026-12-04 05:30:00',
    })
    getRuntimeTasks.mockResolvedValueOnce({
      tasks: [{ ...finishedItem('running-1', '开始\n'), logSeq: 1, stopping: false }],
    })
    getFinishedTasks.mockResolvedValueOnce({ tasks: [] })
    const mod = await loadRuntimeState()
    const events: Parameters<Parameters<typeof mod.onTaskRuntimeEvent>[0]>[0][] = []
    mod.onTaskRuntimeEvent(event => void events.push(event))
    await mod.refreshTaskRuntimeSnapshot()
    expect(mod.getTaskRuntimeState('running-1')?.phase).toBe('active')

    // 手机锁屏期间 running-1 结束，另一次运行 offline-1 从开始到结束都在离线期间
    getRuntimeTasks.mockResolvedValueOnce(EMPTY_SNAPSHOT)
    getFinishedTasks.mockResolvedValueOnce({
      tasks: [
        finishedItem('running-1', '开始\n最后一行\n'),
        finishedItem('offline-1', '离线运行\n'),
      ],
    })
    events.length = 0
    await mod.refreshTaskRuntimeSnapshot()

    expect(mod.getTaskRuntimeState('running-1')).toMatchObject({
      phase: 'completed',
      outcome: 'success',
      result: '全部完成',
    })
    expect(mod.getTaskRuntimeState('running-1')?.log).toContain('最后一行')
    const snapshot = events.find(event => event.type === 'snapshot')
    // 已有标签只补结果，不当作新运行再打开
    expect(snapshot?.type === 'snapshot' && snapshot.restored?.map(item => item.taskId)).toEqual([
      'offline-1',
    ])
    expect(events.some(event => event.type === 'completed')).toBe(false)
  })

  it('两次快照之间结束的运行以已结束快照为准，首次打开也不会卡在运行中', async () => {
    const item = {
      taskId: 'edge-1',
      mode: TaskMode.AUTO_PROXY,
      targetId: 'queue-1',
      trigger: TaskTriggerReason.TIMED,
      task: { info: { mode: TaskMode.AUTO_PROXY, name: '定时队列' } },
      log: '开始\n',
      logSeq: 3,
      stopping: false,
    }
    getRuntimeTasks.mockResolvedValueOnce({ tasks: [item] })
    getFinishedTasks.mockResolvedValueOnce({
      tasks: [
        {
          ...item,
          log: '开始\n结束\n',
          logSeq: null,
          result: '全部完成',
          outcome: 'success',
          finishedAt: '2026-12-04 05:30:00',
        },
      ],
    })
    const mod = await loadRuntimeState()
    const events: Parameters<Parameters<typeof mod.onTaskRuntimeEvent>[0]>[0][] = []
    mod.onTaskRuntimeEvent(event => void events.push(event))
    await mod.refreshTaskRuntimeSnapshot()

    expect(mod.getTaskRuntimeState('edge-1')).toMatchObject({
      phase: 'completed',
      outcome: 'success',
    })
    const snapshot = events.find(event => event.type === 'snapshot')
    expect(snapshot?.type === 'snapshot' && snapshot.activeTaskIds.has('edge-1')).toBe(false)
    expect(snapshot?.type === 'snapshot' && snapshot.restored?.map(i => i.taskId)).toEqual([
      'edge-1',
    ])
  })
})
