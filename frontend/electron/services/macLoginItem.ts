import type { App } from 'electron'
import { createInterface } from 'node:readline'
import type { Duplex } from 'node:stream'

export type MacLoginItemState =
  | 'enabled'
  | 'not-registered'
  | 'requires-approval'
  | 'not-found'
  | 'unavailable'

export function macLoginItem(
  app: Pick<App, 'getLoginItemSettings' | 'setLoginItemSettings'>,
  action: string
): MacLoginItemState {
  if (action !== 'read' && action !== 'enable' && action !== 'disable') return 'unavailable'
  try {
    if (action !== 'read') app.setLoginItemSettings({ openAtLogin: action === 'enable' })
  } catch {
    // Service Management may refuse registration; the readback below is authoritative.
  }
  try {
    const result = app.getLoginItemSettings()
    return result.status ?? (result.openAtLogin ? 'enabled' : 'not-registered')
  } catch {
    return 'unavailable'
  }
}

/** Only the owned backend inherits this socket. One correlated reply per request. */
export function serveMacLoginItems(pipe: Duplex, handle: (action: string) => MacLoginItemState) {
  pipe.on('error', () => {})
  const lines = createInterface({ input: pipe })
  lines.on('line', line => {
    const match = /^([0-9a-f]{32}) (read|enable|disable)$/.exec(line)
    if (match && !pipe.destroyed) pipe.write(`${match[1]} ${handle(match[2])}\n`)
  })
}
