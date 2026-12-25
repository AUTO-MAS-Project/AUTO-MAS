import '@/platform/runtime/browserDevElectronAPI'
import '@/shared/styles/remoteWeb.css'
import { applyHostMeta } from '@/platform/runtime/hostTime'
import { installRemoteSessionGuard } from '@/platform/runtime/remoteSession'

type IdleWindow = Window & {
  requestIdleCallback?: (callback: () => void, options?: { timeout: number }) => number
}

const PREFETCH_CONCURRENCY = 3

function whenIdle(): Promise<void> {
  const idleWindow = window as IdleWindow
  return new Promise(resolve => {
    if (idleWindow.requestIdleCallback)
      idleWindow.requestIdleCallback(() => resolve(), { timeout: 3000 })
    else window.setTimeout(resolve, 1000)
  })
}

// Remote links are often slow and high latency. Once the first page is ready, load
// every lazily imported page in the background so switching pages later only waits
// for its API calls instead of a chain of chunk downloads.
async function prefetchRoutePages(): Promise<void> {
  const { default: router } = await import('./app/router/index.ts')
  await router.isReady()
  await whenIdle()

  const loaders = new Set<() => unknown>()
  for (const route of router.getRoutes()) {
    for (const component of Object.values(route.components ?? {})) {
      // Lazy route components are loader functions; resolved components are objects.
      if (typeof component === 'function') loaders.add(component as () => unknown)
    }
  }

  const queue = [...loaders]
  const worker = async () => {
    for (let loader = queue.shift(); loader; loader = queue.shift()) {
      try {
        const result = loader()
        if (result instanceof Promise) await result
      } catch {
        // A page that fails to prefetch is loaded again when the user opens it.
      }
    }
  }
  await Promise.all(Array.from({ length: PREFETCH_CONCURRENCY }, worker))
}

// Schedules and history follow the host clock, which may be in another time zone.
// A slow network must not keep the page blank: the WebSocket handshake reads the
// same metadata again and fills the offset in later.
const HOST_ZONE_TIMEOUT_MS = 5000

async function loadHostZone(): Promise<void> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), HOST_ZONE_TIMEOUT_MS)
  try {
    const response = await fetch('/api/core/ws_meta', {
      cache: 'no-store',
      signal: controller.signal,
    })
    if (response.ok) applyHostMeta(await response.json())
  } catch {
    // Without the host offset times fall back to the browser's zone for now.
  } finally {
    window.clearTimeout(timer)
  }
}

// Install the browser bridge before evaluating application chunks that read it.
installRemoteSessionGuard()
void loadHostZone()
  .then(() => import('./main'))
  .then(() => prefetchRoutePages())
