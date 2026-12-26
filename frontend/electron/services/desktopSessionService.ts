import { randomUUID } from 'node:crypto'
import { desktopSessionBlock } from './desktopSessionBlock'
import { getLocalApiEndpoint } from '../ipc/initializationHandlers'
import { beginMainFeature } from './featureAnalytics'
import { previewTargets, dispatchTargets, type TemporaryPlan } from './temporarySessionTasks'
import { desktopSessionControlToken } from './desktopSessionControl'
import {
  desktopSessionRebootCode,
  type DesktopQueueResult,
  type DesktopSessionCloseRisk,
  type DesktopSessionControlMode,
  type DesktopSessionPendingReboot,
  type DesktopSessionRepair,
  type DesktopSessionStatus,
  type DesktopSessionRequest,
  type DesktopSessionSnapshot,
  type DesktopSessionStartResult,
} from './desktopSessionProtocol'

export type DesktopSessionCloseOutcome = 'closed' | 'blocked' | 'unverified'
type PreviewBounds = [number, number, number, number]
type BoundsUpdate = { action: 'bounds'; bounds: PreviewBounds }
type StartPrompts = {
  confirmTaskDispatch: (targets: {
    desktop: DesktopQueueResult[]
    main: DesktopQueueResult[]
  }) => Promise<'split' | 'desktop' | 'cancel' | null>
}
type EnvironmentChange =
  | { repairs: DesktopSessionRepair[]; allowPreservePendingReboot: boolean }
  | { undoRepair: string }
type EnvironmentResult = { code?: string; pendingReboot?: DesktopSessionPendingReboot }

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
  private previewRetiring = false
  private starting?: Promise<DesktopSessionStartResult>
  private views = Promise.resolve()
  private queuedBounds?: BoundsUpdate
  private appliedBounds?: PreviewBounds
  private startAbort?: AbortController
  private statusTimer?: NodeJS.Timeout
  private applicationExiting = false
  private previewRevision = 0
  private previewToken?: string
  private attachmentCandidates = new Set<string>()
  private detaching?: Promise<void>
  private statusRevision = 0
  private diagnosticsRevision = 0
  private changingEnvironment = false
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
    return this.changingEnvironment ? this.snapshot : this.refreshDiagnostics()
  }

  private async refreshDiagnostics() {
    const revision = ++this.diagnosticsRevision
    try {
      const data = await command<
        Pick<DesktopSessionSnapshot, 'checks' | 'repairPlan' | 'pendingReboot' | 'code'> & {
          logFolder: string
        }
      >('diagnostics')
      if (revision !== this.diagnosticsRevision) return this.snapshot
      this.logFolder = data.logFolder
      // A failed record lookup isn't evidence that Windows has rebooted or that
      // the record was cleared. Only a successful check can clear a known record.
      const pendingReboot =
        data.pendingReboot ?? (data.code ? this.snapshot.pendingReboot : undefined)
      const blocked = data.code || pendingReboot || data.checks.some(c => c.required && !c.ok)
      this.patch({
        checks: data.checks,
        repairPlan: data.code || pendingReboot ? [] : data.repairPlan,
        pendingReboot,
        state: this.snapshot.sessionId ? 'connected' : blocked ? 'blocked' : 'idle',
        code: data.code,
      })
    } catch {
      if (revision === this.diagnosticsRevision)
        this.patch({ state: 'blocked', code: 'host_unavailable' })
    }
    return this.snapshot
  }

  async repair(approved: unknown, allowPreservePendingReboot: unknown = false) {
    const { repairPlan: plan, pendingReboot } = this.snapshot
    if (
      this.active ||
      pendingReboot ||
      !plan?.length ||
      !Array.isArray(approved) ||
      approved.length !== plan.length ||
      !plan.every(item => approved.includes(item)) ||
      typeof allowPreservePendingReboot !== 'boolean'
    )
      return 'environment_changed'
    return this.changeEnvironment({ repairs: plan, allowPreservePendingReboot })
  }

  async undoRepair(recordId: unknown) {
    const pending = this.snapshot.pendingReboot
    if (
      this.active ||
      !pending?.canUndo ||
      typeof recordId !== 'string' ||
      pending.recordId !== recordId
    )
      return 'environment_changed'
    return this.changeEnvironment({ undoRepair: recordId })
  }

  private async changeEnvironment(body: EnvironmentChange) {
    const operation =
      'repairs' in body
        ? beginMainFeature('desktop_session_environment_repair_finished')
        : undefined
    this.changingEnvironment = true
    // A check that started before this mutation cannot supersede its result.
    this.diagnosticsRevision++
    this.patch({ busy: true })
    try {
      const result = await command<EnvironmentResult>('diagnostics', body)
      operation?.finish({
        outcome:
          result.code === 'environment_repair_cancelled'
            ? 'cancelled'
            : result.code
              ? 'failure'
              : result.pendingReboot
                ? 'partial'
                : 'success',
      })
      if (result.pendingReboot) {
        this.patch({ pendingReboot: result.pendingReboot, repairPlan: [], state: 'blocked' })
      } else if ('undoRepair' in body && !result.code) {
        this.patch({ pendingReboot: undefined })
      }
      return result.code
    } catch {
      operation?.finish({ outcome: 'failure' })
      return 'host_unavailable'
    } finally {
      try {
        await this.refreshDiagnostics()
      } finally {
        this.changingEnvironment = false
        this.patch({ busy: false })
      }
    }
  }

  start(
    input: DesktopSessionRequest,
    owner: bigint,
    bounds: [number, number, number, number],
    prompts?: StartPrompts,
    forTask = false
  ): Promise<DesktopSessionStartResult> {
    if (this.previewRetiring) return Promise.resolve({ code: 'preview_unavailable', queues: [] })
    if (this.applicationExiting || this.starting || this.snapshot.busy) {
      const reason = this.applicationExiting
        ? 'quit'
        : this.starting
          ? 'start'
          : this.changingEnvironment
            ? 'environment'
            : 'unknown'
      return Promise.resolve({ code: desktopSessionBlock('service', reason), queues: [] })
    }
    if (this.snapshot.pendingReboot && !this.snapshot.sessionId) {
      return Promise.resolve({
        code: desktopSessionRebootCode(this.snapshot.pendingReboot.status),
        queues: [],
      })
    }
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
      let results: TemporaryPlan[] = []
      let targets: TemporaryPlan[] = []
      let confirmedMain: [string, string][] = []
      if (signal.aborted) return { queues: [] }
      if (queueIds.length) {
        // 预览派发只读取配置。确认后才连接，避免闲置计时器在用户选择时开始。
        results = await previewTargets(command, queueIds, { signal })
        if (signal.aborted) return { queues: [] }
        const desktop: DesktopQueueResult[] = []
        const main: DesktopQueueResult[] = []
        for (const row of results) {
          if (row.code) continue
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
          }
        }
        const choice = main.length
          ? await prompts?.confirmTaskDispatch({ desktop, main })
          : 'desktop'
        if (!choice || choice === 'cancel' || signal.aborted) return { queues: [] }
        targets = results.filter(
          row => !row.code && row.items?.some(item => !item.reason || choice === 'split')
        )
        if (!targets.length) return { queues: results.filter(row => row.code) }
        if (
          main.length &&
          !this.snapshot.sessionId &&
          targets.some(row => row.items?.some(item => !item.reason))
        ) {
          // A confirmation may stay open while the schedule/config changes. Do not open a
          // new Windows session solely for a plan that is already stale. Final admission is
          // still the backend's job; a change during login must be detected there as well.
          const current = new Map(
            (
              await previewTargets(
                command,
                targets.map(row => row.queueId),
                { signal }
              )
            ).map(row => [row.queueId, row])
          )
          if (signal.aborted) return { queues: [] }
          const rejected = new Map<string, TemporaryPlan>()
          targets = targets.filter(row => {
            const next = current.get(row.queueId)
            if (next && !next.code && next.planRevision === row.planRevision) return true
            rejected.set(
              row.queueId,
              next?.code ? next : { ...row, code: 'temporary_plan_changed' }
            )
            return false
          })
          results = results.map(row => rejected.get(row.queueId) ?? row)
          if (!targets.length) return { queues: results.filter(row => row.code) }
        }
        if (choice === 'split')
          confirmedMain = targets.flatMap(row =>
            (row.items ?? []).flatMap(item =>
              item.reason ? [[item.itemId, item.scriptId] as [string, string]] : []
            )
          )
      }

      const desktopTargets = targets.filter(row => row.items?.some(item => !item.reason))
      const mainOnly = queueIds.length > 0 && !desktopTargets.length
      if (!mainOnly) {
        const previousSession = this.snapshot.sessionId
        connecting = true
        if (!previousSession) operation = beginMainFeature('desktop_session_connection_finished')
        const attachmentId = randomUUID().replaceAll('-', '')
        const generation = this.previewRevision
        // A new attempt is not the current attachment until native attach is
        // acknowledged. Keep ambiguous attempts for exact, non-destructive detach.
        this.attachmentCandidates.add(attachmentId)
        const view = await command<{
          sessionId: number
          attachmentId?: string
          size: [number, number]
          controlMode: DesktopSessionControlMode
          code?: string
        }>(
          'attach',
          {
            ...options,
            attachmentId,
            owner: owner.toString(),
            bounds,
            forTask,
            ...(desktopTargets.length
              ? {
                  expectedRevisions: Object.fromEntries(
                    desktopTargets.map(row => [row.queueId, row.planRevision])
                  ),
                }
              : {}),
          },
          signal
        )
        if (generation !== this.previewRevision) throw new Error('session_changed')
        // These admission rejections precede native attach. They do not
        // replace an already attached A when a temporary B is rejected.
        if (
          [
            'temporary_plan_changed',
            'session_app_transition',
            'session_preview_closing',
            'session_mode_unavailable',
            'busy',
          ].includes(view.code ?? '')
        ) {
          this.attachmentCandidates.delete(attachmentId)
        }
        if (signal.aborted) throw signal.reason
        if (view.code === 'temporary_plan_changed') {
          operation?.finish({ outcome: 'failure', reason_kind: 'connection' })
          return {
            queues: results.map(row =>
              row.code ? row : { ...row, code: 'temporary_plan_changed' }
            ),
          }
        }
        if (view.code) {
          // Only these fixed host admission codes are logged. Never log provider details.
          const hostBlocks = {
            session_app_transition: 'admission',
            session_preview_closing: 'close',
            session_mode_unavailable: 'mode',
            busy: 'unknown',
          } as const
          const entry = Object.entries(hostBlocks).find(([code]) => code === view.code)
          if (entry) desktopSessionBlock('host', entry[1])
          throw new Error(view.code)
        }
        if (view.attachmentId !== undefined && view.attachmentId !== attachmentId)
          throw new Error('session_unverified')
        this.previewToken = attachmentId
        this.queuedBounds = undefined
        this.appliedBounds = bounds
        this.attachmentCandidates.clear()
        this.attachmentCandidates.add(attachmentId)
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
      const queues = await dispatchTargets(command, targets, confirmedMain, { mainOnly, signal })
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
        const needsRecheck =
          code === 'environment_reboot_required' ||
          code === 'environment_reboot_recheck_failed' ||
          code === 'environment_repair_interrupted'
        operation?.finish({
          outcome: signal.aborted ? 'cancelled' : 'failure',
          reason_kind: signal.aborted ? 'none' : needsRecheck ? 'environment' : 'connection',
        })
        if (!this.snapshot.sessionId) {
          if (needsRecheck) await this.check()
          if (!this.snapshot.pendingReboot) this.patch({ state: 'disconnected', code })
        }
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

  forgetPreview() {
    // Leave the service reusable if Runtime restarts. Discard old async view ACKs.
    this.cancelPreviewStart()
    this.previewRevision++
    this.attachmentCandidates.clear()
    this.previewRetiring = false
    this.previewToken = undefined
    this.detaching = undefined
    this.statusRevision++
    this.views = Promise.resolve()
    this.queuedBounds = undefined
    this.appliedBounds = undefined
    this.patch({
      state: 'idle',
      sessionId: undefined,
      controlMode: undefined,
      executing: false,
      windowState: 'hidden',
    })
  }

  cancelPreviewStart() {
    this.startAbort?.abort()
  }

  async waitForStart() {
    await this.starting
  }
  async closeRisk(scope: 'preview' | 'app' = 'preview') {
    return command<
      DesktopSessionCloseRisk & {
        active: boolean
        sessionToken?: string | null
        localSessionsActive?: boolean
      }
    >(scope === 'app' ? 'risk?scope=app' : 'risk')
  }
  private view(
    body:
      | BoundsUpdate
      | { action: 'window'; state: DesktopSessionSnapshot['windowState'] }
      | { action: 'volume'; volume: number }
      | { action: 'detach'; attachmentId: string }
  ) {
    const revision = this.previewRevision
    const attachmentId = body.action === 'detach' ? body.attachmentId : this.previewToken
    // 仅合并尚未发出的连续位置请求，不能跨过隐藏、恢复或解绑操作。
    this.queuedBounds = body.action === 'bounds' ? body : undefined
    const result = this.views.then(async () => {
      if (this.applicationExiting || revision !== this.previewRevision) return
      if (body.action === 'bounds') {
        if (this.queuedBounds === body) this.queuedBounds = undefined
        if (attachmentId !== this.previewToken) return
        if (body.bounds.every((value, i) => value === this.appliedBounds?.[i])) return
        this.appliedBounds = undefined
      }
      const result = await command<{ outcome?: string; attachmentId?: string }>('view', {
        ...body,
        attachmentId,
      })
      if (
        !result ||
        result.attachmentId !== attachmentId ||
        !['applied', 'absent', 'stale'].includes(result.outcome ?? '')
      )
        throw new Error('session_unverified')
      if (body.action !== 'detach' && result.outcome !== 'applied')
        throw new Error('session_changed')
      if (body.action === 'bounds' && attachmentId === this.previewToken)
        this.appliedBounds = body.bounds
    })
    this.views = result.catch(() => {
      if (revision === this.previewRevision) this.patch({ code: 'host_unavailable' })
    })
    return result
  }
  detachRetiringPreview() {
    this.previewRetiring = true
    this.cancelPreviewStart()
    return this.detach()
  }

  detach(): Promise<void> {
    if (this.detaching) return this.detaching
    const flight = this.detachCurrent().finally(() => {
      if (this.detaching === flight) this.detaching = undefined
    })
    this.detaching = flight
    return flight
  }

  private async detachCurrent() {
    const revision = this.previewRevision
    await this.waitForStart()
    if (revision !== this.previewRevision) return
    // Absence/staleness is authoritative for this ID only. Account for
    // every ambiguous attach belonging to this shell before destroying it.
    for (const token of [...this.attachmentCandidates].reverse()) {
      await this.view({ action: 'detach', attachmentId: token })
      if (revision !== this.previewRevision) return
      this.attachmentCandidates.delete(token)
    }
    this.previewToken = undefined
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
      | { logoff: true; source: 'window' | 'manual'; sessionToken: string }
  ): Promise<DesktopSessionCloseOutcome> {
    const revision = this.previewRevision
    const query = new URLSearchParams({ logoff: String(Boolean(options?.logoff)) })
    if (options?.source) {
      query.set('source', options.source)
      query.set('sessionToken', options.sessionToken)
    }
    const result = await command<{ closed: boolean }>(`shutdown?${query}`)
    if (!result.closed) throw new Error('close_failed')
    if (revision !== this.previewRevision) return 'closed'
    this.patch({
      state: 'idle',
      sessionId: undefined,
      controlMode: undefined,
      executing: false,
    })
    return 'closed'
  }
  position(bounds: PreviewBounds) {
    if (!this.snapshot.sessionId) return
    if (this.queuedBounds) this.queuedBounds.bounds = bounds
    else void this.view({ action: 'bounds', bounds })
  }
  changeWindow(state: DesktopSessionSnapshot['windowState']) {
    if (!this.snapshot.sessionId || this.snapshot.windowState === state) return
    this.patch({ windowState: state })
    void this.view({ action: 'window', state })
  }
  async parkForPrompt(kind: 'dispatch' | 'confirmation') {
    const start = this.startAbort
    const sessionId = this.snapshot.sessionId
    // Starting may still attach a native child, even with no current session to park.
    // Dispatch is the start's own pre-attach choice; it must not wait on itself.
    if (this.applicationExiting || (start && kind !== 'dispatch')) return false
    try {
      if (sessionId) await this.view({ action: 'window', state: 'hidden' })
      if (
        this.applicationExiting ||
        start !== this.startAbort ||
        sessionId !== this.snapshot.sessionId
      )
        return false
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
