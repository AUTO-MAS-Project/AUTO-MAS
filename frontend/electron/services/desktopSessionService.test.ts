import { afterEach, expect, it, vi } from 'vite-plus/test'
import { DesktopSessionService } from './desktopSessionService'

vi.mock('./logger', () => ({ getLogger: () => ({ info: vi.fn() }) }))
vi.mock('../ipc/initializationHandlers', () => ({
  getLocalApiEndpoint: () => 'http://127.0.0.1:36164',
}))
vi.mock('./desktopSessionControl', () => ({ desktopSessionControlToken: 'test' }))
const { begin } = vi.hoisted(() => ({ begin: vi.fn(() => ({ finish: vi.fn() })) }))
vi.mock('./featureAnalytics', () => ({ beginMainFeature: begin }))
afterEach(() => {
  begin.mockClear()
  vi.unstubAllGlobals()
})

it('does not acknowledge parking while an attach can still make its native preview visible', async () => {
  const attach = Promise.withResolvers<Response>()
  const park = Promise.withResolvers<Response>()
  const fetch = vi.fn((url: string, _opts: RequestInit) =>
    url.endsWith('/attach') ? attach.promise : park.promise
  )
  vi.stubGlobal('fetch', fetch)
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  const starting = service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
  try {
    expect(service.snapshot.sessionId).toBeUndefined()
    await expect(service.parkForPrompt('confirmation')).resolves.toBe(false)
    expect(fetch).toHaveBeenCalledOnce()

    attach.resolve(Response.json({ sessionId: 7, controlMode: 'manual', size: [960, 540] }))
    await starting
    const parked = service.parkForPrompt('confirmation')
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(service.snapshot.windowState).toBe('visible')
    park.resolve(
      Response.json({
        outcome: 'applied',
        attachmentId: JSON.parse(String(fetch.mock.calls[1][1].body)).attachmentId,
      })
    )
    await expect(parked).resolves.toBe(true)
    expect(service.snapshot.windowState).toBe('hidden')
  } finally {
    service.finalizeForApplicationExit()
  }
})

it.each(['split', 'desktop', 'cancel', null, 'abort'] as const)(
  '按托管确认混合队列，预览关闭只分离 %s',
  async choice => {
    const calls: { path: string; body: Record<string, unknown> }[] = []
    vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
      const path = new URL(url).pathname
      const body = JSON.parse(String(options.body))
      calls.push({ path, body })
      if (path.endsWith('/attach'))
        return Response.json({
          sessionId: 7,
          controlMode: 'manual',
          size: [1920, 1080],
        })
      if (path.endsWith('/view'))
        return Response.json({ outcome: 'applied', attachmentId: body.attachmentId })
      const queue = { queueId: 'q', targetKind: 'queue', label: 'Queue', code: '', taskId: '' }
      return Response.json({
        results: [
          body.preview
            ? {
                ...queue,
                planRevision: 'rev-q',
                items: [
                  { itemId: 'one', scriptId: 's', label: 'supported' },
                  { itemId: 'two', scriptId: 'g', label: 'general', reason: 'unsupported_config' },
                  { itemId: 'three', scriptId: 's', label: 'supported' },
                ],
              }
            : { ...queue, taskId: 'accepted' },
        ],
      })
    })
    const accepted = vi.fn()
    const service = new DesktopSessionService(vi.fn(), accepted)
    const keepConnected = choice === 'cancel' || choice === 'abort'
    if (keepConnected) {
      service.snapshot = {
        ...service.snapshot,
        state: 'connected',
        sessionId: 7,
        controlMode: 'manual',
      }
    }
    let confirm!: (value: 'split' | 'desktop' | 'cancel' | null) => void
    const confirmTaskDispatch = vi.fn(
      () =>
        new Promise<'split' | 'desktop' | 'cancel' | null>(resolve => {
          confirm = resolve
        })
    )
    const started = service.start({ queueIds: ['q'], resolution: '1080p' }, 42n, [0, 0, 960, 540], {
      confirmTaskDispatch,
    })
    await vi.waitFor(() => expect(confirmTaskDispatch).toHaveBeenCalledOnce())
    expect(calls).toEqual([
      {
        path: '/internal/execution-session/temporary',
        body: { targets: ['q'], preview: true },
      },
    ])
    expect(begin).not.toHaveBeenCalled()
    expect(accepted).not.toHaveBeenCalled()
    if (!keepConnected) await expect(service.parkForPrompt('dispatch')).resolves.toBe(true)
    expect(confirmTaskDispatch).toHaveBeenCalledWith({
      desktop: [
        expect.objectContaining({ label: 'supported' }),
        expect.objectContaining({ label: 'supported' }),
      ],
      main: [expect.objectContaining({ label: 'general' })],
    })
    if (choice === 'abort') service.cancelPreviewStart()
    confirm(choice === 'abort' ? 'split' : choice)
    const result = await started
    expect(service.snapshot.busy).toBe(false)
    if (!choice || choice === 'cancel' || choice === 'abort') {
      expect(result).toEqual({ queues: [] })
      expect(service.snapshot.sessionId).toBe(keepConnected ? 7 : undefined)
      expect(service.snapshot.controlMode).toBe(keepConnected ? 'manual' : undefined)
      expect(calls).toHaveLength(1)
      expect(begin).not.toHaveBeenCalled()
      expect(accepted).not.toHaveBeenCalled()
    } else {
      expect(calls.map(call => call.path.split('/').at(-1))).toEqual([
        'temporary',
        'temporary',
        'attach',
        'temporary',
      ])
      expect(calls[1].body).toEqual({ targets: ['q'], preview: true })
      expect(calls[2].body.owner).toBe('42')
      expect(calls[2].body.expectedRevisions).toEqual({ q: 'rev-q' })
      expect(calls[3].body).toEqual({
        targets: ['q'],
        expectedRevisions: { q: 'rev-q' },
        confirmedMain: choice === 'split' ? [['two', 'g']] : [],
      })
      expect(result.queues[0].taskId).toBe('accepted')
      expect(accepted).toHaveBeenCalledOnce()
    }
    await service.detach()
    const attach = calls.find(row => row.path.endsWith('/attach'))
    if (attach)
      expect(calls.at(-1)?.body).toEqual({
        action: 'detach',
        attachmentId: attach.body.attachmentId,
      })
    else expect(calls.some(row => row.path.endsWith('/view'))).toBe(false)
    expect(calls.some(call => call.path.includes('shutdown'))).toBe(false)
  }
)

it('拖动窗口时只保留最新尺寸，隐藏和恢复前后的尺寸按顺序应用', async () => {
  const entered = Promise.withResolvers<void>()
  const release = Promise.withResolvers<void>()
  const updates: unknown[] = []
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const { attachmentId, action, bounds, state } = JSON.parse(String(init.body))
    if (url.endsWith('/attach'))
      return Response.json({ attachmentId, sessionId: 7, controlMode: 'manual', size: [960, 540] })
    updates.push(bounds ?? state ?? action)
    if (updates.length === 1) {
      entered.resolve()
      await release.promise
    }
    return Response.json({ attachmentId, outcome: 'applied' })
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  try {
    await service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
    service.position([0, 0, 960, 540])
    service.position([0, 0, 961, 540])
    await entered.promise
    for (let width = 962; width <= 1200; width++) service.position([0, 0, width, 540])
    service.changeWindow('hidden')
    service.position([0, 0, 800, 450])
    service.changeWindow('visible')
    release.resolve()
    await service.detach()
    expect(updates).toEqual([
      [0, 0, 961, 540],
      [0, 0, 1200, 540],
      'hidden',
      [0, 0, 800, 450],
      'visible',
      'detach',
    ])
  } finally {
    release.resolve()
    service.finalizeForApplicationExit()
  }
})

it('同步宿主控制方式，并在宿主自动注销后清除预览状态', async () => {
  vi.useFakeTimers()
  const connected = { sessionId: 7, size: [1920, 1080], activeTasks: false }
  const changed = vi.fn()
  const calls: { route: string; body: Record<string, unknown> }[] = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const route = new URL(url).pathname.split('/').at(-1)!
    calls.push({ route, body: JSON.parse(String(options.body)) })
    if (route === 'attach') {
      return Response.json({ ...connected, controlMode: 'manual' })
    }
    if (route === 'control-mode') {
      return Response.json({ ...connected, controlMode: 'mas' })
    }
    if (route === 'status') {
      return Response.json({ sessionId: null, controlMode: null })
    }
    throw new Error(route)
  })
  try {
    const service = new DesktopSessionService(changed, vi.fn())
    await service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
    expect(service.snapshot.controlMode).toBe('manual')
    await expect(service.setControlMode('mas')).resolves.toMatchObject({ controlMode: 'mas' })
    expect(calls[1]).toEqual({ route: 'control-mode', body: { sessionId: 7, mode: 'mas' } })
    expect(service.snapshot.controlMode).toBe('mas')
    await vi.advanceTimersByTimeAsync(1500)
    expect(service.snapshot).toMatchObject({ state: 'idle', sessionId: undefined })
    expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ state: 'idle' }))
    await vi.advanceTimersByTimeAsync(3000)
    expect(calls.map(call => call.route)).toEqual(['attach', 'control-mode', 'status'])
  } finally {
    vi.useRealTimers()
  }
})

it.each(['split', 'desktop'] as const)(
  '没有适合分身的项目时 %s 不连接，也不记录连接结果',
  async choice => {
    const calls: Record<string, unknown>[] = []
    const accepted = {
      queueId: 'main',
      targetKind: 'script',
      taskId: 'accepted',
      executionSession: 'main',
      label: 'Main',
      code: '',
    }
    const missing = {
      queueId: 'removed',
      code: 'target_missing',
      taskId: '',
      targetKind: 'unknown',
    }
    vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
      expect(new URL(url).pathname).toMatch(/\/temporary$/)
      const body = JSON.parse(String(options.body))
      calls.push(body)
      return Response.json({
        results: body.preview
          ? [
              {
                ...accepted,
                taskId: '',
                planRevision: 'rev-main',
                items: [
                  {
                    itemId: 'item',
                    scriptId: 'script',
                    label: 'Unsupported',
                    reason: 'unsupported_config',
                  },
                ],
              },
              missing,
            ]
          : [accepted],
      })
    })
    const tasksStarted = vi.fn()
    const service = new DesktopSessionService(vi.fn(), tasksStarted)
    const result = await service.start(
      { queueIds: ['main', 'removed'], resolution: '1080p' },
      42n,
      [0, 0, 960, 540],
      { confirmTaskDispatch: async () => choice }
    )
    expect(service.snapshot).toMatchObject({ state: 'idle', busy: false })
    expect(calls[0]).toEqual({ targets: ['main', 'removed'], preview: true })
    if (choice === 'split') {
      expect(calls[1]).toEqual({
        targets: ['main'],
        confirmedMain: [['item', 'script']],
        expectedRevisions: { main: 'rev-main' },
        mainOnly: true,
      })
      expect(result.queues).toEqual([accepted, missing])
      expect(tasksStarted).toHaveBeenCalledWith([accepted])
    } else {
      expect(calls).toHaveLength(1)
      expect(result.queues).toEqual([missing])
      expect(tasksStarted).not.toHaveBeenCalled()
    }
    expect(begin).not.toHaveBeenCalledWith('desktop_session_connection_finished')
  }
)

it('取消预览请求时，不弹出迟到的确认框', async () => {
  let complete!: (value: Response) => void
  const fetch = vi.fn(
    () =>
      new Promise<Response>(resolve => {
        complete = resolve
      })
  )
  vi.stubGlobal('fetch', fetch)
  const confirmTaskDispatch = vi.fn()
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  const started = service.start({ queueIds: ['q'], resolution: '1080p' }, 42n, [0, 0, 960, 540], {
    confirmTaskDispatch,
  })
  service.cancelPreviewStart()
  complete(
    Response.json({
      results: [
        { queueId: 'q', items: [{ itemId: 'one', scriptId: 's', reason: 'unsupported_config' }] },
      ],
    })
  )
  await expect(started).resolves.toEqual({ queues: [] })
  expect(fetch).toHaveBeenCalledOnce()
  expect(confirmTaskDispatch).not.toHaveBeenCalled()
  expect(begin).not.toHaveBeenCalled()
})

it('预览窗手动注销只提交展示的会话令牌，目标变更时保留本地状态', async () => {
  const fetch = vi.fn(async (url: string) => {
    const target = new URL(url)
    expect(target.pathname).toBe('/internal/execution-session/shutdown')
    expect(Object.fromEntries(target.searchParams)).toEqual({
      logoff: 'true',
      source: 'window',
      sessionToken: 'original/opaque+token',
    })
    return Response.json({ closed: false, reason: 'session_changed' })
  })
  vi.stubGlobal('fetch', fetch)
  const changed = vi.fn()
  const service = new DesktopSessionService(changed, vi.fn())
  service.snapshot = {
    ...service.snapshot,
    state: 'connected',
    sessionId: 7,
    controlMode: 'manual',
  }

  await expect(
    service.close({ logoff: true, source: 'window', sessionToken: 'original/opaque+token' })
  ).rejects.toThrow('close_failed')
  expect(fetch).toHaveBeenCalledOnce()
  expect(changed).not.toHaveBeenCalled()
  expect(service.snapshot).toMatchObject({
    state: 'connected',
    sessionId: 7,
    controlMode: 'manual',
  })
})

const repairPlan = ['rdp_local_disabled'] as const
const rebootRecord = {
  status: 'pending_reboot',
  recordId: '5b12aeea9de04507a0466f7771b13cf4',
  reason: 'lsm_access_denied',
  changes: [...repairPlan],
  createdAt: '2026-12-15T07:00:00Z',
  canUndo: true,
} as const
const listenerFailure = { code: 'rdp_listener', ok: false, required: true, value: null }
const ready = { ...listenerFailure, ok: true }
const logFolder = 'test-desktop-logs'

function diagnosticsFetch(respond: (body: Record<string, unknown>) => object | Promise<object>) {
  const requests: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    expect(new URL(url).pathname).toBe('/internal/execution-session/diagnostics')
    const body = JSON.parse(String(options.body))
    requests.push(body)
    return Response.json(await respond(body))
  })
  return requests
}

it.each([
  [{}, 'success'],
  [{ code: 'environment_repair_cancelled' }, 'cancelled'],
  [{ code: 'environment_recheck_failed' }, 'failure'],
] as const)('未明确许可保留时传 false，并只记录本次修复 %s', async (result, outcome) => {
  const requests = diagnosticsFetch(body =>
    body.repairs ? result : { checks: [listenerFailure], repairPlan, logFolder }
  )
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  await service.check()
  await expect(service.repair([...repairPlan], 'true')).resolves.toBe('environment_changed')
  expect(requests).toEqual([{}])
  await expect(service.repair([...repairPlan])).resolves.toBe(
    'code' in result ? result.code : undefined
  )
  expect(requests).toEqual([{}, { repairs: repairPlan, allowPreservePendingReboot: false }, {}])
  expect(begin).toHaveBeenCalledExactlyOnceWith('desktop_session_environment_repair_finished')
  const finish = begin.mock.results[0].value.finish
  expect(finish).toHaveBeenCalledExactlyOnceWith({ outcome })
})

it('中断的修复即使实时检测正常也只能撤销，撤销失败后可重试', async () => {
  const record = { ...rebootRecord, status: 'repair_interrupted', reason: 'repair_interrupted' }
  const requests = diagnosticsFetch(body =>
    body.undoRepair
      ? { code: 'environment_undo_failed' }
      : { checks: [ready], repairPlan, logFolder, pendingReboot: record }
  )
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  await service.check()
  await expect(service.repair([...repairPlan], true)).resolves.toBe('environment_changed')
  await expect(
    service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
  ).resolves.toEqual({ code: 'environment_repair_interrupted', queues: [] })
  await expect(service.undoRepair(record.recordId)).resolves.toBe('environment_undo_failed')
  expect(requests).toEqual([{}, { undoRepair: record.recordId }, {}])
  expect(service.snapshot).toMatchObject({
    pendingReboot: record,
    state: 'blocked',
    repairPlan: [],
  })
})

it('保留后重开与重检不重修，重启复查失败与通过按宿主结果更新', async () => {
  let status: 'pending_reboot' | 'reboot_recheck_failed' | undefined
  let rebooted = false
  const requests = diagnosticsFetch(body => {
    if (body.repairs) {
      status = 'pending_reboot'
      return { pendingReboot: rebootRecord }
    }
    return {
      checks: [rebooted ? ready : listenerFailure],
      repairPlan: status || rebooted ? [] : repairPlan,
      logFolder,
      ...(status ? { pendingReboot: { ...rebootRecord, status } } : {}),
    }
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  await service.check()
  await expect(service.repair([...repairPlan], true)).resolves.toBeUndefined()
  expect(requests[1]).toEqual({ repairs: repairPlan, allowPreservePendingReboot: true })
  expect(service.snapshot).toMatchObject({
    pendingReboot: rebootRecord,
    state: 'blocked',
    repairPlan: [],
  })
  expect(begin).toHaveBeenCalledExactlyOnceWith('desktop_session_environment_repair_finished')
  expect(begin.mock.results[0].value.finish).toHaveBeenCalledExactlyOnceWith({ outcome: 'partial' })

  const reopened = new DesktopSessionService(vi.fn(), vi.fn())
  await expect(reopened.check()).resolves.toMatchObject({ pendingReboot: rebootRecord })
  const before = requests.length
  await expect(reopened.repair([...repairPlan], true)).resolves.toBe('environment_changed')
  await expect(
    reopened.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
  ).resolves.toEqual({ code: 'environment_reboot_required', queues: [] })
  expect(requests).toHaveLength(before)

  status = 'reboot_recheck_failed'
  await expect(reopened.check()).resolves.toMatchObject({
    state: 'blocked',
    pendingReboot: { status },
    repairPlan: [],
    checks: [listenerFailure],
  })
  await expect(
    reopened.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
  ).resolves.toEqual({ code: 'environment_reboot_recheck_failed', queues: [] })

  status = undefined
  rebooted = true
  await expect(reopened.check()).resolves.toMatchObject({
    pendingReboot: undefined,
    state: 'idle',
    checks: [ready],
  })
  expect(begin).toHaveBeenCalledOnce()
})

it('仅撤销当前编号，失败保留记录，成功刷新检查，不伪报新的修复结果', async () => {
  let active = true
  let canUndo = false
  let fail = true
  const requests = diagnosticsFetch(body => {
    if ('undoRepair' in body) {
      if (fail) return { code: 'environment_undo_failed', pendingReboot: rebootRecord }
      active = false
      return {}
    }
    return {
      checks: [listenerFailure],
      repairPlan: active ? [] : repairPlan,
      logFolder,
      ...(active ? { pendingReboot: { ...rebootRecord, canUndo } } : {}),
    }
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  await service.check()
  await expect(service.undoRepair(rebootRecord.recordId)).resolves.toBe('environment_changed')
  expect(requests).toEqual([{}])

  canUndo = true
  await service.check()
  await expect(service.undoRepair('stale')).resolves.toBe('environment_changed')
  expect(requests).toEqual([{}, {}])
  await expect(service.undoRepair(rebootRecord.recordId)).resolves.toBe('environment_undo_failed')
  expect(service.snapshot.pendingReboot).toEqual(rebootRecord)
  fail = false
  await expect(service.undoRepair(rebootRecord.recordId)).resolves.toBeUndefined()
  expect(service.snapshot).toMatchObject({ pendingReboot: undefined, repairPlan, busy: false })
  expect(requests).toEqual([
    {},
    {},
    { undoRepair: rebootRecord.recordId },
    {},
    { undoRepair: rebootRecord.recordId },
    {},
  ])
  expect(begin).not.toHaveBeenCalled()
})

it('迟到的修复前检查不能覆盖已经保留的设置', async () => {
  let pending = false
  let complete!: (value: object) => void
  const before = { checks: [listenerFailure], repairPlan, logFolder }
  const requests = diagnosticsFetch(body => {
    if ('repairs' in body) {
      pending = true
      return { pendingReboot: rebootRecord }
    }
    if (pending) return { ...before, pendingReboot: rebootRecord, repairPlan: [] }
    if (complete === undefined && requests.length > 1)
      return new Promise(resolve => (complete = resolve))
    return before
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  await service.check()
  const stale = service.check()
  await service.repair([...repairPlan], true)
  complete(before)
  await expect(stale).resolves.toMatchObject({ pendingReboot: rebootRecord, repairPlan: [] })
})

it('旧记录无法读取时保持阻断和错误提示，不因一般检查通过而误判环境可用', async () => {
  let unavailable = false
  diagnosticsFetch(() => ({
    checks: [ready],
    repairPlan: [],
    logFolder,
    ...(unavailable ? { code: 'environment_restore_failed' } : { pendingReboot: rebootRecord }),
  }))
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  await service.check()
  unavailable = true
  await expect(service.check()).resolves.toMatchObject({
    state: 'blocked',
    code: 'environment_restore_failed',
    pendingReboot: rebootRecord,
  })
})

it('已受理连接、宿主拒绝和应用退出有不同原因；失败收尾后不遗留 busy', async () => {
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  const pending = Promise.withResolvers<Response>()
  const fetch = vi.fn().mockReturnValueOnce(pending.promise)
  vi.stubGlobal('fetch', fetch)
  const start = () => service.start({ queueIds: [], resolution: 'primary' }, 1n, [0, 0, 100, 100])
  const first = start()
  expect((await start()).code).toBe('session_start_pending')
  pending.resolve(Response.json({ code: 'session_mode_unavailable' }))
  expect((await first).code).toBe('session_mode_unavailable')
  expect(service.snapshot.busy).toBe(false)
  fetch.mockResolvedValueOnce(Response.json({ code: 'session_preview_closing' }))
  expect((await start()).code).toBe('session_preview_closing')
  service.finalizeForApplicationExit()
  expect((await start()).code).toBe('session_app_transition')
  expect(fetch).toHaveBeenCalledTimes(2)
})

it.each([
  { code: 'no_runnable_tasks', items: [] },
  {
    code: 'unsupported_target',
    reason: 'plugin_unavailable',
    items: [
      { itemId: 'one', scriptId: 's', label: 'available', reason: null },
      { itemId: 'two', scriptId: 'g', label: 'unavailable', reason: 'plugin_unavailable' },
    ],
  },
])('拒绝整队时不会弹出主桌面授权、连接或派发：$code', async row => {
  const queue = {
    ...row,
    queueId: 'q',
    label: 'Queue',
    targetKind: 'queue',
    taskId: '',
    planRevision: 'rev-q',
  }
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ results: [queue] }))
  vi.stubGlobal('fetch', fetch)
  const tasksStarted = vi.fn()
  const confirmTaskDispatch = vi.fn()
  const service = new DesktopSessionService(vi.fn(), tasksStarted)
  try {
    expect(
      await service.start({ queueIds: ['q'], resolution: '1080p' }, 42n, [0, 0, 960, 540], {
        confirmTaskDispatch,
      })
    ).toEqual({ queues: [queue] })
    expect(confirmTaskDispatch).not.toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(tasksStarted).not.toHaveBeenCalled()
  } finally {
    service.finalizeForApplicationExit()
  }
})

it('无需确认时也携带预览版本，连接前计划过期则不提交', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const action = new URL(url).pathname.split('/').at(-1)!
    calls.push(action)
    if (action === 'attach') {
      expect(JSON.parse(String(options.body)).expectedRevisions).toEqual({ q: 'first' })
      return Response.json({ code: 'temporary_plan_changed' })
    }
    return Response.json({
      results: [
        {
          queueId: 'q',
          code: '',
          taskId: '',
          planRevision: 'first',
          items: [{ itemId: 'a', scriptId: 's', label: 'Script' }],
        },
      ],
    })
  })
  const accepted = vi.fn()
  const service = new DesktopSessionService(vi.fn(), accepted)
  try {
    const result = await service.start(
      { queueIds: ['q'], resolution: '1080p' },
      42n,
      [0, 0, 960, 540]
    )
    expect(result.queues).toEqual([
      expect.objectContaining({ queueId: 'q', code: 'temporary_plan_changed', taskId: '' }),
    ])
    expect(calls).toEqual(['temporary', 'attach'])
    expect(accepted).not.toHaveBeenCalled()
    expect(service.snapshot.state).toBe('idle')
  } finally {
    service.finalizeForApplicationExit()
  }
})

it('确认期间目标变化且将要新建分身时重新检查，不连接、不转派', async () => {
  const queue = {
    queueId: 'q',
    label: 'Queue',
    targetKind: 'queue',
    taskId: '',
    code: '',
    planRevision: 'first',
    items: [
      { itemId: 'a', scriptId: 's', label: 'Script' },
      { itemId: 'b', scriptId: 'other', label: 'Main only', reason: 'unsupported_config' },
    ],
  }
  const calls: { action: string; body: unknown }[] = []
  vi.stubGlobal('fetch', (url: string, options: RequestInit) => {
    calls.push({
      action: new URL(url).pathname.split('/').at(-1)!,
      body: JSON.parse(String(options.body)),
    })
    return Promise.resolve(
      Response.json({
        results: [{ ...queue, planRevision: calls.length === 1 ? 'first' : 'changed' }],
      })
    )
  })
  const tasksStarted = vi.fn()
  const service = new DesktopSessionService(vi.fn(), tasksStarted)
  try {
    const result = await service.start(
      { queueIds: ['q'], resolution: '1080p' },
      42n,
      [0, 0, 960, 540],
      { confirmTaskDispatch: async () => 'split' }
    )
    expect(result.queues).toEqual([
      expect.objectContaining({ queueId: 'q', code: 'temporary_plan_changed', taskId: '' }),
    ])
    expect(calls).toEqual(
      Array(2).fill({ action: 'temporary', body: { targets: ['q'], preview: true } })
    )
    expect(tasksStarted).not.toHaveBeenCalled()
    expect(service.snapshot.state).toBe('idle')
  } finally {
    service.finalizeForApplicationExit()
  }
})

it('preserves attached A when a second attach is rejected before the native host, and requires a matching outcome', async () => {
  const requests: { path: string; body: Record<string, unknown> }[] = []
  let reject = false
  let acknowledge = false
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body))
    const path = new URL(url).pathname
    requests.push({ path, body })
    if (path.endsWith('/attach'))
      return Response.json(
        reject
          ? { code: 'temporary_plan_changed' }
          : {
              sessionId: 7,
              controlMode: 'manual',
              attachmentId: body.attachmentId,
              size: [960, 540],
            }
      )
    return Response.json(acknowledge ? { outcome: 'applied', attachmentId: body.attachmentId } : {})
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  const start = () => service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 960, 540])
  try {
    await start()
    const a = requests[0].body.attachmentId
    reject = true
    await start()
    expect(requests.filter(row => row.path.endsWith('/attach'))).toHaveLength(2)
    await expect(service.detach()).rejects.toThrow('session_unverified')
    acknowledge = true
    await service.detach()
    expect(
      requests.filter(row => row.path.endsWith('/view')).map(row => row.body.attachmentId)
    ).toEqual([a, a])
  } finally {
    service.finalizeForApplicationExit()
  }
})

it('a retiring HWND cannot attach B during the exact detach of A, even after a stale reply', async () => {
  const ids: string[] = []
  const reply = Promise.withResolvers<Response>()
  const entered = Promise.withResolvers<void>()
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const { attachmentId } = JSON.parse(String(init.body))
    if (url.endsWith('/attach')) {
      ids.push(attachmentId)
      return Response.json({ attachmentId, sessionId: 7, controlMode: 'manual', size: [100, 100] })
    }
    expect(url).toMatch(/\/view$/)
    expect(attachmentId).toBe(ids[0])
    entered.resolve()
    return reply.promise
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn())
  const start = () => service.start({ queueIds: [], resolution: '1080p' }, 42n, [0, 0, 100, 100])
  try {
    await start()
    const retiring = service.detachRetiringPreview()
    await entered.promise
    await expect(start()).resolves.toMatchObject({ code: 'preview_unavailable' })
    reply.resolve(Response.json({ outcome: 'stale', attachmentId: ids[0] }))
    await retiring
    await expect(start()).resolves.toMatchObject({ code: 'preview_unavailable' })
    expect(ids).toHaveLength(1)
    service.forgetPreview()
    await start()
    expect(new Set(ids).size).toBe(2)
  } finally {
    service.finalizeForApplicationExit()
  }
})
