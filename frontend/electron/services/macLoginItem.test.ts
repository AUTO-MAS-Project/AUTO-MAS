import type { App, LoginItemSettings } from 'electron'
import { describe, expect, it, vi } from 'vite-plus/test'
import { macLoginItem } from './macLoginItem'

describe('macOS login item', () => {
  it('reads system approval after each request and sends only macOS registration options', () => {
    let status: LoginItemSettings['status'] = 'not-registered'
    const app: Pick<App, 'getLoginItemSettings' | 'setLoginItemSettings'> = {
      getLoginItemSettings: () =>
        ({ status, openAtLogin: status === 'enabled' }) as LoginItemSettings,
      setLoginItemSettings: vi.fn(({ openAtLogin }) => {
        status = openAtLogin ? 'requires-approval' : 'not-registered'
      }),
    }
    expect(macLoginItem(app, 'read')).toBe('not-registered')
    expect(app.setLoginItemSettings).not.toHaveBeenCalled()
    expect(macLoginItem(app, 'enable')).toBe('requires-approval')
    expect(app.setLoginItemSettings).toHaveBeenCalledWith({ openAtLogin: true })
    status = 'enabled'
    expect(macLoginItem(app, 'read')).toBe('enabled')
    expect(macLoginItem(app, 'disable')).toBe('not-registered')
  })

  it('reports the system state when a write is denied, and detects unavailable reads', () => {
    const denied = () => {
      throw new Error('denied')
    }
    const app = {
      getLoginItemSettings: () => ({ status: 'not-registered' }) as LoginItemSettings,
      setLoginItemSettings: denied,
    }
    expect(macLoginItem(app, 'enable')).toBe('not-registered')
    expect(macLoginItem({ ...app, getLoginItemSettings: denied }, 'read')).toBe('unavailable')
  })
})
