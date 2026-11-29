export type OverviewTarget =
  | {
      kind: 'device'
      gameId: string
      deviceId: string
      installation: string
      name: string
      preview: boolean
    }
  | { kind: 'desktop'; sessionId: number }

export interface OverviewListing {
  devices: Extract<OverviewTarget, { kind: 'device' }>[] | null
  desktopId: number | null
  available: boolean
}

export interface GameOverviewApi {
  targets: () => Promise<OverviewListing>
  watch: (target: OverviewTarget, update: (jpeg: string | null) => void) => () => void
  onChanged: (callback: (reason: 'desktop' | 'visibility') => void) => () => void
  showDesktop: () => void
}
