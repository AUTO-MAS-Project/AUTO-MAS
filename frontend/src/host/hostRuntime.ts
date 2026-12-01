import type { Component } from 'vue'

declare global {
  var __AUTO_MAS_PLUGIN_MODULE__: unknown
}

const moduleCache = new Map<string, Component>()
const styleRefCounts = new Map<string, { count: number; el: HTMLLinkElement }>()
let loadQueue: Promise<unknown> = Promise.resolve()

function unwrapModuleExport(exported: unknown): Component | null {
  if (!exported) return null
  if (typeof exported === 'function') return exported as Component
  if (typeof exported === 'object') {
    const record = exported as Record<string, unknown>
    const candidate = record.default ?? exported
    if (candidate && (typeof candidate === 'object' || typeof candidate === 'function')) {
      return candidate as Component
    }
  }
  return null
}

export function loadPluginPanelComponent(scriptUrl: string): Promise<Component> {
  const cached = moduleCache.get(scriptUrl)
  if (cached) return Promise.resolve(cached)

  const task = loadQueue.then(
    () =>
      new Promise<Component>((resolve, reject) => {
        const hit = moduleCache.get(scriptUrl)
        if (hit) {
          resolve(hit)
          return
        }
        if (typeof document === 'undefined') {
          reject(new Error('Plugin panel loading requires a browser DOM'))
          return
        }
        globalThis.__AUTO_MAS_PLUGIN_MODULE__ = undefined

        const script = document.createElement('script')
        script.src = scriptUrl
        script.async = false
        script.dataset.pluginUiScript = scriptUrl
        script.onload = () => {
          const component = unwrapModuleExport(globalThis.__AUTO_MAS_PLUGIN_MODULE__)
          globalThis.__AUTO_MAS_PLUGIN_MODULE__ = undefined
          script.remove()
          if (!component) {
            reject(new Error(`Plugin panel module did not export a Vue component: ${scriptUrl}`))
            return
          }
          moduleCache.set(scriptUrl, component)
          resolve(component)
        }
        script.onerror = () => {
          globalThis.__AUTO_MAS_PLUGIN_MODULE__ = undefined
          script.remove()
          reject(new Error(`Failed to load plugin panel script: ${scriptUrl}`))
        }
        document.head.appendChild(script)
      })
  )

  loadQueue = task.catch(() => undefined)
  return task
}

export function acquirePluginStyles(urls: string[]): () => void {
  if (typeof document === 'undefined' || !urls.length) return () => undefined
  const unique = Array.from(new Set(urls))
  for (const url of unique) {
    const existing = styleRefCounts.get(url)
    if (existing) {
      existing.count++
      continue
    }
    const el = document.createElement('link')
    el.rel = 'stylesheet'
    el.href = url
    el.dataset.pluginUiStyle = url
    document.head.appendChild(el)
    styleRefCounts.set(url, { count: 1, el })
  }
  let released = false
  return () => {
    if (released) return
    released = true
    for (const url of unique) {
      const entry = styleRefCounts.get(url)
      if (!entry) continue
      entry.count--
      if (entry.count <= 0) {
        entry.el.remove()
        styleRefCounts.delete(url)
      }
    }
  }
}

export function resetPluginHostRuntimeCacheForTest() {
  moduleCache.clear()
  for (const entry of styleRefCounts.values()) entry.el.remove()
  styleRefCounts.clear()
}
