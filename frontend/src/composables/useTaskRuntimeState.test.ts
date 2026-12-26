import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { nextTick, ref } from 'vue'
import { TaskMode, TaskTriggerReason, type TaskItemDocument } from '@/api'

// ==================== 全局桩 ====================

const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }

const getRuntimeTasks = vi.hoisted(() => vi.fn())
const getFinishedTasks = vi.hoisted(() => vi.fn())
vi.mock('@/services/realtimeSnapshotApi', () => ({
  realtimeSnapshotApi: { getRuntimeTasks, getFinishedTasks },
}))

const connectionStateRef = ref<'idle' | 'open' | 'reconnecting'>('idle')
vi.mock('@/services/websocket/connection', () => ({
  connectionState: () => connectionStateRef,
  onConnected: () => () => undefined,
}))

// 常驻订阅按消息类型记下处理函数，测试里据此模拟请求期间到达的增量事件
type Handler = (message: { id: string; type: string; data: unknown }) => void
const subscriptionHandlers = vi.hoisted(() => new Map<string, Handler>())
vi.mock('@/services/websocket/subscriptions', () => ({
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

describe('远程网页补看已结束运行', () => {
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
    vi.doMock('@/utils/environment', () => ({ isRemoteWeb: true }))
  })
  afterEach(() => {
    vi.doUnmock('@/utils/environment')
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('页面刷新后无会话持有者的运行中原生编辑和预览必须恢复独立停止入口', async () => {
    const runtime = await loadRuntimeState()
    const { createPinia, setActivePinia } = await import('pinia')
    vi.doMock('@/i18n', () => ({ translate: (key: string) => key }))
    vi.stubGlobal('sessionStorage', { getItem: () => null, setItem: () => {} })
    const { useSchedulerStore } = await import('@/stores/scheduler')
    setActivePinia(createPinia())
    const scheduler = useSchedulerStore()
    const session = (taskId: string, mode: TaskMode) => ({
      taskId,
      mode,
      trigger: TaskTriggerReason.CONFIG_EDITOR,
      scripts: [],
      task: { info: { mode } },
    })
    try {
      scheduler.bootstrap()
      getRuntimeTasks.mockResolvedValue({
        tasks: [
          session('orphan-edit', TaskMode.SCRIPT_CONFIG),
          session('orphan-view', TaskMode.SCRIPT_VIEW),
        ],
      })
      getFinishedTasks.mockResolvedValue({
        tasks: [
          {
            ...session('old-finished', TaskMode.SCRIPT_CONFIG),
            outcome: 'success',
            result: '',
            finishedAt: '2026-12-01 10:00:00',
          },
        ],
      })
      await runtime.refreshTaskRuntimeSnapshot()
      expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'orphan-edit', 'orphan-view'])
      for (const id of ['orphan-edit', 'orphan-view']) {
        const tab = scheduler.tabs.find(tab => tab.taskId === id)!
        expect(scheduler.statusFor(tab)).toBe('运行')
      }
      await runtime.refreshTaskRuntimeSnapshot()
      expect(scheduler.tabs.map(tab => tab.taskId)).toEqual([null, 'orphan-edit', 'orphan-view'])

      // 恢复的实际调度 panel 走原单任务停止操作，而不是停止全部或猜测已结束。
      vi.doMock('@/utils/analytics', () => ({
        beginAnalyticsOperation: () => ({ finish: vi.fn() }),
        analyticsScriptType: () => 'unknown',
        getAnalyticsScriptType: () => 'unknown',
      }))
      vi.doMock('@/composables/useTaskOptions', () => ({
        configSessionRequest: vi.fn(),
        fetchTaskTargets: vi.fn(),
        fetchTaskScope: vi.fn(),
      }))
      vi.doMock('@/services/configUiSync', () => ({ useConfigLoader: () => vi.fn() }))
      vi.doMock('@/composables/useAudioPlayer', () => ({
        useAudioPlayer: () => ({ playSound: vi.fn() }),
      }))
      vi.doMock('@/composables/useConfirm', () => ({ openAlert: vi.fn(), openConfirm: vi.fn() }))
      vi.doMock('ant-design-vue', () => ({ message: { error: vi.fn() } }))
      const { Service } = await import('@/api')
      const { useSchedulerLogic } = await import('@/views/scheduler/useSchedulerLogic')
      const stop = vi.spyOn(Service, 'stopTaskApiDispatchStopPost').mockResolvedValue({ code: 200 })
      getRuntimeTasks.mockResolvedValue({ tasks: [session('orphan-view', TaskMode.SCRIPT_VIEW)] })
      try {
        const logic = useSchedulerLogic()
        await logic.stopTask(scheduler.tabs.find(tab => tab.taskId === 'orphan-edit')!)
        expect(stop).toHaveBeenCalledExactlyOnceWith({ taskId: 'orphan-edit' })
        await vi.advanceTimersByTimeAsync(1500)
        expect(scheduler.statusFor(scheduler.tabs.find(tab => tab.taskId === 'orphan-edit')!)).toBe(
          '结束'
        )
        expect(scheduler.statusFor(scheduler.tabs.find(tab => tab.taskId === 'orphan-view')!)).toBe(
          '运行'
        )
      } finally {
        stop.mockRestore()
      }
    } finally {
      scheduler.$dispose()
      runtime.disposeTaskRuntimeState()
      vi.doUnmock('@/i18n')
      vi.doUnmock('@/utils/analytics')
      vi.doUnmock('@/composables/useTaskOptions')
      vi.doUnmock('@/services/configUiSync')
      vi.doUnmock('@/composables/useAudioPlayer')
      vi.doUnmock('@/composables/useConfirm')
      vi.doUnmock('ant-design-vue')
    }
  })

  it.each([
    ['http', 'main'],
    ['http', 'second'],
    ['ws', 'main'],
    ['ws', 'second'],
  ])(
    'config editor temporary tab keeps the selected tab and storage (%s first, %s selected)',
    async (order, selected) => {
      const runtime = await loadRuntimeState()
      const { createPinia, setActivePinia } = await import('pinia')
      vi.doMock('@/i18n', () => ({ translate: (key: string) => key, te: () => false }))
      vi.doMock('@/utils/analytics', () => ({
        beginAnalyticsOperation: () => ({ finish: vi.fn() }),
        analyticsScriptType: () => 'unknown',
        getAnalyticsScriptType: () => 'unknown',
      }))
      vi.doMock('@/composables/useTaskOptions', () => ({ configSessionRequest: vi.fn() }))
      let stored: string | null = null
      const savedSelections: string[] = []
      vi.stubGlobal('sessionStorage', {
        getItem: () => stored,
        setItem: (_key: string, value: string) => {
          stored = value
          savedSelections.push(JSON.parse(value).activeTab)
        },
      })
      const { configEditorTaskRef } = await import('@/composables/configEditorTaskOwnership')
      const { requestTaskStart } = await import('@/composables/useTaskApi')
      const { useSchedulerStore } = await import('@/stores/scheduler')
      const { Service, CancelablePromise } = await import('@/api')
      setActivePinia(createPinia())
      const scheduler = useSchedulerStore()
      const owner = configEditorTaskRef()
      let accept!: (value: { code: number; taskId: string }) => void
      const start = vi.spyOn(Service, 'addTaskApiDispatchStartPost').mockReturnValue(
        new CancelablePromise(resolve => {
          accept = resolve
        })
      )
      try {
        scheduler.bootstrap()
        const second = scheduler.addTab()
        scheduler.addTab()
        const original = selected === 'main' ? 'main' : second.key
        scheduler.activeTab = original
        await nextTick()
        savedSelections.length = 0
        const ids = () => scheduler.tabs.map(tab => tab.taskId)
        const observe = () => ({
          active: scheduler.activeTab,
          persisted: JSON.parse(stored!).activeTab,
        })
        const create = subscriptionHandlers.get('TaskManager:task.created')!
        const native = {
          taskId: 'native-editor',
          mode: TaskMode.SCRIPT_CONFIG,
          trigger: TaskTriggerReason.CONFIG_EDITOR,
          scripts: [],
        }
        const request = requestTaskStart({
          mode: native.mode,
          fromConfigEditor: true,
          tasks: { 0: { uid: 'script', children: { 0: { uid: 'default' } } } },
        })
        if (order === 'ws') create({ id: 'TaskManager', type: 'task.created', data: native })
        accept({ code: 200, taskId: native.taskId })
        const result = await request
        expect(start).toHaveBeenCalledOnce()
        expect(ids()).toEqual([null, null, null, native.taskId])
        const during = observe()
        owner.value = result.taskId!
        if (order === 'http') create({ id: 'TaskManager', type: 'task.created', data: native })
        await nextTick()
        expect(ids()).toEqual([null, null, null])
        expect({ during, after: observe() }).toEqual({
          during: { active: original, persisted: original },
          after: { active: original, persisted: original },
        })
        expect(savedSelections.length).toBeGreaterThan(0)
        expect([...new Set(savedSelections)]).toEqual([original])
        // If there is no tab left to keep selected, a recovered editor still gets an active stop entry.
        for (const tab of [...scheduler.tabs]) scheduler.removeTab(tab.key)
        create({ id: 'TaskManager', type: 'task.created', data: { ...native, taskId: 'orphan' } })
        expect(scheduler.activeTab).toBe(scheduler.tabs.find(tab => tab.taskId === 'orphan')?.key)
      } finally {
        scheduler.$dispose()
        owner.value = null
        runtime.disposeTaskRuntimeState()
        start.mockRestore()
        vi.doUnmock('@/i18n')
        vi.doUnmock('@/utils/analytics')
        vi.doUnmock('@/composables/useTaskOptions')
      }
    }
  )

  it('仅实际持有的原生会话隐藏临时标签：两种到达顺序、重连及释放', async () => {
    const runtime = await loadRuntimeState()
    const { createPinia, setActivePinia } = await import('pinia')
    vi.doMock('@/i18n', () => ({ translate: (key: string) => key }))
    vi.stubGlobal('sessionStorage', { getItem: () => null, setItem: () => {} })
    const { configEditorTaskRef } = await import('@/composables/configEditorTaskOwnership')
    const { useSchedulerStore } = await import('@/stores/scheduler')
    setActivePinia(createPinia())
    const scheduler = useSchedulerStore()
    const editRef = configEditorTaskRef()
    const previewRef = configEditorTaskRef()
    const earlyRef = configEditorTaskRef()
    const draftRef = configEditorTaskRef()
    const session = (taskId: string, mode: TaskMode, trigger: string) => ({
      taskId,
      mode,
      trigger,
      scripts: [],
      logSeq: 0,
      task: { info: { mode } },
    })
    const ids = () => scheduler.tabs.map(tab => tab.taskId)
    try {
      const edit = session('edit', TaskMode.SCRIPT_CONFIG, 'config_editor')
      const preview = session('preview', TaskMode.SCRIPT_VIEW, 'config_editor')
      const early = session('early', TaskMode.SCRIPT_CONFIG, 'config_editor')
      const draft = session('draft', TaskMode.SCRIPT_CONFIG, 'config_editor')
      const manual = session('manual', TaskMode.SCRIPT_CONFIG, 'manual')
      const scheduled = session('scheduled', TaskMode.AUTO_PROXY, 'timed')
      editRef.value = 'edit'
      getRuntimeTasks.mockResolvedValue({ tasks: [edit] })
      getFinishedTasks.mockResolvedValue(EMPTY_SNAPSHOT)
      await runtime.refreshTaskRuntimeSnapshot()
      scheduler.bootstrap()
      expect(ids()).toEqual([null])
      const created = subscriptionHandlers.get('TaskManager:task.created')!
      // HTTP 受理先到，实际配置 ref 认领后才隐藏该自动页签。
      runtime.registerAcceptedTask('preview', TaskMode.SCRIPT_VIEW, TaskTriggerReason.CONFIG_EDITOR)
      expect(ids()).toEqual([null, 'preview'])
      previewRef.value = 'preview'
      expect(ids()).toEqual([null])
      created({ id: 'TaskManager', type: 'task.created', data: preview })
      // WS 先到，后续实际 UUID 认领仅收走自己的临时页签。
      created({ id: 'TaskManager', type: 'task.created', data: early })
      expect(ids()).toEqual([null, 'early'])
      runtime.registerAcceptedTask('early', TaskMode.SCRIPT_CONFIG, TaskTriggerReason.CONFIG_EDITOR)
      earlyRef.value = 'early'
      expect(ids()).toEqual([null])
      created({ id: 'TaskManager', type: 'task.created', data: manual })
      runtime.registerAcceptedTask('manual', TaskMode.SCRIPT_CONFIG)
      expect(scheduler.activeTab).toBe(scheduler.tabs.find(tab => tab.taskId === 'manual')?.key)
      // 快速结束且已经被用户改选成草稿的自动页签不能被迟到的认领删掉。
      created({ id: 'TaskManager', type: 'task.created', data: draft })
      subscriptionHandlers.get('draft:task.completed')!({
        id: 'draft',
        type: 'task.completed',
        data: { outcome: 'success', result: '', task: {} },
      })
      const draftTab = scheduler.tabs.find(tab => tab.taskId === 'draft')!
      expect(scheduler.statusFor(draftTab)).toBe('结束')
      draftTab.selectedTaskId = 'draft-queue'
      scheduler.activeTab = draftTab.key
      draftRef.value = 'draft'
      expect(ids()).toEqual([null, 'manual', 'draft'])
      expect(scheduler.activeTab).toBe(draftTab.key)
      const old = {
        ...preview,
        taskId: 'finished-offline',
        outcome: 'cancelled',
        result: '',
        finishedAt: '2026-12-01 10:00:00',
      }
      getRuntimeTasks.mockResolvedValue({ tasks: [edit, preview, early, manual, scheduled] })
      getFinishedTasks.mockResolvedValue({ tasks: [old] })
      await runtime.refreshTaskRuntimeSnapshot()
      expect(ids()).toEqual([null, 'manual', 'draft', 'scheduled'])
      expect(scheduler.activeTab).toBe(scheduler.tabs.find(tab => tab.taskId === 'scheduled')?.key)
      expect(runtime.getTaskRuntimeState('finished-offline')?.phase).toBe('completed')

      // 正常关闭：HTTP 已确认，暂未收到完成帧；实际快照不再运行，不补幽灵页。
      getRuntimeTasks.mockClear()
      getRuntimeTasks.mockResolvedValue({ tasks: [edit, early, manual, scheduled] })
      getFinishedTasks.mockResolvedValue({ tasks: [old, { ...old, taskId: 'preview' }] })
      previewRef.value = null
      await vi.advanceTimersByTimeAsync(0)
      expect(getRuntimeTasks).toHaveBeenCalled()
      expect(ids()).toEqual([null, 'manual', 'draft', 'scheduled'])

      // 页面不再持有但服务端仍在运行（如卸载时停止失败），权威快照恢复停止入口。
      getRuntimeTasks.mockClear()
      editRef.value = null
      await vi.advanceTimersByTimeAsync(0)
      expect(getRuntimeTasks).toHaveBeenCalled()
      expect(ids()).toEqual([null, 'manual', 'draft', 'scheduled', 'edit'])
      expect(scheduler.statusFor(scheduler.tabs.find(tab => tab.taskId === 'edit')!)).toBe('运行')
    } finally {
      scheduler.$dispose()
      editRef.value = null
      previewRef.value = null
      earlyRef.value = null
      draftRef.value = null
      runtime.disposeTaskRuntimeState()
      vi.doUnmock('@/i18n')
    }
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
