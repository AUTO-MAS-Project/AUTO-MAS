import { ipcMain, type BrowserWindow } from 'electron'
import { setTimeout as delay } from 'node:timers/promises'
import { desktopSessionControlToken } from '../services/desktopSessionControl'
import type { OverviewTarget, OverviewListing } from '../services/gameOverviewProtocol'
import { getBackendOwnership } from '../services/instanceConfig'
import { getLocalApiEndpoint } from './initializationHandlers'
import { isApplicationWindowSender } from './analyticsHandlers'

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const frameLimit = 512 * 1024

function request(path: string, signal: AbortSignal, body?: object) {
  return fetch(getLocalApiEndpoint() + '/internal/game-overview/' + path, {
    method: 'POST',
    redirect: 'error',
    signal,
    headers: {
      'x-mas-desktop-session': desktopSessionControlToken,
      'content-type': 'application/json',
    },
    body: JSON.stringify(body),
  })
}

async function forwardFrames(
  response: Response,
  deliver: (frame: string) => void,
  signal: AbortSignal,
  received: () => void
) {
  if (!response.ok || !response.body) throw new Error('preview_unavailable')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = ''
  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read()
      if (done) return
      pending += decoder.decode(value, { stream: true })
      let end: number
      while ((end = pending.indexOf('\n')) >= 0) {
        if (end > frameLimit) throw new Error('invalid_frame')
        received()
        if (!signal.aborted) deliver(pending.slice(0, end))
        pending = pending.slice(end + 1)
      }
      if (pending.length > frameLimit) throw new Error('invalid_frame')
    }
  } finally {
    await reader.cancel().catch(() => undefined)
  }
}

export function registerGameOverview(
  getMainWindow: () => BrowserWindow | null,
  showDesktop: () => void
) {
  let desktopId: number | null = null
  const desktopStreams = new Set<AbortController>()
  const streams = new Set<AbortController>()
  let observed: BrowserWindow | null = null
  function visible() {
    const window = getMainWindow()
    if (!window || window.isDestroyed()) return false
    if (window !== observed) {
      observed = window
      const changed = () => {
        if (!window.isVisible() || window.isMinimized()) {
          for (const stream of streams) stream.abort()
        }
        if (!window.webContents.isDestroyed())
          window.webContents.send('game-overview:changed', 'visibility')
      }
      window.on('hide', changed)
      window.on('minimize', changed)
      window.on('show', changed)
      window.on('restore', changed)
    }
    return window.isVisible() && !window.isMinimized()
  }
  const trusted = (event: Parameters<typeof isApplicationWindowSender>[0]) =>
    isApplicationWindowSender(event, getMainWindow(), { allowDevelopment: true })

  const supported = () => process.platform === 'win32' && getBackendOwnership() === 'owned'
  ipcMain.handle('game-overview:targets', async (event): Promise<OverviewListing> => {
    if (!trusted(event)) throw new Error('entry_unavailable')
    if (!supported()) return { devices: null, desktopId: null, available: false }
    if (!visible()) return { devices: [], desktopId: null, available: true }
    try {
      const response = await request('targets', AbortSignal.timeout(15000))
      if (!response.ok) throw new Error('overview_unavailable')
      const devices = (await response.json()) as Omit<
        Extract<OverviewTarget, { kind: 'device' }>,
        'kind'
      >[]
      return {
        devices: devices.map(device => ({ ...device, kind: 'device' })),
        desktopId,
        available: true,
      }
    } catch {
      return { devices: null, desktopId, available: true }
    }
  })
  ipcMain.on('game-overview:show-desktop', event => {
    if (trusted(event) && desktopId !== null) showDesktop()
  })
  ipcMain.on('game-overview:watch', (event, target: OverviewTarget | null) => {
    const port = event.ports[0]
    if (!port) return
    if (!trusted(event) || !supported() || !visible() || !target) {
      port.close()
      return
    }
    const desktop = target.kind === 'desktop'
    if (
      desktop
        ? desktopId === null || target.sessionId !== desktopId
        : target.kind !== 'device' || !uuid.test(target.gameId) || !uuid.test(target.deviceId)
    ) {
      port.postMessage(null)
      port.close()
      return
    }
    const controller = new AbortController()
    streams.add(controller)
    if (desktop) desktopStreams.add(controller)
    const stop = () => controller.abort()
    // 渲染进程暂时忙时，只保留最新帧，避免 MessagePort 累积旧画面。
    let ready = true
    let latest: string | null | undefined
    const deliver = (frame: string | null) => {
      if (controller.signal.aborted) return
      if (!ready) {
        latest = frame
        return
      }
      ready = false
      latest = undefined
      port.postMessage(frame)
    }
    port.on('message', ({ data }) => {
      if (data !== 'next') return
      ready = true
      if (latest !== undefined) deliver(latest)
    })
    port.on('close', stop)
    port.start()
    const run = async () => {
      try {
        while (!controller.signal.aborted) {
          const stale = new AbortController()
          const signal = AbortSignal.any([controller.signal, stale.signal])
          let timeout = setTimeout(() => stale.abort(), 12000)
          const received = () => {
            clearTimeout(timeout)
            timeout = setTimeout(() => stale.abort(), 6000)
          }
          try {
            const response = await request(
              desktop ? 'desktop' : 'device',
              signal,
              desktop
                ? { sessionId: target.sessionId }
                : { gameId: target.gameId, deviceId: target.deviceId }
            )
            await forwardFrames(response, deliver, signal, received)
          } catch {
            if (controller.signal.aborted) break
          } finally {
            clearTimeout(timeout)
          }
          if (!controller.signal.aborted) {
            deliver(null)
            await delay(3000, undefined, { signal: controller.signal }).catch(() => undefined)
          }
        }
      } finally {
        streams.delete(controller)
        desktopStreams.delete(controller)
        port.close()
      }
    }
    void run()
  })
  return (sessionId: number | null) => {
    if (sessionId === desktopId) return
    desktopId = sessionId
    for (const stream of desktopStreams) stream.abort()
    const window = getMainWindow()
    if (window && !window.isDestroyed()) window.webContents.send('game-overview:changed', 'desktop')
  }
}
