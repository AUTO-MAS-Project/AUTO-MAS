import { getLogger } from './logger'

const reason = {
  quit: 'session_app_transition',
  admission: 'session_app_transition',
  close: 'session_preview_closing',
  start: 'session_start_pending',
  environment: 'session_environment_pending',
  mode: 'session_mode_unavailable',
  unknown: 'busy',
} as const

/** Log only enumerated admission states; never take identity or provider error text. */
export function desktopSessionBlock(
  source: 'preview' | 'service' | 'host',
  blockedBy: keyof typeof reason
): string {
  getLogger('桌面分身').info(`preview start blocked: source=${source} reason=${blockedBy}`)
  return reason[blockedBy]
}
