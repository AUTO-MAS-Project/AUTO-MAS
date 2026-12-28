export function localRdpErrorText(error: unknown, fallback: string, t: (key: string) => string) {
  const raw = error instanceof Error ? error.message : String(error)
  const detail = raw.replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, '').trim()
  const code = /^FreeRDP 0x00020014$/i.test(detail) ? 'local_preview_logon_failed' : detail
  if (/^[a-z][a-z0-9_]+$/.test(code)) {
    const key = `bootstrap.localRdp.errors.${code}`
    const translated = t(key)
    return translated !== key ? translated : fallback
  }
  return detail || fallback
}
