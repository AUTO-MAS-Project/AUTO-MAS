import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import * as THREE from 'three'
import {
  createHologram,
  createHologramGeometry,
  createHologramIcon,
  replaceHologramIcon,
} from './hologram'
import { enableIconBlend, replaceCardTexture } from './iconBlend'
import { createCanvasTexture, replaceCenterTexture } from './sceneParts'
import { useSatelliteStill } from './useSatelliteStill'
import { SatelliteScene } from './satelliteScene'
import { SatelliteScene as ClassicScene } from '../satellite-classic/satelliteScene'

vi.mock('@/host/i18n', () => ({ translate: (key: string) => key }))
vi.mock('three', async importOriginal => ({
  ...(await importOriginal<typeof THREE>()),
  WebGLRenderer: class {
    domElement = {
      style: {},
      setAttribute: vi.fn(),
      remove: vi.fn(),
      toBlob: (give: (blob: Blob) => void) => give(new Blob()),
    }
    render = vi.fn()
    setClearColor = vi.fn()
    setDrawingBufferSize = vi.fn()
    getPixelRatio = () => 1
    dispose = vi.fn()
    forceContextLoss = vi.fn()
  },
}))

const gradient = () => ({ addColorStop: vi.fn() })
function canvas(width = 64, height = 64) {
  const context = {
    createLinearGradient: gradient,
    createRadialGradient: gradient,
    getImageData: (_x: number, _y: number, w: number, h: number) => ({
      data: new Uint8ClampedArray(w * h * 4),
    }),
    fillRect: vi.fn(),
    drawImage: vi.fn(),
    translate: vi.fn(),
    rotate: vi.fn(),
    save: vi.fn(),
    restore: vi.fn(),
    beginPath: vi.fn(),
    closePath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    fill: vi.fn(),
  }
  return { width, height, getContext: () => context } as unknown as HTMLCanvasElement
}

beforeEach(() => {
  vi.stubGlobal('document', { createElement: () => canvas() })
  vi.stubGlobal('window', { devicePixelRatio: 1 })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function watchDispose(texture: THREE.Texture) {
  const listener = vi.fn()
  texture.addEventListener('dispose', listener)
  return listener
}

it('星系替换共享图标时两个着色器通道都取得新贴图、轮廓和比例', () => {
  const image = createHologramIcon(canvas())
  const { uniforms } = createHologram(image, createHologramGeometry())
  const textureDisposed = watchDispose(image.textureMap)
  const contourDisposed = watchDispose(image.contour)
  const previous = image.contour
  const next = canvas(160, 80)
  replaceHologramIcon(image, next)
  expect(uniforms.primary.value.textureMap.image).toBe(next)
  expect(uniforms.secondary.value.contour).not.toBe(previous)
  expect(image.ratio.y).toBe(image.ratio.x * 2)
  expect(textureDisposed).toHaveBeenCalledOnce()
  expect(contourDisposed).toHaveBeenCalledOnce()
})

it('经典场景只替换实际引用旧贴图的主次通道', () => {
  const icon = { texture: createCanvasTexture(canvas()) }
  const other = createCanvasTexture(canvas())
  const disposed = watchDispose(icon.texture)
  const primary = new THREE.MeshBasicMaterial({ map: icon.texture })
  const secondary = new THREE.MeshBasicMaterial({ map: other })
  const blend = enableIconBlend(secondary)
  blend.secondaryMap.value = icon.texture
  const next = createCanvasTexture(canvas(90))
  replaceCardTexture(
    icon,
    [
      { card: { material: primary }, blend: null },
      { card: { material: secondary }, blend },
    ],
    next
  )
  expect(primary.map).toBe(next)
  expect(secondary.map).toBe(other)
  expect(blend.secondaryMap.value).toBe(next)
  expect(icon.texture).toBe(next)
  expect(disposed).toHaveBeenCalledOnce()
})

it.each([true, false])('中心图标按当前炫彩模式 %s 从新画布重建并释放旧图', rainbow => {
  const map = createCanvasTexture(canvas())
  const disposed = watchDispose(map)
  const material = new THREE.MeshBasicMaterial({ map })
  const next = canvas(140, 110)
  const result = replaceCenterTexture(material, next, rainbow)
  expect(!!result).toBe(rainbow)
  expect(material.map?.image).toBe(result?.canvas ?? next)
  expect(material.map?.image).toMatchObject({ width: 140, height: 110 })
  expect(disposed).toHaveBeenCalledOnce()
})

it('炫彩画布创建失败时使用恢复后的新原图', () => {
  vi.stubGlobal('document', { createElement: () => ({ getContext: () => null }) })
  const material = new THREE.MeshBasicMaterial({ map: createCanvasTexture(canvas()) })
  const next = canvas()
  expect(replaceCenterTexture(material, next, true)).toBeNull()
  expect(material.map?.image).toBe(next)
})

it.each([SatelliteScene, ClassicScene])(
  '场景恢复后请求补帧，销毁后忽略已排队的恢复',
  async Scene => {
    vi.useFakeTimers()
    const requests: HTMLImageElement[] = []
    vi.stubGlobal(
      'Image',
      class {
        naturalWidth = 100
        naturalHeight = 100
        constructor() {
          requests.push(this as unknown as HTMLImageElement)
        }
      }
    )
    const host = {
      clientWidth: 800,
      clientHeight: 420,
      appendChild: vi.fn(),
    } as unknown as HTMLElement
    const scene = new Scene(host, { isDark: false, lowPerformance: false })
    const onTextureRecovered = vi.fn()
    const loaded = scene.load(
      'center.ico',
      [{ key: 'game', game: 'game', label: 'Game', iconUrl: 'game.png' }],
      { onTextureRecovered }
    )
    await vi.advanceTimersByTimeAsync(5000)
    expect(await loaded).toBe(true)
    requests[1].onload?.(new Event('load'))
    await vi.advanceTimersByTimeAsync(0)
    expect(onTextureRecovered).toHaveBeenCalledOnce()
    requests[0].onload?.(new Event('load'))
    scene.dispose()
    await vi.advanceTimersByTimeAsync(0)
    expect(onTextureRecovered).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  }
)

function setupStill(isWanted = () => true) {
  vi.useFakeTimers()
  vi.stubGlobal('window', {
    devicePixelRatio: 1,
    setTimeout,
    clearTimeout,
    electronAPI: { getLogger: () => ({ warn: vi.fn() }) },
  })
  vi.stubGlobal('Image', class {})
  const host = {
    clientWidth: 800,
    clientHeight: 420,
    appendChild: vi.fn(),
  } as unknown as HTMLElement
  const still = useSatelliteStill({
    getContainer: () => host,
    getModules: () => [{ key: 'game', game: 'game', label: 'Game', iconUrl: 'game.png' }],
    getStatuses: () => new Map(),
    getCenterGlowMode: () => 0x6ce08a,
    isDark: () => false,
    isWanted,
  })
  return { host, still }
}

it('重拍中切后台不消耗机会，恢复可见后只完成一次重拍', async () => {
  let visible = true
  const { still } = setupStill(() => visible)
  const first = still.render()
  await vi.advanceTimersByTimeAsync(5000)
  await first
  const initial = still.image.value
  expect(initial).toBeTruthy()
  await vi.advanceTimersByTimeAsync(3000)
  visible = false
  await vi.advanceTimersByTimeAsync(5000)
  expect(still.image.value).toBe(initial)

  visible = true
  still.schedule()
  await vi.advanceTimersByTimeAsync(5400)
  const replacement = still.image.value
  expect(replacement).toBeTruthy()
  expect(replacement).not.toBe(initial)
  still.schedule()
  await vi.advanceTimersByTimeAsync(10000)
  expect(still.image.value).toBe(replacement)
  expect(vi.getTimerCount()).toBe(0)
  still.clear()
})

it('静态灰图同一内容只重拍一次，清除时取消新内容的在途加载', async () => {
  const { host, still } = setupStill()
  const first = still.render()
  await vi.advanceTimersByTimeAsync(5000)
  await first
  const initial = still.image.value
  expect(initial).toBeTruthy()
  await vi.advanceTimersByTimeAsync(8000)
  expect(still.image.value).not.toBe(initial)
  expect(vi.getTimerCount()).toBe(0)
  still.schedule()
  await vi.advanceTimersByTimeAsync(1000)
  expect(vi.getTimerCount()).toBe(0)
  Object.assign(host, { clientWidth: 900 })
  const next = still.render()
  still.clear()
  await next
  expect(still.image.value).toBeNull()
  expect(vi.getTimerCount()).toBe(0)
})
