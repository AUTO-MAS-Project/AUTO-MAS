import * as THREE from 'three'
import { watchEffect, type WatchStopHandle } from 'vue'
import { translate as t } from '@/core/i18n'
import type { SatelliteModuleStatus } from '@/modules/home/useSatelliteStatus'

import { loadSceneImages } from '../satellite/iconLoader'
import type { RainbowIcon } from '../satellite/centerRainbow'
import {
  applyGlow,
  createCanvasTexture,
  createGlowSprite,
  disposeObject,
  replaceCenterTexture,
  resizeRenderer,
} from '../satellite/sceneParts'
import { createGlowTexture } from '../satellite/textures'
import {
  CENTER_PRESS_SCALE_X,
  CENTER_PRESS_SCALE_Y,
  SATELLITE_COLORS,
  SATELLITE_CONFIG as C,
} from './config'
import { OrbitPulses } from '../satellite/orbitPulses'
import { createOrbitLine, getDrawWidth, setOrbitPosition } from './orbitVisuals'
import { getOrbitIcon } from '../satellite/orbitLayout'
import { getStatusKind, type StatusKind } from '../satellite/motion'
import { StatusGlows } from '../satellite/statusGlows'
import { enableIconBlend, replaceCardTexture } from '../satellite/iconBlend'
import {
  getAppearDuration,
  getAppearProgress,
  CAMERA_DISTANCE,
  getCameraFov,
  getCenterGlow,
  getOrbitLayout,
  type CenterGlowMode,
} from './motion'

// ==================== 类型定义 ====================

type CardMesh = THREE.Mesh<THREE.PlaneGeometry, THREE.MeshBasicMaterial>

interface Satellite {
  card: CardMesh
  baseAngle: number
  plane: THREE.Quaternion
  iconIndex: number
  secondaryIndex: number
  blend: ReturnType<typeof enableIconBlend> | null
}

export interface SatelliteSceneModule {
  key: string
  game: string
  iconUrl: string
  /** iconUrl 加载不出来时换用的图标（资源加载失败时使用） */
  fallbackIconUrl?: string
}

/** 指针下是什么：中心图标、第几颗卫星，或者什么都没点到 */
export type SatellitePick = 'center' | number | null

// ==================== 资源 ====================

/** 一张正对镜头的图标卡片；入场前是透明、缩到几乎看不见的 */
function createCard(geometry: THREE.PlaneGeometry, map: THREE.CanvasTexture): CardMesh {
  const card = new THREE.Mesh(
    geometry,
    new THREE.MeshBasicMaterial({ map, transparent: true, opacity: 0 })
  )
  card.scale.set(0.01, 0.01, 0.01)
  return card
}

function getPixelRatio(lowPerformance: boolean): number {
  return Math.min(window.devicePixelRatio || 1, lowPerformance ? 1 : 2)
}

function setCardAppear(card: CardMesh, progress: number): void {
  card.material.opacity = progress
  card.scale.set(progress, progress, progress)
}

// ==================== 场景 ====================

/**
 * 主页卫星的 three.js 场景：中心图标、绕着它转的脚本卫星、轨道线和状态光晕。
 *
 * 画面分三层，自下而上是光晕、轨道、卡片——轨道永远压在卫星下面是设计。三层画在同一块
 * 画布上，透明卡片按视距从远到近混合，不需要深度缓冲。
 */
export class SatelliteScene {
  private readonly host: HTMLElement
  private lowPerformance: boolean
  private dark = false
  private pulses: OrbitPulses | null = null
  private readonly renderer: THREE.WebGLRenderer
  private readonly camera: THREE.PerspectiveCamera
  private readonly scene = new THREE.Scene()
  private readonly glowLayer = new THREE.Group()
  private readonly orbitMaterial = new THREE.MeshBasicMaterial({
    side: THREE.DoubleSide,
    forceSinglePass: true,
    transparent: true,
    vertexColors: true,
    depthWrite: false,
  })
  private icons: { key: string; texture: THREE.CanvasTexture; kind: StatusKind }[] = []
  private lastOrbitFrame: number | null = null
  private orbitElapsed = 0
  private readonly blendState = { primary: 0, secondary: 0, weight: 0 }
  private readonly glowTexture = createGlowTexture()
  private readonly glows = new StatusGlows(
    this.glowLayer,
    this.glowTexture,
    C.satelliteCardSize * C.glowSizeMultiplier,
    { scheduled: C.activityGlowZOffset, failed: C.errorGlowZOffset }
  )

  private satellites: Satellite[] = []
  private centerCard: CardMesh | null = null
  private centerGlow: THREE.Sprite | null = null
  /** 中心图标原图；炫彩版以它为底，关掉炫彩时也从它还原，不用重新加载 */
  private centerIconCanvas: HTMLCanvasElement | null = null
  private centerRainbow: RainbowIcon | null = null
  private stopLabelWatch: WatchStopHandle | null = null
  private centerGlowMode: CenterGlowMode = 'green'
  private centerPressed = false
  private centerScaleX = 1
  private centerScaleY = 1
  /** 入场动画的起点；null 表示不在入场中 */
  private appearStartedAt: number | null = null

  private readonly loading = new AbortController()
  private disposed = false

  constructor(host: HTMLElement, options: { lowPerformance: boolean; isDark: boolean }) {
    this.host = host
    this.lowPerformance = options.lowPerformance
    // 光晕整组排在前面；同一组内轨道先画，卡片仍按深度排序。
    this.glowLayer.renderOrder = -1
    this.glowLayer.visible = !this.lowPerformance
    this.scene.add(this.glowLayer)

    const height = this.getDrawHeight()
    const aspect = getDrawWidth(host.clientWidth) / height
    this.camera = new THREE.PerspectiveCamera(getCameraFov(aspect), aspect, 1, CAMERA_DISTANCE * 2)
    this.camera.position.z = CAMERA_DISTANCE
    this.renderer = this.createRenderer()

    this.setDark(options.isDark)
  }

  /** 加载中心图标和各卫星的图片；加载期间销毁场景会取消请求并返回 false */
  async load(
    centerIconUrl: string,
    modules: readonly SatelliteSceneModule[],
    {
      onTextureRecovered,
      enableRecovery = true,
    }: { onTextureRecovered?: () => void; enableRecovery?: boolean } = {}
  ): Promise<boolean> {
    const loaded = await loadSceneImages(centerIconUrl, modules, 160, {
      signal: this.loading.signal,
      enableRecovery,
    })
    if (!loaded || this.disposed) return false
    const [core, ...icons] = loaded

    this.centerCard = createCard(
      new THREE.PlaneGeometry(C.centerCardSize, C.centerCardSize),
      createCanvasTexture(core.canvas)
    )
    this.centerIconCanvas = core.canvas
    this.scene.add(this.centerCard)
    this.centerGlow = createGlowSprite(this.glowTexture, 0)
    this.glowLayer.add(this.centerGlow)

    const { rolls, slots } = getOrbitLayout(modules.length)
    const planes = rolls.map(roll => {
      const plane = new THREE.Quaternion().setFromEuler(
        new THREE.Euler(C.orbitElevation, 0, THREE.MathUtils.degToRad(roll), 'ZXY')
      )
      const line = createOrbitLine(plane, this.orbitMaterial)
      line.renderOrder = -1
      this.scene.add(line)
      return plane
    })
    this.icons = icons.map(({ canvas }, i) => ({
      key: modules[i].key,
      kind: 'idle',
      texture: createCanvasTexture(canvas),
    }))
    const geometry = new THREE.PlaneGeometry(C.satelliteCardSize, C.satelliteCardSize)
    this.satellites = slots.map(({ ring, baseAngle }, index) => {
      const card = createCard(geometry, this.icons[index].texture)
      this.scene.add(card)
      return {
        iconIndex: index,
        secondaryIndex: index,
        blend: modules.length > slots.length ? enableIconBlend(card.material) : null,
        card,
        baseAngle,
        plane: planes[ring],
      }
    })
    core.onRecovered = canvas => {
      if (this.disposed || !this.centerCard) return
      this.centerIconCanvas = canvas
      this.centerRainbow = replaceCenterTexture(
        this.centerCard.material,
        canvas,
        this.isCenterRainbow
      )
      onTextureRecovered?.()
    }
    icons.forEach((slot, i) => {
      slot.onRecovered = canvas => {
        if (this.disposed) return
        replaceCardTexture(this.icons[i], this.satellites, createCanvasTexture(canvas))
        onTextureRecovered?.()
      }
    })
    this.resize()
    return true
  }

  // ==================== 状态 ====================

  setDark(isDark: boolean): void {
    this.dark = isDark
    this.orbitMaterial.color.setHex(
      isDark ? SATELLITE_COLORS.orbitDark : SATELLITE_COLORS.orbitLight
    )
  }

  /** 两种模式复用同一个上下文，切换时只调整像素密度和特效 */
  setLowPerformance(lowPerformance: boolean): void {
    if (lowPerformance === this.lowPerformance) {
      return
    }

    this.lowPerformance = lowPerformance
    this.glowLayer.visible = !lowPerformance
    this.pauseOrbit()
    this.clearPulses()
    this.resize()
  }

  /** 没有卫星且中心静止时，入场结束后无需持续绘制。 */
  get hasContinuousMotion(): boolean {
    return this.satellites.length > 0 || this.isCenterRainbow || this.centerGlowMode === 'rainbow'
  }

  setStatuses(statuses: ReadonlyMap<string, SatelliteModuleStatus>): void {
    for (const icon of this.icons) icon.kind = getStatusKind(statuses.get(icon.key))
  }

  setCenterGlowMode(mode: CenterGlowMode): void {
    this.centerGlowMode = mode
  }

  setCenterPressed(pressed: boolean): boolean {
    if (pressed === this.centerPressed) return false
    this.centerPressed = pressed
    return true
  }

  /** 松开并立即复原形变，不走平滑逼近 */
  resetCenterPress(): void {
    this.centerPressed = false
    this.centerScaleX = 1
    this.centerScaleY = 1
  }

  get isCenterRainbow(): boolean {
    return this.centerRainbow !== null
  }

  /** 中心图标的正面贴图在炫彩版和原图之间切换 */
  setCenterRainbow(rainbow: boolean): void {
    const material = this.centerCard?.material
    if (!material?.map || !this.centerIconCanvas || this.isCenterRainbow === rainbow) {
      return
    }

    this.centerRainbow = replaceCenterTexture(material, this.centerIconCanvas, rainbow)
  }

  startAppear(time: number): void {
    this.appearStartedAt = time
  }

  /** 入场到此为止，所有卡片直接显示完整 */
  skipAppear(): void {
    this.appearStartedAt = null
    for (const card of [this.centerCard, ...this.satellites.map(satellite => satellite.card)]) {
      if (card) setCardAppear(card, 1)
    }
  }

  // ==================== 交互 ====================

  pick(clientX: number, clientY: number): SatellitePick {
    const bounds = this.renderer.domElement.getBoundingClientRect()
    if (bounds.width <= 0 || bounds.height <= 0) {
      return null
    }

    // 相机固定朝向 -Z，直接反投影到卡片平面，避免每次移动构造射线命中列表。
    const projection = this.camera.projectionMatrix.elements
    const x = (((clientX - bounds.left) / bounds.width) * 2 - 1) / projection[0]
    const y = (1 - ((clientY - bounds.top) / bounds.height) * 2) / projection[5]
    let nearest = Infinity
    let target: SatellitePick = null
    for (let i = -1; i < this.satellites.length; i++) {
      const card = i < 0 ? this.centerCard : this.satellites[i].card
      if (!card?.visible || card.material.opacity <= 0.05 || card.scale.x <= 0.05) continue
      const distance = CAMERA_DISTANCE - card.position.z
      if (distance >= nearest) continue
      const half = card.geometry.parameters.width / 2
      if (
        Math.abs(x * distance - card.position.x) <= half * card.scale.x &&
        Math.abs(y * distance - card.position.y) <= half * card.scale.y
      ) {
        nearest = distance
        target = i < 0 ? 'center' : i
      }
    }
    return target
  }

  pulse(index: number, time: number): void {
    const satellite = this.satellites[index]
    if (!satellite) return
    this.pulses ??= new OrbitPulses(this.scene, this.camera, this.renderer)
    const angle =
      satellite.baseAngle + ((this.orbitElapsed % C.orbitPeriodMs) / C.orbitPeriodMs) * 2 * Math.PI
    this.pulses.trigger(index, satellite.iconIndex, time, (point, offset) =>
      setOrbitPosition(point, angle + offset, satellite.plane)
    )
  }

  clearPulses(): void {
    this.pulses?.clear()
  }

  // ==================== 渲染 ====================

  /** 保留公转和交叉淡化的进度，恢复首帧不追赶停绘期间的时间。 */
  pauseOrbit(): void {
    this.lastOrbitFrame = null
  }

  /** 暂停期间也允许刷新状态、大小和点击特效。返回是否还有一次性动效。 */
  renderFrame(time: number, effectsPaused = false): boolean {
    if (this.lowPerformance || effectsPaused) {
      this.pauseOrbit()
    } else {
      if (this.lastOrbitFrame !== null) this.orbitElapsed += Math.max(0, time - this.lastOrbitFrame)
      this.lastOrbitFrame = time
    }
    const elapsed = this.orbitElapsed
    const phase = ((elapsed % C.orbitPeriodMs) / C.orbitPeriodMs) * Math.PI * 2
    const count = this.satellites.length

    let appearElapsed = this.appearStartedAt === null ? null : time - this.appearStartedAt
    if (appearElapsed !== null && appearElapsed > getAppearDuration(count)) {
      this.skipAppear()
      appearElapsed = null
    }

    this.pulses?.update(time, this.dark)
    if (!this.lowPerformance) this.glows.begin(time)
    for (let index = 0; index < count; index++) {
      const satellite = this.satellites[index]
      const { card } = satellite
      if (satellite.blend) {
        const { primary, secondary, weight } = getOrbitIcon(
          index,
          satellite.baseAngle,
          this.icons.length,
          elapsed,
          this.blendState
        )
        if (weight || satellite.blend.secondaryWeight.value || primary !== satellite.iconIndex) {
          satellite.iconIndex = primary
          satellite.secondaryIndex = secondary
          card.material.map = this.icons[primary].texture
          satellite.blend.secondaryMap.value = this.icons[weight ? secondary : primary].texture
          satellite.blend.secondaryWeight.value = weight
        }
      }
      const angle = satellite.baseAngle + phase
      // 只旋转轨道上的位置，卡片本身不随轨道转向。近大远小由透视投影完成。
      const far = setOrbitPosition(card.position, angle, satellite.plane)
      if (appearElapsed !== null) {
        setCardAppear(card, getAppearProgress(appearElapsed, index + 1))
      }
      card.material.opacity = card.scale.x * (1 - 0.21 * far)
      card.material.color.setScalar(1 - 0.08 * far)
      const weight = satellite.blend?.secondaryWeight.value ?? 0
      if (this.pulses?.busy) {
        const glow = this.pulses.light(index, satellite.iconIndex, weight)
        card.material.color.g += glow * (this.dark ? 0.53 : 0.22)
        card.material.color.b += glow * (this.dark ? 0.8 : 0.42)
        card.material.color.r += glow * (this.dark ? 0.24 : -0.11)
      }
      if (!this.lowPerformance) {
        const kind = this.icons[satellite.iconIndex].kind
        const other = weight ? this.icons[satellite.secondaryIndex].kind : kind
        this.glows.draw(card.position, kind, other, weight)
      }
    }

    if (this.centerCard) {
      const center = this.centerCard
      if (appearElapsed !== null) {
        setCardAppear(center, getAppearProgress(appearElapsed, 0))
      } else {
        // 按压形变平滑逼近，免得一帧跳到位
        const targetX = this.centerPressed ? CENTER_PRESS_SCALE_X : 1
        const targetY = this.centerPressed ? CENTER_PRESS_SCALE_Y : 1
        this.centerScaleX += (targetX - this.centerScaleX) * 0.35
        this.centerScaleY += (targetY - this.centerScaleY) * 0.35
        center.scale.set(this.centerScaleX, this.centerScaleY, 1)
      }

      if (this.centerRainbow?.paint(performance.now()) && center.material.map) {
        center.material.map.needsUpdate = true
      }
    }

    if (!this.lowPerformance) {
      this.glows.end()
      if (this.centerGlow && this.centerCard)
        applyGlow(
          this.centerGlow,
          getCenterGlow(this.centerGlowMode, time),
          this.centerCard.position,
          1,
          C.activityGlowZOffset
        )
    }
    this.renderer.render(this.scene, this.camera)

    // 还有动效在飞：暂停帧循环时据此续帧，把入场和按压形变放完再停
    const deformTargetX = this.centerPressed ? CENTER_PRESS_SCALE_X : 1
    const deformTargetY = this.centerPressed ? CENTER_PRESS_SCALE_Y : 1
    return (
      this.pulses?.busy === true ||
      this.appearStartedAt !== null ||
      Math.abs(this.centerScaleX - deformTargetX) > 0.002 ||
      Math.abs(this.centerScaleY - deformTargetY) > 0.002
    )
  }

  private getDrawHeight(): number {
    return Math.max(180, this.host.clientHeight || C.containerHeight)
  }

  resize(): void {
    const hostWidth = this.host.clientWidth
    if (!hostWidth) return
    const width = getDrawWidth(hostWidth)
    const height = this.getDrawHeight()
    const ratio = getPixelRatio(this.lowPerformance)
    if (
      width === this.renderer.domElement.clientWidth &&
      height === this.renderer.domElement.clientHeight &&
      ratio === this.renderer.getPixelRatio()
    )
      return

    this.camera.aspect = width / height
    this.camera.fov = getCameraFov(this.camera.aspect)
    this.camera.updateProjectionMatrix()
    resizeRenderer(this.renderer, width, height, ratio)
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.loading.abort()
    this.stopLabelWatch?.()
    this.pulses = null
    disposeObject(this.scene, [this.glowTexture, ...this.icons.map(icon => icon.texture)])
    this.icons = []
    this.scene.clear()
    this.disposeRenderer()
    this.satellites = []
    this.centerCard = null
    this.centerGlow = null
    this.centerIconCanvas = null
    this.centerRainbow = null
  }

  // ==================== 内部 ====================

  private createRenderer(): THREE.WebGLRenderer {
    const renderer = new THREE.WebGLRenderer({
      antialias: false,
      depth: false,
      alpha: true,
      powerPreference: 'low-power',
    })
    renderer.setClearColor(0x000000, 0)
    resizeRenderer(
      renderer,
      getDrawWidth(this.host.clientWidth),
      this.getDrawHeight(),
      getPixelRatio(this.lowPerformance)
    )

    const canvas = renderer.domElement
    this.stopLabelWatch = watchEffect(() =>
      canvas.setAttribute('aria-label', t('core.home.satelliteArea'))
    )
    canvas.style.position = 'absolute'
    canvas.style.top = '0'
    canvas.style.insetInline = '0'
    canvas.style.marginInline = 'auto'
    canvas.style.zIndex = '1'
    canvas.style.touchAction = 'manipulation'
    this.host.appendChild(canvas)
    return renderer
  }

  private disposeRenderer(): void {
    this.renderer.domElement.remove()
    this.renderer.dispose()
    this.renderer.forceContextLoss()
  }
}
