import type { ExecutionSessionOption } from '@/api'

/** Use the same bounded reason messages wherever execution sessions are selected. */
export function executionSessionOptionLabel(
  label: string,
  reason: ExecutionSessionOption['disabled_reason'] | undefined,
  translate: (key: string) => string
) {
  return reason == null
    ? label
    : `${label} · ${translate(`bootstrap.desktopSession.optionDisabledReason.${reason}`)}`
}
