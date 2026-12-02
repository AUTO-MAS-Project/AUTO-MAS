import { EventEmitter } from 'node:events'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { PassThrough, Writable } from 'node:stream'
import { afterEach, expect, it, vi } from 'vite-plus/test'
import { validateAnalyticsEvent } from './analyticsPolicy'
import { DesktopSessionService } from './desktopSessionService'

const analytics = vi.hoisted(() => ({ getContext: vi.fn(), recordMainEvent: vi.fn() }))
const host = vi.hoisted(() => ({
  report: vi.fn(),
  command: vi.fn(),
  close: vi.fn(),
  connect: vi.fn(),
  exit: vi.fn(),
}))

vi.mock('../ipc/initializationHandlers', () => ({
  getLocalApiEndpoint: () => 'http://127.0.0.1:36164',
}))
vi.mock('electron', () => ({ session: {} }))
vi.mock('./instanceConfig', () => ({}))
vi.mock('./analyticsService', () => ({ analyticsService: analytics }))
vi.mock('node:child_process', () => ({
  spawn: () => {
    const child = new EventEmitter()
    host.exit.mockImplementation(() => child.emit('exit'))
    const stdout = new PassThrough()
    const stderr = new PassThrough()
    const report = (event: object) => stdout.write(`${JSON.stringify(event)}\n`)
    host.report.mockImplementation(report)
    const stdin = new Writable({
      write(chunk, _encoding, done) {
        const { action, approvedRepairs, logoff } = JSON.parse(String(chunk))
        host.command(action)
        if (action === 'connect') {
          report(host.connect() ?? { event: 'state', state: 'connected', sessionId: 7 })
        }
        if (action === 'check') {
          const ready = host.connect.mock.calls.length > 0
          report({
            event: 'diagnostics',
            checks: [{ code: 'child_enabled', ok: ready, required: true }],
            repairs: ready ? [] : ['child_enabled'],
          })
        }
        if (action === 'repair' && approvedRepairs?.includes('child_enabled')) {
          report({
            event: 'diagnostics',
            checks: [{ code: 'child_enabled', ok: true, required: true }],
          })
          report({ event: 'repair_finished' })
        }
        if (action === 'close') {
          host.close(logoff)
          report({ event: 'state', state: 'idle' })
        }
        done()
      },
      final(done) {
        stdout.end()
        stderr.end()
        done()
      },
    })
    queueMicrotask(() => report({ event: 'ready' }))
    return Object.assign(child, { stdin, stdout, stderr })
  },
}))

afterEach(() => {
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

it('closes a host that is still being prepared by the first check', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-close-during-check-'))
  const runtime = Promise.withResolvers<Response>()
  vi.stubGlobal('fetch', async (url: string) =>
    new URL(url).pathname.endsWith('/describe') ? runtime.promise : Response.json({ updated: true })
  )
  const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn())
  const check = service.check()
  const close = service.close()
  runtime.resolve(Response.json({ python: 'python', root, source: root }))
  try {
    await Promise.all([check, close])
    expect(host.command.mock.calls).toEqual([['close']])
    expect(host.close).toHaveBeenCalledExactlyOnceWith(false)
    expect(service.snapshot.state).toBe('idle')
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
})

it.each(['connected', 'rejected', 'disconnected'] as const)(
  'only announces a published desktop session (%s)',
  async outcome => {
    const root = mkdtempSync(join(tmpdir(), 'mas-desktop-publish-'))
    const publishing = Promise.withResolvers<void>()
    const scope = Promise.withResolvers<Response>()
    vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
      const path = new URL(url).pathname
      if (path.endsWith('/describe')) return Response.json({ python: 'python', root, source: root })
      if (path.endsWith('/stop')) return Response.json({ idle: true })
      if (path.endsWith('/process-scope') && JSON.parse(String(init.body)).sessionId === 7) {
        publishing.resolve()
        return scope.promise
      }
      return Response.json({ updated: true })
    })
    const changed = vi.fn()
    const service = new DesktopSessionService(changed, vi.fn(), vi.fn())
    const start = service.start(
      { queueIds: [], mode: 'proxy', resolution: '1080p' },
      1n,
      [0, 0, 100, 100]
    )
    try {
      await publishing.promise
      expect(changed).not.toHaveBeenCalledWith(expect.objectContaining({ state: 'connected' }))
      if (outcome === 'disconnected') host.report({ event: 'state', state: 'disconnected' })
      scope.resolve(
        Response.json({ updated: true }, { status: outcome === 'rejected' ? 503 : 200 })
      )
      const result = await start
      if (outcome === 'connected') {
        expect(result.code).toBeUndefined()
        expect(service.snapshot).toMatchObject({ state: 'connected', sessionId: 7 })
        expect(changed).toHaveBeenCalledWith(
          expect.objectContaining({ state: 'connected', sessionId: 7 })
        )
      } else {
        expect(result.code).toBe(outcome === 'rejected' ? 'http_503' : 'session_changed')
        expect(changed).not.toHaveBeenCalledWith(expect.objectContaining({ state: 'connected' }))
      }
    } finally {
      scope.resolve(Response.json({ updated: true }))
      await start
      await service.close()
      rmSync(root, { recursive: true, force: true })
    }
  }
)

it('repairs only through the approved repair operation', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-repair-'))
  vi.stubGlobal('fetch', async (url: string) =>
    new URL(url).pathname.endsWith('/describe')
      ? Response.json({ python: 'python', root, source: root })
      : Response.json({ updated: true })
  )
  const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn())
  host.connect.mockReturnValue({ event: 'state', state: 'idle', code: 'environment_blocked' })
  try {
    expect(await service.check()).toMatchObject({ state: 'blocked', repairPlan: ['child_enabled'] })
    expect(
      await service.start(
        { queueIds: [], mode: 'proxy', resolution: '1080p' },
        1n,
        [0, 0, 100, 100]
      )
    ).toMatchObject({ code: 'environment_blocked' })
    expect(await service.repair(['term_service_disabled'])).toBe('environment_changed')
    expect(host.command).not.toHaveBeenCalledWith('repair')
    expect(await service.repair(['child_enabled'])).toBeUndefined()
    expect(service.snapshot).toMatchObject({ state: 'idle', repairPlan: [] })
    expect(host.command.mock.calls.filter(([action]) => action === 'repair')).toEqual([['repair']])
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
})

it('waits for the matching native park reply before showing a prompt', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-prompt-'))
  vi.stubGlobal('fetch', async (url: string) =>
    new URL(url).pathname.endsWith('/describe')
      ? Response.json({ python: 'python', root, source: root })
      : Response.json({ updated: true })
  )
  const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn())
  try {
    await service.check()
    const first = service.parkForPrompt(1)
    const next = service.parkForPrompt(2)
    host.report({ event: 'prompt_parked', promptId: 1 })
    host.report({ event: 'command_error', action: 'park_for_prompt', promptId: 2 })
    await expect(Promise.all([first, next])).resolves.toEqual([true, false])
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
})

it.each([
  { idle: true, hostExited: false },
  { idle: false, hostExited: false },
  { idle: true, hostExited: true },
])(
  'checks and waits for old tasks before reconnecting ($idle, $hostExited)',
  async ({ idle, hostExited }) => {
    const root = mkdtempSync(join(tmpdir(), 'mas-desktop-reconnect-'))
    const queueId = '00000000-0000-4000-8000-000000000001'
    const request = { mode: 'proxy', resolution: '1080p' } as const
    const pendingStop = Promise.withResolvers<Response>()
    const stopRequested = vi.fn()
    vi.stubGlobal('fetch', async (url: string) => {
      switch (new URL(url).pathname) {
        case '/internal/desktop-session/describe':
          return Response.json({ python: 'python', root, source: root })
        case '/internal/desktop-session/process-scope':
          return Response.json({ updated: true })
        case '/internal/desktop-session/queues':
          return Response.json({
            results: [{ queueId, taskId: queueId, targetKind: 'script', label: 'Probe', code: '' }],
          })
        case '/internal/desktop-session/stop':
          stopRequested()
          return stopRequested.mock.calls.length === 1
            ? pendingStop.promise
            : Response.json({ idle: true })
        default:
          throw new Error(`Unexpected request to ${url}`)
      }
    })

    const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn())
    const bounds: [number, number, number, number] = [0, 0, 100, 100]
    try {
      await service.start({ ...request, queueIds: [queueId] }, 1n, bounds)
      expect(service.snapshot.executing).toBe(true)
      if (hostExited) host.exit()
      else host.report({ event: 'state', state: 'disconnected' })
      expect(service.snapshot.state).toBe('disconnected')
      await service.check()
      host.command.mockClear()

      const reconnect = service.start({ ...request, queueIds: [] }, 1n, bounds)
      await vi.waitFor(() => expect(stopRequested).toHaveBeenCalledOnce())
      expect(host.command).not.toHaveBeenCalled()
      pendingStop.resolve(Response.json({ idle }))

      if (idle) {
        expect(await reconnect).toEqual({ queues: [] })
        expect(host.command.mock.calls.slice(0, 2)).toEqual([['close'], ['connect']])
      } else {
        expect(await reconnect).toEqual({ code: 'executor_failed', queues: [] })
        expect(host.command).not.toHaveBeenCalled()
        expect(service.snapshot).toMatchObject({
          state: 'disconnected',
          executing: true,
          sessionId: 7,
        })
      }
    } finally {
      pendingStop.resolve(Response.json({ idle: true }))
      await service.close()
      rmSync(root, { recursive: true, force: true })
    }
  }
)

it('stops tasks admitted by the backend before the first poll when the session disconnects', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-disconnected-stop-'))
  let running = false
  const stopped = vi.fn()
  vi.stubGlobal('fetch', async (url: string) => {
    switch (new URL(url).pathname) {
      case '/internal/desktop-session/describe':
        return Response.json({ python: 'python', root, source: root })
      case '/internal/desktop-session/process-scope':
        return Response.json({ updated: true })
      case '/internal/desktop-session/state':
        return Response.json({ idle: !running, admitted: Number(running) })
      case '/internal/desktop-session/stop':
        if (running) stopped()
        running = false
        return Response.json({ idle: true })
      default:
        throw new Error('Unexpected request')
    }
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn())
  try {
    await service.start({ queueIds: [], mode: 'proxy', resolution: '1080p' }, 1n, [0, 0, 100, 100])
    running = true
    host.report({ event: 'state', state: 'disconnected' })
    await vi.waitFor(() => expect(stopped).toHaveBeenCalledOnce(), { timeout: 2000 })
    expect(running).toBe(false)
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
})

it('dispatches and stops tasks through the same main backend', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-dispatch-'))
  const queueId = '00000000-0000-4000-8000-000000000001'
  const taskId = '00000000-0000-4000-8000-000000000002'
  const requests: string[] = []
  vi.stubGlobal('fetch', async (url: string) => {
    const endpoint = new URL(url)
    expect(endpoint.origin).toBe('http://127.0.0.1:36164')
    requests.push(endpoint.pathname)
    switch (endpoint.pathname) {
      case '/internal/desktop-session/describe':
        return Response.json({ python: 'python', root, source: root })
      case '/internal/desktop-session/process-scope':
        return Response.json({ updated: true })
      case '/internal/desktop-session/queues':
        return Response.json({
          results: [{ queueId, taskId, targetKind: 'script', label: 'Probe', code: '' }],
        })
      case '/internal/desktop-session/stop':
        return Response.json({ idle: true })
      default:
        throw new Error(`Unexpected request to ${url}`)
    }
  })

  const tasksStarted = vi.fn()
  const service = new DesktopSessionService(vi.fn(), vi.fn(), tasksStarted)
  try {
    const result = await service.start(
      { queueIds: [queueId], mode: 'proxy', resolution: '1080p' },
      1n,
      [0, 0, 100, 100]
    )
    expect(result.queues[0]?.taskId).toBe(taskId)
    expect(tasksStarted).toHaveBeenCalledWith(result.queues)
    const dispatchEvents = analytics.recordMainEvent.mock.calls
      .map(([, event]) => event)
      .filter(event => event.name === 'task_start_result')
    expect(dispatchEvents).toEqual([
      {
        name: 'task_start_result',
        props: {
          source: 'desktop_session',
          mode: 'AutoProxy',
          target_kind: 'script',
          outcome: 'accepted',
          duration_bucket: expect.any(String),
        },
      },
    ])
    expect(validateAnalyticsEvent(dispatchEvents[0], false)).toEqual(dispatchEvents[0])
    expect(validateAnalyticsEvent(dispatchEvents[0], true)).toBeNull()
    await service.close({ logoff: true })
    expect(host.close).toHaveBeenCalledExactlyOnceWith(true)
    expect(requests).toContain('/internal/desktop-session/stop')
    expect(requests).not.toContain('/internal/desktop-session/handoff')
    expect(service.snapshot.executing).toBe(false)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

it('preserves the session-changed error when the backend rejects dispatch', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-dispatch-conflict-'))
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/describe')) return Response.json({ python: 'python', root, source: root })
    if (url.endsWith('/queues'))
      return Response.json(
        { code: 'session_changed', status: 'error', message: '桌面分身连接已断开' },
        { status: 409 }
      )
    return Response.json({ updated: true, idle: true })
  })
  const tasksStarted = vi.fn()
  const service = new DesktopSessionService(vi.fn(), vi.fn(), tasksStarted)
  try {
    const result = await service.start(
      { queueIds: ['00000000-0000-4000-8000-000000000001'], mode: 'proxy', resolution: '1080p' },
      1n,
      [0, 0, 100, 100]
    )
    expect(result).toEqual({ code: 'session_changed', queues: [] })
    expect(tasksStarted).not.toHaveBeenCalled()
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
})

it('preserves the backend main-desktop result without prompting or duplicating admission events', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-backend-routing-'))
  const preview = [
    {
      queueId: 'main-queue',
      taskId: '',
      targetKind: 'queue',
      label: 'Main desktop queue',
      code: '',
      executionSession: 'main',
    },
    {
      queueId: 'mixed-queue',
      taskId: '',
      targetKind: 'queue',
      label: 'Mixed desktop queue',
      code: '',
    },
  ]
  const accepted = preview.map(target => ({ ...target, taskId: `task-${target.queueId}` }))
  const submissions: unknown[] = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const endpoint = new URL(url).pathname
    if (endpoint.endsWith('/describe'))
      return Response.json({ python: 'python', root, source: root })
    if (endpoint.endsWith('/queues')) {
      const body = JSON.parse(String(options.body))
      if (body.previewOnly) return Response.json({ results: preview })
      submissions.push(body)
      return Response.json({ results: accepted })
    }
    return Response.json({ updated: true, idle: true })
  })
  const confirmTaskDispatch = vi.fn()
  const tasksStarted = vi.fn()
  const service = new DesktopSessionService(vi.fn(), vi.fn(), tasksStarted)
  try {
    const result = await service.start(
      { queueIds: ['main-queue', 'mixed-queue'], mode: 'proxy', resolution: '1080p' },
      1n,
      [0, 0, 100, 100],
      { confirmTakeover: async () => false, confirmTaskDispatch }
    )
    expect(confirmTaskDispatch).not.toHaveBeenCalled()
    expect(submissions).toEqual([{ queueIds: ['main-queue', 'mixed-queue'] }])
    expect(result.queues).toEqual(accepted)
    expect(tasksStarted).toHaveBeenCalledExactlyOnceWith(accepted)
    const admissions = analytics.recordMainEvent.mock.calls
      .map(([, event]) => event)
      .filter(event => event.name === 'task_start_result')
    expect(admissions).toHaveLength(2)
    for (const event of admissions) {
      expect(event.props).toMatchObject({
        source: 'desktop_session',
        target_kind: 'queue',
        outcome: 'accepted',
      })
      expect(validateAnalyticsEvent(event, false)).toEqual(event)
    }
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
})

it.each([
  { choice: 'split', dispatchedIds: ['desktop', 'emulator'], mainIds: ['emulator'] },
  { choice: 'desktop', dispatchedIds: ['desktop'] },
  { choice: 'cancel', dispatchedIds: [] },
  { choice: null, dispatchedIds: [] },
] as const)(
  'waits for the standalone target session choice ($choice)',
  async ({ choice, dispatchedIds, ...expected }) => {
    const root = mkdtempSync(join(tmpdir(), 'mas-desktop-mixed-'))
    const preview = [
      { queueId: 'desktop', taskId: '', targetKind: 'script', label: 'Desktop task', code: '' },
      {
        queueId: 'emulator',
        taskId: '',
        targetKind: 'script',
        label: 'Emulator task',
        reason: 'admin_required',
        code: 'unsupported_target',
      },
    ]
    const submissions: unknown[] = []
    vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
      const endpoint = new URL(url).pathname
      if (endpoint.endsWith('/describe'))
        return Response.json({ python: 'python', root, source: root })
      if (endpoint.endsWith('/queues')) {
        const body = JSON.parse(String(options.body))
        if (body.previewOnly) return Response.json({ results: preview })
        submissions.push(body)
        return Response.json({
          results: preview
            .filter(target => body.queueIds.includes(target.queueId))
            .map(target => ({ ...target, taskId: `task-${target.queueId}`, code: '' })),
        })
      }
      return Response.json({ updated: true, idle: true })
    })

    const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn())
    try {
      const result = await service.start(
        { queueIds: ['desktop', 'emulator'], mode: 'proxy', resolution: '1080p' },
        1n,
        [0, 0, 100, 100],
        {
          confirmTakeover: async () => false,
          confirmTaskDispatch: async ({ desktop, main }) => {
            expect(submissions).toEqual([])
            expect(desktop.map(target => target.label)).toEqual(['Desktop task'])
            expect(main).toMatchObject([{ label: 'Emulator task', reason: 'admin_required' }])
            return choice
          },
        }
      )
      expect(result.code).toBe(choice === null ? 'prompt_unavailable' : undefined)
      expect(submissions).toEqual(
        dispatchedIds.length
          ? [
              {
                queueIds: dispatchedIds,
                ...('mainIds' in expected ? { mainSessionQueueIds: expected.mainIds } : {}),
              },
            ]
          : []
      )
    } finally {
      await service.close()
      rmSync(root, { recursive: true, force: true })
    }
  }
)

it('checks again before automatically disconnecting after a desktop task finishes', async () => {
  const root = mkdtempSync(join(tmpdir(), 'mas-desktop-idle-close-'))
  let idle = false
  let pending = false
  let admitted = 1
  let unmanagedPrograms = true
  let transientFailure = false
  let checks = 0
  let lostReplyFor: string | undefined
  const released = new Set<string>()
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    switch (new URL(url).pathname) {
      case '/internal/desktop-session/describe':
        return Response.json({ python: 'python', root, source: root })
      case '/internal/desktop-session/process-scope':
        return Response.json({ updated: true })
      case '/internal/desktop-session/state':
        return Response.json({ idle, admitted, pending })
      case '/internal/desktop-session/close-status': {
        const { sessionId, mode, attemptId } = JSON.parse(String(options.body))
        expect(sessionId).toBe(7)
        expect(attemptId).toEqual(expect.any(String))
        if (mode === 'release') {
          released.add(attemptId)
          return Response.json({ activeTasks: false, unmanagedPrograms: null, reserved: false })
        }
        expect(mode).toBe('idle')
        checks++
        if (transientFailure) {
          transientFailure = false
          lostReplyFor = attemptId
          throw new Error('reply lost after reservation')
        }
        if (lostReplyFor) expect(released.has(lostReplyFor)).toBe(true)
        return Response.json({
          activeTasks: !idle,
          unmanagedPrograms,
          reserved: idle && !unmanagedPrograms,
        })
      }
      default:
        throw new Error(`Unexpected request to ${url}`)
    }
  })
  const closeOnIdle = vi.fn(async () => {
    const outcome = await service.close({ logoff: false, onlyIfIdle: true })
    return outcome !== 'unverified'
  })
  const service = new DesktopSessionService(vi.fn(), vi.fn(), vi.fn(), closeOnIdle)
  try {
    await service.start({ queueIds: [], mode: 'proxy', resolution: '1080p' }, 1n, [0, 0, 100, 100])
    await vi.waitFor(() => expect(service.snapshot.executing).toBe(true), { timeout: 2500 })
    expect(closeOnIdle).not.toHaveBeenCalled()

    // A mixed queue can be on the main desktop while later accounts still need the session.
    pending = true
    idle = true
    await vi.waitFor(() => expect(service.snapshot.executing).toBe(false), { timeout: 2500 })
    expect(closeOnIdle).not.toHaveBeenCalled()
    expect(service.snapshot.state).toBe('connected')

    pending = false
    await vi.waitFor(() => expect(checks).toBe(1), { timeout: 2500 })
    expect(host.close).not.toHaveBeenCalled()
    expect(service.snapshot.state).toBe('connected')

    admitted++
    unmanagedPrograms = false
    transientFailure = true
    await vi.waitFor(() => expect(checks).toBe(2), { timeout: 2500 })
    expect(lostReplyFor).toBeDefined()
    expect(released).toContain(lostReplyFor)
    expect(host.close).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(service.snapshot.state).toBe('idle'), { timeout: 5500 })
    expect(checks).toBe(3)
    expect(host.close).toHaveBeenCalledExactlyOnceWith(false)
  } finally {
    await service.close()
    rmSync(root, { recursive: true, force: true })
  }
}, 10000)
