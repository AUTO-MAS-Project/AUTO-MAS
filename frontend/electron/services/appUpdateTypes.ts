import type {
  OnlinePluginPreview,
  PluginConflictReport,
  StartupPlan,
} from './runtime/pluginConflictReport'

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
export type UpgradePlan = StartupPlan & { taskCount: number | null; hasBackgroundWork?: boolean }

export interface AppUpdateSnapshot {
  status:
    | 'idle'
    | 'downloading'
    | 'switchingSource'
    | 'completed'
    | 'failed'
    | 'cancelled'
    | 'confirming'
    | 'preparing'
    | 'installing'
  plan?: UpgradePlan
  restartRequired?: boolean
  preflightFailed?: boolean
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
  type: 'progress' | 'downloaded' | 'completed' | 'failed' | 'cancelled'
  snapshot: AppUpdateSnapshot
}
