export type LocalRdpMode = 'desktop-session' | 'local-rdp'

export interface LocalRdpAccount {
  username: string
  sid: string
  enabled: boolean
  current: boolean
  usable: boolean
  rdpAllowed: boolean
  reason?: string
}

export interface LocalRdpChannel {
  id: string
  username: string
  sid: string
  phase: 'idle' | 'connecting' | 'connected' | 'disconnecting' | 'error'
  detail?: string
}

export interface LocalRdpState {
  supported: boolean
  mode: LocalRdpMode
  channels: LocalRdpChannel[]
  busy: boolean
}

export interface LocalRdpDetection {
  checks: { key: string; status: 'ok' | 'warning' | 'error'; detail: string }[]
}

export interface LocalRdpAccountInput {
  username: string
  password: string
  create: boolean
  grantAccess: boolean
}

export interface LocalRdpRequest {
  state: [undefined, LocalRdpState]
  mode: [{ mode: LocalRdpMode }, LocalRdpState]
  detect: [undefined, LocalRdpDetection]
  scan: [undefined, { accounts: LocalRdpAccount[] }]
  add: [LocalRdpAccountInput, LocalRdpState]
  unlock: [undefined, LocalRdpDetection]
  connect: [{ id: string }, LocalRdpState]
  disconnect: [{ id: string }, LocalRdpState]
}

export type LocalRdpAction = keyof LocalRdpRequest

export type LocalRdpInvoke = <A extends LocalRdpAction>(
  action: A,
  ...input: LocalRdpRequest[A][0] extends undefined ? [] : [LocalRdpRequest[A][0]]
) => Promise<LocalRdpRequest[A][1]>
