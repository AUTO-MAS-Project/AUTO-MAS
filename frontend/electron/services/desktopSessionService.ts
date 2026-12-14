import { getLocalApiEndpoint } from '../ipc/initializationHandlers'
import { beginMainFeature } from './featureAnalytics'
import { desktopSessionControlToken } from './desktopSessionControl'
import type {
  DesktopQueueResult,
  DesktopSessionCloseRisk,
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
  adopted = false
  logFolder?: string
  private starting?: Promise<DesktopSessionStartResult>
  private views = Promise.resolve()
  private startAbort?: AbortController
  constructor(
    private readonly changed: (snapshot: DesktopSessionSnapshot) => void,
    private readonly tasksStarted: (tasks: DesktopQueueResult[]) => void
  ) {}

  get active() {
    return this.snapshot.busy || this.snapshot.state === 'connected'
  }
  private patch(patch: Partial<DesktopSessionSnapshot>) {
    this.snapshot = { ...this.snapshot, ...patch }
    this.changed(this.snapshot)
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
    prompts?: StartPrompts
  ): Promise<DesktopSessionStartResult> {
    if (this.starting) return Promise.resolve({ code: 'busy', queues: [] })
    this.patch({ busy: true, code: undefined })
    const controller = new AbortController()
    this.startAbort = controller
    this.starting = this.open(input, owner, bounds, controller.signal, prompts).finally(() => {
      this.startAbort = undefined
      this.starting = undefined
      this.patch({ busy: false })
    })
    return this.starting
  }

  private async open(
    input: DesktopSessionRequest,
    owner: bigint,
    bounds: [number, number, number, number],
    signal: AbortSignal,
    prompts?: StartPrompts
  ): Promise<DesktopSessionStartResult> {
    const operation =
      this.active && this.snapshot.sessionId
        ? null
        : beginMainFeature('desktop_session_connection_finished')
    let attached = false
    try {
      const { queueIds, ...options } = input
      const view = await command<{
        sessionId: number
        size: [number, number]
        adopted: boolean
        code?: string
      }>('attach', { ...options, owner: owner.toString(), bounds }, signal)
      if (signal.aborted) {
        if (!view.code) await this.view({ action: 'detach' })
        throw signal.reason
      }
      if (view.code) throw new Error(view.code)
      attached = true
      this.adopted = view.adopted
      this.patch({
        state: 'connected',
        sessionId: view.sessionId,
        size: view.size,
        windowState: 'visible',
      })
      operation?.finish({ outcome: 'success', reason_kind: 'none' })
      if (!queueIds.length) return { queues: [] }
      const { results } = await command<{ results: Plan[] }>('temporary', {
        targets: queueIds,
        preview: true,
      })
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
      const choice = main.length ? await prompts?.confirmTaskDispatch({ desktop, main }) : 'desktop'
      if (!choice || choice === 'cancel' || signal.aborted) return { queues: [] }
      const targets = results.filter(row =>
        row.items?.some(item => !item.reason || choice === 'split')
      )
      if (!targets.length) return { queues: results.filter(row => row.code) }
      const operations = targets.map(() => beginMainFeature('task_start_result'))
      let queues: DesktopQueueResult[] = []
      try {
        queues = (
          await command<{ results: DesktopQueueResult[] }>('temporary', {
            targets: targets.map(row => row.queueId),
            confirmedMain: choice === 'split' ? approvals : [],
          })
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
      if (accepted.length) this.tasksStarted(accepted)
      return { queues: [...queues, ...results.filter(row => row.code)] }
    } catch (error) {
      const code = signal.aborted
        ? 'login_cancelled'
        : error instanceof Error
          ? error.message
          : 'desktop_session_failed'
      if (!attached) {
        operation?.finish({
          outcome: signal.aborted ? 'cancelled' : 'failure',
          reason_kind: signal.aborted ? 'none' : 'connection',
        })
        this.patch({ state: 'disconnected', code })
      }
      return { code, queues: [] }
    }
  }

  cancelPreviewStart() {
    this.startAbort?.abort()
  }

  async waitForStart() {
    await this.starting
  }
  async closeRisk(): Promise<DesktopSessionCloseRisk & { active: boolean }> {
    const risk = await command<DesktopSessionCloseRisk & { active: boolean; adopted: boolean }>(
      'risk'
    )
    this.adopted = risk.adopted
    return risk
  }
  private view(body: object) {
    const result = this.views.then(() => command<void>('view', body))
    this.views = result.catch(() => this.patch({ code: 'host_unavailable' }))
    return result
  }
  async detach(keep?: boolean) {
    await this.waitForStart()
    await this.view({ action: 'detach', keep })
    this.patch({ state: 'idle', sessionId: undefined, windowState: 'hidden' })
  }
  clearCredentials() {
    return command<{ cleared?: boolean; code?: string }>('credentials/clear')
  }
  async close(options?: {
    logoff?: boolean
    onlyIfIdle?: boolean
  }): Promise<DesktopSessionCloseOutcome> {
    if (options?.onlyIfIdle) {
      await this.detach()
      return 'closed'
    }
    const result = await command<{ closed: boolean }>('shutdown?logoff=' + Boolean(options?.logoff))
    if (!result.closed) throw new Error('close_failed')
    this.patch({ state: 'idle', sessionId: undefined })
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
