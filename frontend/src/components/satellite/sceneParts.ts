import * as THREE from 'three'
import { SATELLITE_CONFIG as C, type OrbitRing } from './config'
import { getRingBasis, getRingPoint, type GlowAppearance } from './motion'
import { CORE_SHELL_SHADER, ORBIT_SHADER, POINTS_SHADER } from './shaders'

// ==================== 绘制顺序 ====================

/**
 * 透明物体按这个顺序画。轨道排在星核之后、卫星之前，又不写深度：
 * 绕到星核背后的那段被星核挡住，卫星则永远压在轨道上面。
 */
export const RENDER_ORDER = {
  coreGlow: 1,
  coreIcon: 2,
  orbit: 3,
  coreDecor: 3,
  trail: 4,
  satelliteGlow: 5,
  satelliteIcon: 7,
  coreShell: 8,
  effect: 9,
  overlay: 10,
} as const

// ==================== 贴图 ====================

/** 加载一张图画到画布上；加载失败或 5 秒没回来给 null */
function tryLoadImage(url: string, maxSide: number): Promise<HTMLCanvasElement | null> {
  return new Promise(resolve => {
    const img = new Image()
    let settled = false
    let timer = 0
    const finish = (canvas: HTMLCanvasElement | null) => {
      if (settled) return
      settled = true
      window.clearTimeout(timer)
      resolve(canvas)
    }
    timer = window.setTimeout(() => finish(null), 5000)
    img.onload = () => {
      if (settled) return
      // 直接生成目标大小的图标，避免同时保留整批原图画布和缩略图。
      const scale = Math.min(1, maxSide / Math.max(img.width, img.height))
      const canvas = document.createElement('canvas')
      canvas.width = Math.max(1, Math.round(img.width * scale))
      canvas.height = Math.max(1, Math.round(img.height * scale))
      const ctx = canvas.getContext('2d')!
      if (scale < 1) ctx.imageSmoothingQuality = 'high'
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
      finish(canvas)
    }
    img.onerror = () => finish(null)
    // 后端给的图（MFW 项目图标）和页面不同源，不带 CORS 取回来会污染画布，做不成 WebGL 贴图
    if (/^https?:/i.test(url) && new URL(url).origin !== window.location.origin) {
      img.crossOrigin = 'anonymous'
    }
    img.src = url
  })
}

/** 加载图标；取不到时换 fallbackUrl，再取不到画一块灰 */
async function loadImageToCanvas(
  url: string,
  maxSide: number,
  fallbackUrl?: string
): Promise<HTMLCanvasElement> {
  const canvas =
    (await tryLoadImage(url, maxSide)) ??
    (fallbackUrl ? await tryLoadImage(fallbackUrl, maxSide) : null)
  if (canvas) return canvas

  const blank = document.createElement('canvas')
  blank.width = 64
  blank.height = 64
  const ctx = blank.getContext('2d')!
  ctx.fillStyle = '#888888'
  ctx.fillRect(0, 0, 64, 64)
  return blank
}

/** 中心图保留原尺寸供彩蛋使用，卫星按各自的最大投影限制贴图长边。 */
export function loadSceneImages(
  center: string,
  modules: readonly { iconUrl: string; fallbackIconUrl?: string }[],
  maxSide: number
) {
  return Promise.all([
    loadImageToCanvas(center, Infinity),
    ...modules.map(({ iconUrl, fallbackIconUrl }) =>
      loadImageToCanvas(iconUrl, maxSide, fallbackIconUrl)
    ),
  ])
}

/** 像素比和尺寸一起更新，切屏时避免用旧尺寸分配一次中间缓冲。 */
export function resizeRenderer(
  renderer: THREE.WebGLRenderer,
  width: number,
  height: number,
  ratio: number
): void {
  renderer.setDrawingBufferSize(width, height, ratio)
  const { style } = renderer.domElement
  style.width = width + 'px'
  style.height = height + 'px'
}

export function createCanvasTexture(canvas: HTMLCanvasElement): THREE.CanvasTexture {
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  texture.needsUpdate = true
  return texture
}

export function createGlowSprite(texture: THREE.Texture, renderOrder: number): THREE.Sprite {
  const sprite = new THREE.Sprite(
    new THREE.SpriteMaterial({
      map: texture,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      opacity: 0,
    })
  )
  sprite.renderOrder = renderOrder
  return sprite
}

export function applyGlow(
  sprite: THREE.Sprite,
  appearance: GlowAppearance | null,
  anchor: THREE.Vector3,
  fade = 1,
  zOffset = 0
): void {
  sprite.visible = !!appearance && fade > 0
  if (!appearance || !sprite.visible) return
  sprite.position.copy(anchor)
  sprite.position.z += zOffset

  const { color } = appearance
  if (typeof color === 'number') {
    sprite.material.color.setHex(color)
  } else {
    sprite.material.color.setHSL(color[0], color[1], color[2])
  }
  sprite.material.opacity = appearance.opacity * fade
  sprite.scale.set(appearance.size, appearance.size, 1)
}

// ==================== 粒子 ====================

/** 一团圆点粒子：位置、颜色、透明度、大小都按点存，每帧可以改 */
export interface PointCloud {
  points: THREE.Points<THREE.BufferGeometry, THREE.ShaderMaterial>
  positions: Float32Array
  colors: Float32Array
  alphas: Float32Array
  sizes: Float32Array
  /** 改完数组后调用，把改动推给 GPU */
  commit(): void
}

export function createPointCloud(count: number, renderOrder: number, twinkle = false): PointCloud {
  const positions = new Float32Array(count * 3)
  const colors = new Float32Array(count * 3)
  const alphas = new Float32Array(count)
  const sizes = new Float32Array(count)
  const phases = new Float32Array(count)
  for (let i = 0; i < count; i++) {
    phases[i] = Math.random() * Math.PI * 2
  }

  const geometry = new THREE.BufferGeometry()
  const attributes = {
    position: new THREE.BufferAttribute(positions, 3),
    aColor: new THREE.BufferAttribute(colors, 3),
    aAlpha: new THREE.BufferAttribute(alphas, 1),
    aSize: new THREE.BufferAttribute(sizes, 1),
  }
  for (const [name, attribute] of Object.entries(attributes)) {
    attribute.setUsage(THREE.DynamicDrawUsage)
    geometry.setAttribute(name, attribute)
  }
  geometry.setAttribute('aPhase', new THREE.BufferAttribute(phases, 1))

  const material = new THREE.ShaderMaterial({
    uniforms: {
      uTime: { value: 0 },
      uPixelRatio: { value: 1 },
      uTwinkle: { value: twinkle ? 1 : 0 },
    },
    vertexShader: POINTS_SHADER.vertex,
    fragmentShader: POINTS_SHADER.fragment,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    premultipliedAlpha: true,
  })

  const points = new THREE.Points(geometry, material)
  points.renderOrder = renderOrder
  points.frustumCulled = false

  return {
    points,
    positions,
    colors,
    alphas,
    sizes,
    commit() {
      for (const attribute of Object.values(attributes)) {
        attribute.needsUpdate = true
      }
    },
  }
}

/** 星核周围一圈缓慢旋转的尘埃盘 */
export function createCoreSwirl(): PointCloud {
  const cloud = createPointCloud(C.swirlCount, RENDER_ORDER.coreDecor, true)
  const color = new THREE.Color()
  for (let i = 0; i < C.swirlCount; i++) {
    const radius = 84 + Math.pow(Math.random(), 1.6) * 70
    const angle = Math.random() * Math.PI * 2
    cloud.positions.set(
      [radius * Math.cos(angle), (Math.random() - 0.5) * 10, radius * Math.sin(angle)],
      i * 3
    )
    color.setHSL(0.47 + Math.random() * 0.1, 0.85, 0.62)
    cloud.colors.set([color.r, color.g, color.b], i * 3)
    cloud.alphas[i] = 0.25 + Math.random() * 0.5
    cloud.sizes[i] = 2.5 + Math.random() * 4
  }
  cloud.commit()
  cloud.points.rotation.x = 0.42
  cloud.points.rotation.z = -0.18
  return cloud
}

// ==================== 星核 ====================

export function createCoreShell(): THREE.Mesh<THREE.SphereGeometry, THREE.ShaderMaterial> {
  const shell = new THREE.Mesh(
    new THREE.SphereGeometry(C.coreShellRadius, 48, 32),
    new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color(0x6ce08a) },
        uIntensity: { value: 1 },
        uTime: { value: 0 },
      },
      vertexShader: CORE_SHELL_SHADER.vertex,
      fragmentShader: CORE_SHELL_SHADER.fragment,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      premultipliedAlpha: true,
    })
  )
  shell.renderOrder = RENDER_ORDER.coreShell
  return shell
}

/** 星核外两圈陀螺仪环 */
export function createGyroRing(
  radius: number,
  tube: number
): THREE.Mesh<THREE.TorusGeometry, THREE.MeshBasicMaterial> {
  const ring = new THREE.Mesh(
    new THREE.TorusGeometry(radius, tube, 6, 160),
    new THREE.MeshBasicMaterial({
      transparent: true,
      opacity: 0.55,
      depthWrite: false,
    })
  )
  ring.renderOrder = RENDER_ORDER.coreDecor
  return ring
}

// ==================== 轨道 ====================

const ORBIT_SEGMENTS = 240

export type OrbitLine = THREE.LineLoop<THREE.BufferGeometry, THREE.ShaderMaterial>

export function createOrbitLine(ring: OrbitRing): OrbitLine {
  const basis = getRingBasis(ring)
  const positions = new Float32Array(ORBIT_SEGMENTS * 3)
  const angles = new Float32Array(ORBIT_SEGMENTS)
  for (let i = 0; i < ORBIT_SEGMENTS; i++) {
    const angle = (i / ORBIT_SEGMENTS) * Math.PI * 2
    const point = getRingPoint(basis, ring.radius, angle)
    positions.set([point.x, point.y, point.z], i * 3)
    angles[i] = angle
  }

  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3))
  geometry.setAttribute('aAngle', new THREE.BufferAttribute(angles, 1))

  const line = new THREE.LineLoop(
    geometry,
    new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color() },
        uOpacity: { value: 1 },
        uRadius: { value: ring.radius },
        uCenterDepth: { value: -C.cameraDistance },
        uTime: { value: 0 },
        uFlow: { value: 1 },
      },
      vertexShader: ORBIT_SHADER.vertex,
      fragmentShader: ORBIT_SHADER.fragment,
      transparent: true,
      depthWrite: false,
    })
  )
  line.renderOrder = RENDER_ORDER.orbit
  return line
}

// ==================== 释放 ====================

export function disposeObject(
  object: THREE.Object3D,
  sharedTextures?: Iterable<THREE.Texture>
): void {
  const geometries = new Set<THREE.BufferGeometry>()
  const materials = new Set<THREE.Material>()
  // 也释放已切换下来的明暗贴图，与当前正在显示的贴图去重。
  const textures = new Set<THREE.Texture>(sharedTextures)

  object.traverse(child => {
    const { geometry, material } = child as THREE.Object3D & {
      geometry?: THREE.BufferGeometry
      material?: THREE.Material | THREE.Material[]
    }
    if (geometry) geometries.add(geometry)
    for (const mat of Array.isArray(material) ? material : material ? [material] : []) {
      materials.add(mat)
      const { map } = mat as THREE.Material & { map?: THREE.Texture | null }
      if (map) textures.add(map)
    }
  })

  geometries.forEach(geometry => geometry.dispose())
  materials.forEach(material => material.dispose())
  textures.forEach(texture => texture.dispose())
}
