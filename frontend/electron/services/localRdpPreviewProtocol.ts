export type LocalRdpPreviewMode = 'mas' | 'manual'

export type LocalRdpPreviewViewport = {
  x: number
  y: number
  width: number
  height: number
  clientWidth: number
  clientHeight: number
}

export interface LocalRdpPreviewPreferences {
  language?: unknown
  themeMode?: unknown
  themeColor?: unknown
  resolution?: unknown
  minimizeToTray?: boolean
}

export type PreviewPrompt = {
  id: string
  kind: 'close' | 'takeover' | 'failure'
  activeTasks?: boolean
  pendingTasks?: boolean
  activeTaskNames?: string[]
}
export type PreviewPromptEvent = PreviewPrompt | { kind: 'dismiss'; id: string }
export type PreviewAnswer = 'cancel' | 'detach' | 'logoff' | 'takeover'

export interface LocalRdpPreviewState {
  size?: [number, number]
  mode?: LocalRdpPreviewMode
  locale: string
  themeMode: 'system' | 'light' | 'dark'
  themeColor: string
  labels: {
    controlMas: string
    controlManual: string
    dialog: (typeof import('./localRdpMessages.json'))['zh-CN']['previewDialog']
    controlFailed: string
    logoffChannel: string
    activeHint: string
    pendingHint: string
    logoffWarning: string
    switchToMas: string
    switchToManual: string
    runOnce: string
    disconnect: string
    chooseTask: string
    cancel: string
    taskFailed: string
    taskErrors: Record<string, string>
    channelConnected: string
    channelIdle: string
    detecting: string
  }
}

export type LocalRdpPreviewTarget = { value: string; label: string }

export interface LocalRdpPreviewBridge {
  state: () => Promise<LocalRdpPreviewState>
  bounds: (viewport: LocalRdpPreviewViewport) => Promise<void>
  onPrompt: (callback: (prompt: PreviewPromptEvent) => void) => () => void
  answer: (id: string, choice: PreviewAnswer) => Promise<void>
  control: (mode: LocalRdpPreviewMode) => Promise<LocalRdpPreviewMode | undefined>
  tasks: () => Promise<LocalRdpPreviewTarget[]>
  cancel: () => Promise<void>
  run: (target: string) => Promise<void>
  detach: () => Promise<void>
}
