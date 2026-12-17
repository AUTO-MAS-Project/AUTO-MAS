import type { OnlinePluginPreview, PluginConflictReport } from './runtime/pluginConflictReport'

type ChangelogData = Record<string, Record<string, string[]>>

export interface AppUpdateCheck {
  code: number
  message: string
  if_need_update: boolean
  latest_version: string
  update_info: ChangelogData
}
export interface AppUpdateSettings {
  forceCheck?: boolean
  currentVersion: string
  settings: {
    Source?: string | null
    Channel?: string | null
    MirrorChyanCDK?: string | null
    ProxyAddress?: string | null
  }
}
export type UpgradePolicy = 'wait' | 'stop'

export interface UpgradeConfirmation {
  operationId: string
  revision: string
  policy: UpgradePolicy
}

export interface UpgradeTasks {
  instanceId: string
  creatingCount: number
  runningCount: number
  finishingCount: number
  activeTriggerCount: number
  activeCommunitySignCount: number
}

export interface UpgradeReview {
  operationId: string
  revision: string
  originAppVersion: string
  appVersion: string
  sdkVersion: string
  pythonVersion: string
  tasks: UpgradeTasks
  changes: {
    packageName: string
    displayName: string
    installedVersion: string | null
    version: string | null
    affectedData: { scripts: number; plans: number; games: number }
  }[]
  policy?: UpgradePolicy
}

export interface UpgradePreparationState {
  phase: 'sealing' | 'preparing' | 'closing' | 'launching' | 'resuming'
  download: 'pending' | 'downloading' | 'switchingSource' | 'verified'
  environmentReady: boolean
  drained: boolean
  stopping: boolean
}

export interface AppUpdateSnapshot {
  preparation?: UpgradePreparationState
  status:
    | 'idle'
    | 'prechecking'
    | 'awaiting_confirmation'
    | 'confirmed'
    | 'downloading'
    | 'switchingSource'
    | 'completed'
    | 'failed'
    | 'cancelled'
  review?: UpgradeReview
  version: string | null
  source: string | null
  downloaded_size: number
  file_size: number
  speed: number
  file: string | null
  message: string | null
  conflictReport?: PluginConflictReport
  conflictPreview?: OnlinePluginPreview
}
export interface AppUpdateEvent {
  type: 'preview' | 'progress' | 'completed' | 'failed' | 'cancelled' | 'backend-repair'
  snapshot: AppUpdateSnapshot
}
