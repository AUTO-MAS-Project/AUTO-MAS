export interface DesktopSessionCheck {
  code: string
  ok: boolean
  required: boolean
  value: string | number | boolean | null
}

export interface DesktopRdpStatus {
  ownership: 'windows' | 'external' | 'unknown'
  service: 'running' | 'stopped' | 'unknown'
  listener: 'listening' | 'not-listening' | 'unknown'
}

export const MAX_DESKTOP_SESSION_TARGETS = 100

export const DESKTOP_SESSION_CREDENTIAL_ERRORS: ReadonlySet<string> = new Set([
  'password_required',
  'password_invalid',
  'credential_unreadable',
  'account_mismatch',
  'rdp_authentication_failed',
  'blank_password_restricted',
  'credssp_policy_required',
  'credssp_policy_cancelled',
  'credssp_policy_blocked',
  'credssp_login_failed',
])

export type DesktopSessionConnectResult =
  | 'connected'
  | 'cancelled'
  | 'failed'
  | 'preview_unavailable'

export const DESKTOP_SESSION_REPAIRS = [
  'child_enabled',
  'rdp_local_disabled',
  'term_service_disabled',
  'term_service_stopped',
] as const

export type DesktopSessionRepair = (typeof DESKTOP_SESSION_REPAIRS)[number]

export interface DesktopSessionPendingReboot {
  status: 'pending_reboot' | 'reboot_recheck_failed' | 'repair_interrupted'
  recordId: string
  reason:
    | 'lsm_access_denied'
    | 'windows_pending_reboot'
    | 'term_service_pending'
    | 'repair_interrupted'
  changes: DesktopSessionRepair[]
  createdAt: string
  // Undo is offered even if finishing it may require the service to stop.
  canUndo: boolean
  undoNeedsServiceStop?: true
}

export function desktopSessionRebootCode(status: DesktopSessionPendingReboot['status']) {
  if (status === 'repair_interrupted') return 'environment_repair_interrupted'
  return status === 'pending_reboot'
    ? 'environment_reboot_required'
    : 'environment_reboot_recheck_failed'
}

export interface DesktopSessionRequest {
  queueIds: string[]
  resolution: '1080p' | '1440p' | 'primary'
}

export type DesktopSessionPendingRequest = DesktopSessionRequest & {
  taskConnectId?: number
  forTask: boolean
}

export type DesktopSessionStartRequest = DesktopSessionRequest & { taskConnectId?: number }

export type DesktopSessionControlMode = 'mas' | 'manual'

export interface DesktopSessionStatus {
  sessionId: number | null
  controlMode: DesktopSessionControlMode | null
  activeTasks: boolean
}

export interface DesktopSessionSnapshot {
  state: 'idle' | 'checking' | 'blocked' | 'connecting' | 'connected' | 'disconnected'
  windowState: 'visible' | 'hidden' | 'minimized'
  checks: DesktopSessionCheck[]
  repairPlan?: DesktopSessionRepair[]
  pendingReboot?: DesktopSessionPendingReboot
  sessionId?: number
  controlMode?: DesktopSessionControlMode
  size?: [number, number]
  code?: string
  credentialWarning?: 'credential_save_failed'
  authenticationFailure?: { time: string; status: string; substatus: string }
  busy: boolean
  executing: boolean
  closing?: boolean
  audioSessions?: number
}

export interface DesktopQueueResult {
  queueId: string
  taskId: string
  targetKind: 'queue' | 'script' | 'unknown'
  code: string
  label: string
  reason?: 'unsupported_config' | 'plugin_unavailable' | 'environment_change_pending' | null
  executionSession?: 'main'
}

export type DesktopSessionPromptTarget = Pick<DesktopQueueResult, 'label' | 'targetKind' | 'reason'>

export interface DesktopSessionCloseRisk {
  pendingTasks?: boolean
  activeTaskNames?: string[]
  activeTasks: boolean
  unmanagedPrograms: boolean | null
  unmanagedProcesses?: string[]
  adopted?: boolean
  localSessionsActive?: boolean
  controlMode: DesktopSessionControlMode | null
}

export function desktopSessionDetachLabel(risk: DesktopSessionCloseRisk) {
  if (risk.controlMode !== 'mas') return 'closePreviewKeep'
  return risk.activeTasks ? 'closePreviewRunning' : 'closePreviewAutoLogoff'
}

export interface AppConfirmation {
  title: string
  message: string
  detail?: string
  cancel: string
  confirm: string
  danger: boolean
}

export type DesktopSessionPromptContent =
  | ({ kind: 'confirmation' } & AppConfirmation)
  | { kind: 'dispatch'; main: DesktopSessionPromptTarget[]; desktop: DesktopSessionPromptTarget[] }
  | {
      kind: 'close' | 'close-running' | 'close-idle' | 'close-adopted' | 'quit'
      risk: DesktopSessionCloseRisk
    }
  | { kind: 'takeover' | 'close-failed' }

export type DesktopSessionPrompt = DesktopSessionPromptContent & { id: number }

export type DesktopSessionPromptAction =
  | 'confirm'
  | 'cancel'
  | 'acknowledge'
  | 'split'
  | 'desktop'
  | 'takeover'
  | 'detach'
  | 'logoff'
  | 'exit-only'

export type DesktopSessionQuitPolicy = 'default' | 'logoff' | 'keep'

export interface DesktopSessionQuitConsent {
  proceed: boolean
  sessionPolicy: DesktopSessionQuitPolicy
}

export interface DesktopSessionStartResult {
  code?: string
  queues: DesktopQueueResult[]
}
