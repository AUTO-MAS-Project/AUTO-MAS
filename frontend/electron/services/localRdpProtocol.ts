import type { DesktopQueueResult } from './desktopSessionProtocol'

export type LocalRdpMode = 'desktop-session' | 'local-rdp'
export type LocalRdpControlMode = 'manual' | 'mas'
export type LocalRdpResolution = '1080p' | '1440p' | 'primary'

export interface ChildSessionState {
  enabled: boolean
  session: 'none' | 'unmanaged' | 'connected' | 'busy'
}

export interface LocalRdpAccount {
  username: string
  sid: string
  enabled: boolean
  builtIn: boolean
  current: boolean
  usable: boolean
  rdpAllowed: boolean
  isAdmin?: boolean
  reason?: string
}

export interface LocalRdpChannel {
  id: string
  username: string
  sid: string
  phase: 'idle' | 'connecting' | 'connected' | 'disconnecting' | 'error'
  detail?: string
  /** 仅由 Electron 补充：会话就绪不代表这扇预览已经附加。 */
  previewState?: 'none' | 'opening' | 'attached' | 'closing' | 'unconfirmed'
  retryRequestId?: string
  activeTasks?: boolean
  pendingTasks?: boolean
  activeTaskNames?: string[]
  controlMode?: LocalRdpControlMode
  /** 显式注销失败后仍可沿用原令牌重试注销，但不会开放画面或新任务。 */
  canRetryLogoff?: boolean
}

export function localRdpConnectionAction(channel: LocalRdpChannel) {
  if (channel.previewState === 'unconfirmed') return 'retryDetach'
  if (channel.phase === 'disconnecting' || channel.previewState === 'closing') return
  if (channel.previewState === 'opening') return 'cancel'
  if (channel.phase === 'connected' && channel.previewState === 'attached') return 'disconnect'
  if (channel.phase === 'idle' || channel.phase === 'error') return 'connect'
}

export interface LocalRdpState {
  supported: boolean
  mode: LocalRdpMode
  channels: LocalRdpChannel[]
  busy: boolean
}

export interface LocalRdpCheck {
  key: string
  status: 'ok' | 'warning' | 'error' | 'delegated'
  detail: string
}

export interface LocalRdpDetection {
  checks: LocalRdpCheck[]
  // 仅表示诊断展示归属，不是连接或授权的依据。
  externallyManaged?: boolean
  recoveryOwnership?: 'auto-mas' | 'windows' | 'external' | 'unknown'
  deployedTransactionId?: string | null
  versionUncovered?: boolean
  rebootStatus?: 'pending_reboot' | 'reboot_recheck_failed' | 'recovery_restart'
  pendingRecovery?: LocalRdpRecovery | null
}

export type LocalRdpComponentPhase =
  | 'metadata'
  | 'downloading'
  | 'verifying'
  | 'extracting'
  | 'installing'

export interface LocalRdpComponentProgress {
  phase: LocalRdpComponentPhase
  version: string
  loadedBytes: number
  totalBytes: number
  percent: number
  bytesPerSecond?: number
}

export interface LocalRdpComponentStatus {
  status: 'ready' | 'missing' | 'outdated' | 'dev' | 'unsupported'
  requiredVersion: string | null
  installedVersion: string | null
  devLocked: boolean
  devReason?: 'env' | 'file'
  filesReady: boolean
  localRdpReady: boolean
  rdpWrapperReady: boolean
  downloading: boolean
  progress?: LocalRdpComponentProgress
  error?: string
}

// 取消重新下载后，旧组件仍可能处于 ready，不能从磁盘状态推断本次结果。
export interface LocalRdpComponentResult extends LocalRdpComponentStatus {
  outcome: 'installed' | 'cancelled' | 'failed'
}

export type LocalRdpRecovery =
  | { state: 'manual_review'; reason: string; count?: number }
  | {
      state: 'applying' | 'rolling_back' | 'recovery_required'
      transactionId: string
      steps: Record<
        string,
        { status: 'ok' | 'failed' | 'blocked'; attempts: number; error?: string }
      >
    }

export interface LocalRdpAccountInput {
  username: string
  password: string
  create: boolean
  grantAccess: boolean
  grantAdmin?: boolean
}

export interface LocalRdpRequest {
  state: [undefined, LocalRdpState]
  modeState: [undefined, { mode: LocalRdpMode; supported: boolean }]
  mode: [
    { mode: LocalRdpMode; expectedMode: LocalRdpMode; checkOnly: boolean },
    { mode: LocalRdpMode },
  ]
  childState: [undefined, ChildSessionState]
  enableChild: [{ expectedMode: 'desktop-session' }, { enabled: boolean }]
  disableChildForSwitch: [{ expectedMode: 'desktop-session' }, { disabled: boolean }]
  detect: [undefined, LocalRdpDetection]
  componentStatus: [undefined, LocalRdpComponentStatus]
  downloadComponent: [undefined, LocalRdpComponentStatus]
  cancelComponentDownload: [undefined, LocalRdpComponentStatus]
  saveIni: [{ content: string }, LocalRdpDetection]
  unlock: [
    undefined,
    {
      state: 'completed' | 'pending_reboot' | 'rolled_back' | 'recovery_required'
      transactionId?: string
      error?: string
      detection: LocalRdpDetection
    },
  ]
  recover: [
    { transactionId: string },
    { state: 'rolled_back' | 'recovery_required'; detection: LocalRdpDetection },
  ]
  uninstall: [
    undefined,
    {
      state: 'rolled_back' | 'recovery_required'
      transactionId?: string
      detection: LocalRdpDetection
    },
  ]
  scan: [undefined, { accounts: LocalRdpAccount[] }]
  add: [LocalRdpAccountInput, LocalRdpState]
  connect: [{ id: string; resolution: LocalRdpResolution }, LocalRdpState]
  startTask: [{ id: string; target: string }, DesktopQueueResult]
  disconnect: [{ id: string }, LocalRdpState]
  retryDetach: [{ id: string; requestId: string }, LocalRdpState]
  logoff: [{ id: string }, LocalRdpState]
  show: [{ id: string }, LocalRdpState]
  control: [{ id: string; mode: LocalRdpControlMode }, LocalRdpState]
}

export type LocalRdpAction = keyof LocalRdpRequest

export type LocalRdpInvoke = <A extends LocalRdpAction>(
  action: A,
  ...input: LocalRdpRequest[A][0] extends undefined ? [] : [LocalRdpRequest[A][0]]
) => Promise<LocalRdpRequest[A][1]>
