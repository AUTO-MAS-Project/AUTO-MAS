import '@/utils/browserDevElectronAPI'
import '@/styles/remoteWeb.css'
import { setHostUtcOffset } from '@/utils/hostTime'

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
  const { default: router } = await import('./router/index.ts')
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
async function loadHostZone(): Promise<void> {
  try {
    const meta = await (await fetch('/api/core/ws_meta')).json()
    if (Number.isInteger(meta.hostUtcOffsetMinutes)) setHostUtcOffset(meta.hostUtcOffsetMinutes)
  } catch {
    // Without the host offset times fall back to the browser's zone.
  }
}

// Install the browser bridge before evaluating application chunks that read it.
void loadHostZone()
  .then(() => import('./main'))
  .then(() => prefetchRoutePages())
