import { ref } from 'vue'
import { centerIconUrl } from '@/composables/satellite-config'
import type { SatelliteModuleStatus } from '@/composables/useSatelliteStatus'
import { getStatusKind, type CenterGlowMode } from './motion'
import { SatelliteScene, type SatelliteSceneModule } from './satelliteScene'

/** 状态、主题、尺寸变化后隔这么久重拍；连着变只拍最后一次 */
const STILL_REFRESH_DELAY = 400
/** 静态图定格的时刻，取一个卫星散得开、镜头摆正的瞬间 */
const STILL_TIME = 1_000_000

interface SatelliteStillOptions {
  getContainer: () => HTMLElement | null
  getModules: () => readonly SatelliteSceneModule[] | null
  getStatuses: () => ReadonlyMap<string, SatelliteModuleStatus>
  getCenterGlowMode: () => CenterGlowMode
  isDark: () => boolean
  /** 这次拍摄还该不该继续（卸载了、退出低性能模式了就不该） */
  isWanted: () => boolean
}

/**
 * 低性能模式的静态图：临时搭一个场景，定格画一帧导出成图片，随即销毁。
 * 页面上只留这张图，不跑动画、不占着 WebGL；状态、主题、尺寸变了再重拍一张。
 */
export function useSatelliteStill(options: SatelliteStillOptions) {
  const logger = window.electronAPI.getLogger('卫星动画')
  const image = ref<string | null>(null)
  let token = 0
  let renderedKey = ''
  let pendingKey = ''
  let timer: number | null = null

  function cancelScheduled(): void {
    if (timer === null) return
    window.clearTimeout(timer)
    timer = null
  }

  /** 拍一张；新的一次开始时，还没拍完的旧一次作废 */
  async function render(): Promise<void> {
    cancelScheduled()
    const container = options.getContainer()
    const modules = options.getModules()
    if (!container || !modules || !options.isWanted()) return
    const { clientWidth, clientHeight } = container
    if (!clientWidth || !clientHeight) return
    const dark = options.isDark()
    const glow = options.getCenterGlowMode()
    const statuses = options.getStatuses()
    // 静态图只跟实际可见内容有关。恢复窗口、重复的尺寸通知和无关脚本状态无需重建 WebGL。
    const key = JSON.stringify([
      clientWidth,
      clientHeight,
      window.devicePixelRatio,
      dark,
      glow,
      modules.map(m => [m.iconUrl, m.fallbackIconUrl, getStatusKind(statuses.get(m.key))]),
    ])
    if (pendingKey === key) return
    const current = ++token
    pendingKey = renderedKey === key ? '' : key
    if (!pendingKey) return
    const cancelled = () => current !== token || !options.isWanted()
    let still: SatelliteScene | undefined
    try {
      still = new SatelliteScene(container, { isDark: dark })
      if (!(await still.load(centerIconUrl, modules, cancelled))) return
      still.setStatuses(statuses)
      still.setCenterGlowMode(glow)
      still.skipAppear()
      const blob = await still.renderStill(STILL_TIME)
      if (cancelled()) return
      const previous = image.value
      image.value = URL.createObjectURL(blob)
      if (previous) URL.revokeObjectURL(previous)
      renderedKey = key
    } catch (err) {
      logger.warn(`生成卫星静态图失败: ${String(err)}`)
    } finally {
      still?.dispose()
      if (current === token) pendingKey = ''
    }
  }

  /** 稍后重拍；只在需要静态图的时候生效 */
  function schedule(): void {
    if (!options.isWanted()) return
    cancelScheduled()
    timer = window.setTimeout(() => {
      timer = null
      void render()
    }, STILL_REFRESH_DELAY)
  }

  /** 不要静态图了：作废还在拍的、清掉已有的 */
  function clear(): void {
    cancelScheduled()
    token += 1
    renderedKey = ''
    pendingKey = ''
    if (image.value) URL.revokeObjectURL(image.value)
    image.value = null
  }

  return { image, render, schedule, clear }
}
