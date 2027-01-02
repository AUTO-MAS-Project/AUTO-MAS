import { randomUUID } from 'node:crypto'
import { desktopSessionBlock } from './desktopSessionBlock'
import { getLocalApiEndpoint } from '../ipc/initializationHandlers'
import { beginMainFeature } from './featureAnalytics'
import { desktopSessionControlToken } from './desktopSessionControl'
import {
  desktopSessionRebootCode,
  isCloseReason,
  type DesktopSessionCloseRisk,
  type DesktopSessionControlMode,
  type DesktopSessionPendingReboot,
  type DesktopSessionRepair,
  type DesktopSessionStatus,
  type DesktopSessionRequest,
  type DesktopSessionSnapshot,
  type DesktopSessionStartResult,
} from './desktopSessionProtocol'

type PreviewBounds = [number, number, number, number]
type BoundsUpdate = { action: 'bounds'; bounds: PreviewBounds }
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
  if (response.status === 409 && (action === 'risk' || action.startsWith('risk?'))) {
    const body = await response.json().catch(() => null)
    if (isCloseReason(body?.detail)) throw new Error(body.detail)
  }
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
  private pendingWindow?: {
    state: DesktopSessionSnapshot['windowState']
    token?: string
    failed: boolean
  }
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
  constructor(private readonly changed: (snapshot: DesktopSessionSnapshot) => void) {}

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
          const pending = this.pendingWindow
          if (
            pending?.failed &&
            pending.token === this.previewToken &&
            this.snapshot.sessionId === sessionId
          )
            this.changeWindow(pending.state)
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
    forTask = false
  ): Promise<DesktopSessionStartResult> {
    if (this.previewRetiring) return Promise.resolve({ code: 'preview_unavailable' })
    if (this.applicationExiting || this.starting || this.snapshot.busy) {
      const reason = this.applicationExiting
        ? 'quit'
        : this.starting
          ? 'start'
          : this.changingEnvironment
            ? 'environment'
            : 'unknown'
      return Promise.resolve({ code: desktopSessionBlock('service', reason) })
    }
    if (this.snapshot.pendingReboot && !this.snapshot.sessionId) {
      return Promise.resolve({
        code: desktopSessionRebootCode(this.snapshot.pendingReboot.status),
      })
    }
    this.patch({ busy: true, code: undefined })
    const controller = new AbortController()
    this.startAbort = controller
    this.starting = this.open(input, owner, bounds, controller.signal, forTask).finally(() => {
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
    forTask: boolean
  ): Promise<DesktopSessionStartResult> {
    let operation: ReturnType<
      typeof beginMainFeature<'desktop_session_connection_finished'>
    > | null = null
    try {
      if (!this.snapshot.sessionId)
        operation = beginMainFeature('desktop_session_connection_finished')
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
          resolution: input.resolution,
          attachmentId,
          owner: owner.toString(),
          bounds,
          forTask,
        },
        signal
      )
      if (generation !== this.previewRevision) throw new Error('session_changed')
      // 宿主在连接前拒绝请求时，保留原有预览的解绑凭据。
      const hostBlocks = {
        session_app_transition: 'admission',
        session_preview_closing: 'close',
        session_mode_unavailable: 'mode',
        busy: 'unknown',
      } as const
      const block = Object.entries(hostBlocks).find(([code]) => code === view.code)
      if (block) this.attachmentCandidates.delete(attachmentId)
      if (signal.aborted) throw signal.reason
      if (view.code) {
        if (block) desktopSessionBlock('host', block[1])
        throw new Error(view.code)
      }
      if (view.attachmentId !== undefined && view.attachmentId !== attachmentId)
        throw new Error('session_unverified')
      this.pendingWindow = undefined
      this.previewToken = attachmentId
      this.queuedBounds = undefined
      this.appliedBounds = bounds
      this.attachmentCandidates.clear()
      this.attachmentCandidates.add(attachmentId)
      this.patch({
        state: 'connected',
        sessionId: view.sessionId,
        size: view.size,
        controlMode: view.controlMode,
        windowState: 'visible',
      })
      operation?.finish({ outcome: 'success', reason_kind: 'none' })
      return {}
    } catch (error) {
      const code = signal.aborted
        ? 'login_cancelled'
        : error instanceof Error
          ? error.message
          : 'desktop_session_failed'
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
      return { code }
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
    this.pendingWindow = undefined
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
  async closeRisk(scope: 'preview' | 'manual' | 'app' = 'preview') {
    return command<
      DesktopSessionCloseRisk & {
        active: boolean
        sessionToken?: string | null
        localSessionsActive?: boolean
      }
    >(scope === 'preview' ? 'risk' : `risk?scope=${scope}`)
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
      if (revision === this.previewRevision && attachmentId === this.previewToken)
        this.patch({ code: 'host_unavailable' })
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
      | { logoff: true; source: 'window' | 'manual' | 'disable'; sessionToken: string }
  ): Promise<'closed'> {
    const revision = this.previewRevision
    const query = new URLSearchParams({ logoff: String(Boolean(options?.logoff)) })
    if (options?.source) {
      query.set('source', options.source)
      query.set('sessionToken', options.sessionToken)
    }
    const result = await command<{ closed: boolean; reason?: string }>(`shutdown?${query}`)
    if (!result.closed)
      throw new Error(isCloseReason(result.reason) ? result.reason : 'close_failed')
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
    const token = this.previewToken
    const pending = this.pendingWindow
    const desired = pending && pending.token === token ? pending.state : this.snapshot.windowState
    if (!this.snapshot.sessionId || (desired === state && !pending?.failed)) return
    const request = { state, token, failed: false }
    this.pendingWindow = request
    // Only publish applied state. A failed park remains retryable on the next status event.
    const revision = this.previewRevision
    void this.view({ action: 'window', state }).then(
      () => {
        if (this.pendingWindow === request) this.pendingWindow = undefined
        if (
          !this.applicationExiting &&
          revision === this.previewRevision &&
          token === this.previewToken
        )
          this.patch({ windowState: state })
      },
      () => {
        // The command may have been applied despite the lost reply. Reconcile
        // even if the user goes back to the last confirmed state.
        request.failed = true
      }
    )
  }
  async parkForPrompt() {
    const start = this.startAbort
    const token = this.previewToken
    const sessionId = this.snapshot.sessionId
    // Starting may still attach a native child, even with no current session to park.
    if (this.applicationExiting || start) return false
    try {
      if (sessionId) {
        this.pendingWindow = undefined
        await this.view({ action: 'window', state: 'hidden' })
      }
      if (
        this.applicationExiting ||
        start !== this.startAbort ||
        token !== this.previewToken ||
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
