import type { OverviewTarget } from '../../electron/services/gameOverviewProtocol'
import { beginAnalyticsOperation } from '@/utils/analytics'

type Change = 'desktop' | 'visibility'
interface PreviewStream {
  stop: () => void
  latest?: string | null
  expiry?: ReturnType<typeof setTimeout>
}

// 每次读帧都按本次挂载实际列出的对象查找来源。
export function openOverviewPanel(changed: (reason: Change) => void) {
  const api = window.electronAPI?.gameOverview
  const opened = beginAnalyticsOperation('game_overview_opened')
  let generation = 0
  let targets = new Map<string, OverviewTarget>()
  const streams = new Map<string, PreviewStream>()
  function stop(key: string) {
    const stream = streams.get(key)
    clearTimeout(stream?.expiry)
    stream?.stop()
    streams.delete(key)
  }
  function invalidate(reason: Change) {
    generation++
    for (const [key, target] of targets) {
      if (reason === 'desktop' && target.kind !== 'desktop') continue
      stop(key)
      targets.delete(key)
    }
    changed(reason)
  }
  const off = api?.onChanged(invalidate)
  const visibility = () => invalidate('visibility')
  document.addEventListener('visibilitychange', visibility)

  async function list() {
    const revision = ++generation
    const result = !document.hidden && api ? await api.targets() : undefined
    if (revision !== generation) return null
    const entries: OverviewTarget[] = [...(result?.devices ?? [])]
    if (result?.desktopId != null) entries.unshift({ kind: 'desktop', sessionId: result.desktopId })
    const next = new Map(
      entries.map(
        target =>
          [
            target.kind === 'desktop' ? 'desktop' : target.gameId + '/' + target.deviceId,
            target,
          ] as const
      )
    )
    for (const key of streams.keys()) {
      const target = next.get(key)
      const previous = targets.get(key)
      if (
        !target ||
        (target.kind === 'device' && !target.preview) ||
        (target.kind === 'desktop' &&
          previous?.kind === 'desktop' &&
          target.sessionId !== previous.sessionId)
      )
        stop(key)
    }
    targets = next
    const available = result?.available ?? false
    const failed = available && result?.devices === null
    opened.finish({ outcome: available ? (failed ? 'partial' : 'success') : 'unsupported' })
    return {
      available,
      failed,
      targets: [...targets].map(([key, target]) =>
        target.kind === 'desktop'
          ? { key, desktop: true, preview: true }
          : { key, name: target.name, installation: target.installation, preview: target.preview }
      ),
    }
  }

  return {
    async request(params: Record<string, unknown>) {
      if (params.method === 'list') return list()
      const key = params.key
      if (typeof key !== 'string') throw new Error('invalid_target')
      if (params.method === 'stop') {
        stop(key)
        return true
      }
      const target = targets.get(key)
      if (!api || !target || document.hidden) throw new Error('target_unavailable')
      if (params.method === 'show' && target.kind === 'desktop') {
        api.showDesktop()
        return true
      }
      if (params.method !== 'frame' || (target.kind === 'device' && !target.preview))
        throw new Error('invalid_request')
      let stream = streams.get(key)
      if (!stream) {
        const entry: PreviewStream = { stop: () => {} }
        entry.stop = api.watch(target, jpeg => {
          entry.latest = jpeg
        })
        stream = entry
        streams.set(key, stream)
      }
      // 面板意外导航或停止读取时，释放未显式归还的采集句柄。
      clearTimeout(stream.expiry)
      stream.expiry = setTimeout(() => stop(key), 5000)
      const latest = stream.latest
      delete stream.latest
      if (latest === undefined) return {}
      return { jpeg: latest ? Uint8Array.from(atob(latest), char => char.charCodeAt(0)) : null }
    },
    close() {
      generation++
      targets.clear()
      for (const key of streams.keys()) stop(key)
      off?.()
      document.removeEventListener('visibilitychange', visibility)
      opened.finish({ outcome: 'cancelled' })
    },
  }
}
