import { getLocalApiEndpoint } from '../ipc/initializationHandlers'
import { beginMainFeature } from './featureAnalytics'
import { desktopSessionControlToken } from './desktopSessionControl'
import type {
  DesktopQueueResult,
  DesktopSessionCloseRisk,
  DesktopSessionControlMode,
  DesktopSessionStatus,
  DesktopSessionRequest,
  DesktopSessionSnapshot,
  DesktopSessionStartResult,
} from './desktopSessionProtocol'

export type DesktopSessionCloseOutcome = 'closed' | 'blocked' | 'unverified'
type StartPrompts = {
  confirmTaskDispatch: (targets: {
    desktop: DesktopQueueResult[]
    main: DesktopQueueResult[]
  }) => Promise<'split' | 'desktop' | 'cancel' | null>
}
type Candidate = {
  itemId: string
  scriptId: string
  label: string
  reason?: DesktopQueueResult['reason']
}
type Plan = DesktopQueueResult & { items?: Candidate[] }

async function command<T>(action: string, body: object = {}, abort?: AbortSignal): Promise<T> {
  const timeout = AbortSignal.timeout(135000)
  const response = await fetch(getLocalApiEndpoint() + '/internal/execution-session/' + action, {
    method: 'POST',
    signal: abort ? AbortSignal.any([timeout, abort]) : timeout,
    headers: {
      'x-mas-desktop-session': desktopSessionControlToken,
      'content-type': 'application/json',
    },
    body: JSON.stringify(body),
  })
  if (!response.ok) throw new Error('host_unavailable')
  return response.json() as Promise<T>
}

export class DesktopSessionService {
  snapshot: DesktopSessionSnapshot = {
    state: 'idle',
    windowState: 'visible',
    checks: [],
    busy: false,
    executing: false,
  }
  logFolder?: string
  private starting?: Promise<DesktopSessionStartResult>
  private views = Promise.resolve()
  private startAbort?: AbortController
  private statusTimer?: NodeJS.Timeout
  private applicationExiting = false
  private statusRevision = 0
  constructor(
    private readonly changed: (snapshot: DesktopSessionSnapshot) => void,
    private readonly tasksStarted: (tasks: DesktopQueueResult[]) => void
  ) {}

  get active() {
    return this.snapshot.busy || this.snapshot.state === 'connected'
  }
  private patch(patch: Partial<DesktopSessionSnapshot>) {
    if (this.applicationExiting) return
    const sessionId = this.snapshot.sessionId
    this.snapshot = { ...this.snapshot, ...patch }
    if (this.snapshot.sessionId !== sessionId) this.statusRevision++
    this.changed(this.snapshot)
    if (this.snapshot.sessionId) this.watchStatus(this.snapshot.sessionId)
    else if (this.statusTimer) {
      clearTimeout(this.statusTimer)
      this.statusTimer = undefined
    }
  }

  private watchStatus(sessionId: number) {
    if (this.applicationExiting || this.statusTimer) return
    this.statusTimer = setTimeout(async () => {
      if (this.applicationExiting) return
      const revision = this.statusRevision
      try {
        const state = await command<DesktopSessionStatus>('status', {}, AbortSignal.timeout(5000))
        if (this.snapshot.sessionId === sessionId && revision === this.statusRevision) {
          this.acceptStatus(sessionId, state)
        }
      } catch {
        // 暂时不可达不能当作分身已注销。
      } finally {
        this.statusTimer = undefined
        if (this.snapshot.sessionId) this.watchStatus(this.snapshot.sessionId)
      }
    }, 1500)
    this.statusTimer.unref()
  }

  private acceptStatus(sessionId: number, state: DesktopSessionStatus) {
    if (state.sessionId !== sessionId) {
      this.patch({
        state: 'idle',
        sessionId: undefined,
        controlMode: undefined,
        executing: false,
      })
    } else if (
      this.snapshot.controlMode !== state.controlMode ||
      this.snapshot.executing !== state.activeTasks
    ) {
      this.patch({
        controlMode: state.controlMode ?? undefined,
        executing: state.activeTasks,
      })
    }
  }

  async setControlMode(mode: DesktopSessionControlMode) {
    const { sessionId } = this.snapshot
    if (!sessionId || this.snapshot.state !== 'connected') return { code: 'session_closed' }
    try {
      const result = await command<DesktopSessionStatus & { code?: string }>('control-mode', {
        mode,
        sessionId,
      })
      if (!result.code && this.snapshot.sessionId === sessionId) {
        this.acceptStatus(sessionId, result)
      }
      return { code: result.code, controlMode: result.controlMode }
    } finally {
      this.statusRevision++
    }
  }

  async check() {
    try {
      const data = await command<
        Pick<DesktopSessionSnapshot, 'checks' | 'repairPlan'> & { logFolder: string }
      >('diagnostics')
      this.logFolder = data.logFolder
      const blocked = data.checks.some(c => c.required && !c.ok)
      this.patch({
        checks: data.checks,
        repairPlan: data.repairPlan,
        state: blocked ? 'blocked' : this.active ? 'connected' : 'idle',
        code: undefined,
      })
    } catch {
      this.patch({ state: 'blocked', code: 'host_unavailable' })
    }
    return this.snapshot
  }

  async repair(approved: unknown) {
    const plan = this.snapshot.repairPlan
    if (
      this.active ||
      !plan?.length ||
      !Array.isArray(approved) ||
      approved.length !== plan.length ||
      !plan.every(item => approved.includes(item))
    )
      return 'environment_changed'
    const operation = beginMainFeature('desktop_session_environment_repair_finished')
    this.patch({ busy: true })
    try {
      const result = await command<{ code?: string }>('diagnostics', { repairs: plan })
      operation.finish({ outcome: result.code ? 'failure' : 'success' })
      return result.code
    } catch {
      operation.finish({ outcome: 'failure' })
      return 'host_unavailable'
    } finally {
      this.patch({ busy: false })
      await this.check()
    }
  }

  start(
    input: DesktopSessionRequest,
    owner: bigint,
    bounds: [number, number, number, number],
    prompts?: StartPrompts,
    forTask = false
  ): Promise<DesktopSessionStartResult> {
    if (this.applicationExiting || this.starting)
      return Promise.resolve({ code: 'busy', queues: [] })
    this.patch({ busy: true, code: undefined })
    const controller = new AbortController()
    this.startAbort = controller
    this.starting = this.open(input, owner, bounds, controller.signal, forTask, prompts).finally(
      () => {
        this.startAbort = undefined
        this.starting = undefined
        this.patch({ busy: false })
      }
    )
    return this.starting
  }

  private async open(
    input: DesktopSessionRequest,
    owner: bigint,
    bounds: [number, number, number, number],
    signal: AbortSignal,
    forTask: boolean,
    prompts?: StartPrompts
  ): Promise<DesktopSessionStartResult> {
    let operation: ReturnType<
      typeof beginMainFeature<'desktop_session_connection_finished'>
    > | null = null
    let connecting = false
    let attached = false
    try {
      const { queueIds, ...options } = input
      let results: Plan[] = []
      let targets: Plan[] = []
      let confirmedMain: [string, string][] = []
      if (signal.aborted) return { queues: [] }
      if (queueIds.length) {
        // 预览派发只读取配置。确认后才连接，避免闲置计时器在用户选择时开始。
        const plan = await command<{ results: Plan[] }>(
          'temporary',
          {
            targets: queueIds,
            preview: true,
          },
          signal
        )
        results = plan.results
        if (signal.aborted) return { queues: [] }
        const desktop: DesktopQueueResult[] = []
        const main: DesktopQueueResult[] = []
        const approvals: [string, string][] = []
        for (const row of results) {
          for (const item of row.items ?? []) {
            const list = item.reason ? main : desktop
            list.push({
              queueId: row.queueId,
              targetKind: 'script',
              label: item.label,
              reason: item.reason,
              code: item.reason ? 'unsupported_target' : '',
              taskId: '',
            })
            if (item.reason) approvals.push([item.itemId, item.scriptId])
          }
        }
        const choice = main.length
          ? await prompts?.confirmTaskDispatch({ desktop, main })
          : 'desktop'
        if (!choice || choice === 'cancel' || signal.aborted) return { queues: [] }
        targets = results.filter(row => row.items?.some(item => !item.reason || choice === 'split'))
        if (!targets.length) return { queues: results.filter(row => row.code) }
        if (choice === 'split') confirmedMain = approvals
      }

      const mainOnly =
        queueIds.length > 0 && !targets.some(row => row.items?.some(item => !item.reason))
      if (!mainOnly) {
        const previousSession = this.snapshot.sessionId
        connecting = true
        if (!previousSession) operation = beginMainFeature('desktop_session_connection_finished')
        const view = await command<{
          sessionId: number
          size: [number, number]
          controlMode: DesktopSessionControlMode
          code?: string
        }>('attach', { ...options, owner: owner.toString(), bounds, forTask }, signal)
        if (signal.aborted) {
          if (!this.applicationExiting && !view.code && view.sessionId !== previousSession)
            await this.view({ action: 'detach' })
          throw signal.reason
        }
        if (view.code) throw new Error(view.code)
        attached = true
        this.patch({
          state: 'connected',
          sessionId: view.sessionId,
          size: view.size,
          controlMode: view.controlMode,
          windowState: 'visible',
        })
        operation?.finish({ outcome: 'success', reason_kind: 'none' })
      }
      if (!queueIds.length) return { queues: [] }
      if (signal.aborted) return { queues: [] }
      const operations = targets.map(() => beginMainFeature('task_start_result'))
      let queues: DesktopQueueResult[] = []
      try {
        queues = (
          await command<{ results: DesktopQueueResult[] }>(
            'temporary',
            {
              targets: targets.map(row => row.queueId),
              confirmedMain,
              ...(mainOnly ? { mainOnly } : {}),
            },
            signal
          )
        ).results
      } finally {
        targets.forEach((row, i) =>
          operations[i].finish({
            source: 'desktop_session',
            mode: 'AutoProxy',
            target_kind: row.targetKind,
            outcome: queues[i]?.taskId ? 'accepted' : 'failure',
          })
        )
      }
      const accepted = queues.filter(row => row.taskId)
      if (accepted.length && !this.applicationExiting) this.tasksStarted(accepted)
      return { queues: [...queues, ...results.filter(row => row.code)] }
    } catch (error) {
      if (signal.aborted && !connecting) return { queues: [] }
      const code = signal.aborted
        ? 'login_cancelled'
        : error instanceof Error
          ? error.message
          : 'desktop_session_failed'
      if (connecting && !attached) {
        operation?.finish({
          outcome: signal.aborted ? 'cancelled' : 'failure',
          reason_kind: signal.aborted ? 'none' : 'connection',
        })
        if (!this.snapshot.sessionId) this.patch({ state: 'disconnected', code })
      }
      return { code, queues: [] }
    }
  }

  // 只收本地等待；Windows 会话已由后端按控制权处理。
  finalizeForApplicationExit() {
    if (this.applicationExiting) return
    this.applicationExiting = true
    this.cancelPreviewStart()
    if (this.statusTimer) clearTimeout(this.statusTimer)
    this.statusTimer = undefined
    this.statusRevision++
  }

  cancelPreviewStart() {
    this.startAbort?.abort()
  }

  async waitForStart() {
    await this.starting
  }
  async closeRisk() {
    return command<DesktopSessionCloseRisk & { active: boolean; sessionToken?: string | null }>(
      'risk'
    )
  }
  private view(body: object) {
    const result = this.views.then(() => {
      if (!this.applicationExiting) return command<void>('view', body)
    })
    this.views = result.catch(() => this.patch({ code: 'host_unavailable' }))
    return result
  }
  async detach() {
    await this.waitForStart()
    await this.view({ action: 'detach' })
    this.patch({
      state: 'idle',
      sessionId: undefined,
      controlMode: undefined,
      executing: false,
      windowState: 'hidden',
    })
  }
  clearCredentials() {
    return command<{ cleared?: boolean; code?: string }>('credentials/clear')
  }
  async close(
    options?:
      | { logoff?: boolean; source?: never; sessionToken?: never }
      | { logoff: true; source: 'window'; sessionToken: string }
  ): Promise<DesktopSessionCloseOutcome> {
    const query = new URLSearchParams({ logoff: String(Boolean(options?.logoff)) })
    if (options?.source === 'window') {
      query.set('source', 'window')
      query.set('sessionToken', options.sessionToken)
    }
    const result = await command<{ closed: boolean }>(`shutdown?${query}`)
    if (!result.closed) throw new Error('close_failed')
    this.patch({
      state: 'idle',
      sessionId: undefined,
      controlMode: undefined,
      executing: false,
    })
    return 'closed'
  }
  position(bounds: [number, number, number, number]) {
    if (this.snapshot.sessionId) void this.view({ action: 'bounds', bounds })
  }
  changeWindow(state: DesktopSessionSnapshot['windowState']) {
    if (!this.snapshot.sessionId || this.snapshot.windowState === state) return
    this.patch({ windowState: state })
    void this.view({ action: 'window', state })
  }
  async parkForPrompt(_id: number) {
    try {
      if (this.snapshot.sessionId) await this.view({ action: 'window', state: 'hidden' })
      this.patch({ windowState: 'hidden' })
      return true
    } catch {
      return false
    }
  }
  changeVolume(volume: number) {
    if (this.snapshot.sessionId) void this.view({ action: 'volume', volume })
  }
}
