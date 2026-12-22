import type { ExecutionSessionOption } from '@/api'

/** Use the same bounded reason messages wherever execution sessions are selected. */
export function executionSessionOptionLabel(
  label: string,
  option: Pick<ExecutionSessionOption, 'disabled' | 'disabled_reason'> & { value: unknown },
  translate: (key: string) => string
) {
  if (option.disabled_reason)
    return `${label} · ${translate(`bootstrap.desktopSession.optionDisabledReason.${option.disabled_reason}`)}`
  // The host lists candidates; the actual account, session and device are checked at launch.
  return !option.disabled && option.value !== 'main' && option.value !== 'inherit'
    ? `${label} · ${translate('bootstrap.desktopSession.runtimeCheckHint')}`
    : label
}
